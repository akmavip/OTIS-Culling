"""Pin Windows directory entries and delete only through a verified open file handle."""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import os
from pathlib import Path
from uuid import uuid4
import stat

from .preflight import TransferPreflightError, _reject_reparse

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _open = _kernel.CreateFileW
    _open.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _open.restype = wintypes.HANDLE
    _close = _kernel.CloseHandle
    _close.argtypes = [wintypes.HANDLE]
    _dispose = _kernel.SetFileInformationByHandle
    _dispose.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _invalid = ctypes.c_void_p(-1).value


def _handle(path, *, access, share, flags, creation=3):
    handle = _open(str(path), access, share, None, creation, flags | 0x00200000, None)
    if handle == _invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


@contextmanager
def pin_directories(paths):
    """Deny renaming/deleting ancestors, checking for redirection after each open."""
    with ExitStack() as stack:
        for directory in sorted(set(paths), key=lambda p: (len(p.parts), str(p))):
            if os.name == "nt":
                handle = _handle(directory, access=0x80, share=3, flags=0x02000000)
                stack.callback(_close, handle)
            _reject_reparse(directory)
        yield


def parents_of(paths):
    return {parent for path in paths for parent in path.parents}


@contextmanager
def verified_handle(path, member, *, remove=False, expected_id=None, expected_mtime=None):
    if os.name != "nt":
        raise TransferPreflightError("WINDOWS_HANDLE_VERIFICATION_REQUIRED")
    # GENERIC_READ, optionally DELETE. Deny external writes and deletes.
    handle = _handle(path, access=0x80000000 | (0x10000 if remove else 0),
                     share=1, flags=0)
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise
    with os.fdopen(descriptor, "rb") as stream:
        metadata = path.stat(follow_symlinks=False)
        if remove and getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
            raise TransferPreflightError("FILE_READONLY")
        if (not stat.S_ISREG(metadata.st_mode)
                or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or metadata.st_size != member.size_bytes
                or expected_mtime is not None and expected_mtime != metadata.st_mtime_ns
                or expected_id is not None and tuple(expected_id) != (metadata.st_dev, metadata.st_ino)):
            raise TransferPreflightError("FILE_IDENTITY_CHANGED")
        digest = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != member.sha256_hex:
            raise TransferPreflightError("FILE_CONTENT_CHANGED")
        yield handle


def remove_verified_handle(handle):
    # FILE_DISPOSITION_INFO.DeleteFile is a one-byte BOOLEAN.
    disposition = ctypes.c_ubyte(1)
    if not _dispose(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def transaction_lock(root: Path, transaction_id: str, *, wait=False):
    """The OS releases the transaction lock automatically after a process crash."""
    from .journal import validate_transaction_id
    validate_transaction_id(transaction_id)
    root.mkdir(parents=True, exist_ok=True)
    path = root / (transaction_id + ".lock")
    _reject_reparse(path)
    with path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield

@contextmanager
def pinned_output_directory(directory):
    """Walk from a pinned ancestor and create/pin only the missing components."""
    missing = []
    current = directory
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:
            raise TransferPreflightError("OUTPUT_VOLUME_UNAVAILABLE")
        current = parent
    with ExitStack() as stack:
        stack.enter_context(pin_directories({current, *current.parents}))
        for subdir in reversed(missing):
            subdir.mkdir(exist_ok=True)
            stack.enter_context(pin_directories([subdir]))
        yield


def rename_verified_handle(handle, destination):
    name = str(destination).encode("utf-16-le")

    class RenameInfo(ctypes.Structure):
        _fields_ = [("flags", wintypes.DWORD), ("root", wintypes.HANDLE),
                    ("length", wintypes.DWORD), ("name", ctypes.c_char * (len(name) + 2))]

    info = RenameInfo()
    info.length = len(name)
    ctypes.memmove(ctypes.addressof(info) + RenameInfo.name.offset, name, len(name))
    # FileRenameInfo with flags zero means no replacement at the destination.
    if not _dispose(handle, 3, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def staged_output(directory):
    """Own the temporary object across write, verification, no-overwrite rename and cleanup."""
    path = directory / (".otis-culling-tx-" + uuid4().hex + ".tmp")
    with pinned_output_directory(directory):
        if os.name != "nt":
            with path.open("x+b") as stream:
                try:
                    yield stream, lambda target: os.link(path, target)
                finally:
                    path.unlink(missing_ok=True)
            return
        # Arm kernel cleanup at exclusive creation. It survives process death and rename.
        handle = _handle(path, access=0xC0010000, share=1, flags=0x04000080, creation=1)
        try:
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except BaseException:
            _close(handle)
            raise
        def publish(target):
            rename_verified_handle(handle, target)
            # FileDispositionInfoEx with ON_CLOSE and no DELETE flag cancels the
            # original delete-on-close for this exact open file after no-replace rename.
            flags = wintypes.DWORD(0x8)
            if not _dispose(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)):
                raise ctypes.WinError(ctypes.get_last_error())
        with os.fdopen(descriptor, "w+b") as stream:
            yield stream, publish


def check_directory_writable(directory, *, new_directory):
    # Request FILE_ADD_FILE and, if needed, FILE_ADD_SUBDIRECTORY with no writes.
    access = 0x0002 | (0x0004 if new_directory else 0)
    try:
        handle = _handle(directory, access=access, share=7, flags=0x02000000)
    except OSError as exc:
        raise TransferPreflightError("DESTINATION_NOT_WRITABLE") from exc
    _close(handle)
