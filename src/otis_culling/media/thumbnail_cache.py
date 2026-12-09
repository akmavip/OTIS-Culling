"""Versioned, source-independent thumbnail storage with bounded RAM and disk."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
from threading import RLock

from PIL import Image

_DISK_LOCK = RLock()
_MAX_PNG_BYTES = 16 * 1024 * 1024


def legacy_thumbnail_root() -> Path:
    return Path(os.getenv("LOCALAPPDATA", tempfile.gettempdir())) / "OTIS_CULLING" / "thumbnails"


@dataclass(frozen=True)
class CacheKey:
    asset_id: str
    source_path: str
    size_bytes: int
    mtime_ns: int
    size: int
    exif_orientation: int = 1
    icc_hash: str = ""
    decoder_version: str = "cm04-v1"

    @property
    def digest(self) -> str:
        data = json.dumps(vars(self), ensure_ascii=False, sort_keys=True)
        return sha256(data.encode("utf-8")).hexdigest()


class ThumbnailCache:
    """Atomic derived PNGs. Legacy JPG entries are available for reads only."""

    def __init__(self, root: Path | None = None, *,
                 max_memory_bytes: int = 32 * 1024 * 1024,
                 max_disk_bytes: int = 512 * 1024 * 1024,
                 legacy_root: Path | None = None):
        self.root = Path(root) if root is not None else legacy_thumbnail_root() / "v11.2"
        self.legacy_root = legacy_root
        self.max_memory_bytes = max(0, int(max_memory_bytes))
        self.max_disk_bytes = max(0, int(max_disk_bytes))
        self._ram_lock = RLock()
        self._ram: OrderedDict[str, bytes] = OrderedDict()
        self.memory_bytes = 0
        self._disk_bytes = 0
        self._writes_until_scan = 0

    def file_for(self, key: CacheKey) -> Path:
        return self.root / (key.digest + ".png")

    @staticmethod
    def _valid(data: bytes) -> bool:
        try:
            with Image.open(BytesIO(data)) as image:
                if image.format != "PNG" or max(image.size) > 1600:
                    return False
                image.verify()
            return True
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return False

    def clear_memory(self):
        with self._ram_lock:
            self._ram.clear()
            self.memory_bytes = 0

    def _remember(self, token: str, data: bytes):
        old = self._ram.pop(token, None)
        if old is not None:
            self.memory_bytes -= len(old)
        if not self.max_memory_bytes or len(data) > self.max_memory_bytes:
            return
        self._ram[token] = data
        self.memory_bytes += len(data)
        while self.memory_bytes > self.max_memory_bytes:
            _, evicted = self._ram.popitem(last=False)
            self.memory_bytes -= len(evicted)

    def _read_disk(self, path: Path) -> bytes | None:
        limit = min(self.max_disk_bytes, _MAX_PNG_BYTES)
        if not limit:
            return None
        try:
            with path.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size > limit:
                    return None
                data = stream.read(limit + 1)
        except OSError:
            return None
        return data if len(data) <= limit and self._valid(data) else None

    def get(self, key: CacheKey, *, legacy=False) -> bytes | None:
        token = key.digest
        with self._ram_lock:
            cached = self._ram.get(token)
            if cached is not None:
                self._ram.move_to_end(token)
                return cached
        filename = token + ".png"
        data = self._read_disk(self.root / filename)
        if data is None and legacy and self.legacy_root is not None:
            data = self._read_disk(self.legacy_root / filename)
        if data is not None:
            with self._ram_lock:
                self._remember(token, data)
        return data

    def put(self, key: CacheKey, data: bytes, *, cancel=None):
        if cancel is not None and cancel.is_cancelled():
            return False
        token = key.digest
        with self._ram_lock:
            if self._ram.get(token) == data:
                self._ram.move_to_end(token)
                return True
        if not self._valid(data):
            raise ValueError("INVALID_THUMBNAIL")
        if len(data) <= min(self.max_disk_bytes, _MAX_PNG_BYTES):
            try:
                if not self._put_disk(token, data, cancel):
                    return False
            except OSError:
                # Disk cache is optional, including on read-only/full drives.
                pass
        with self._ram_lock:
            if cancel is not None and cancel.is_cancelled():
                return False
            self._remember(token, data)
        return True

    def _put_disk(self, token, data, cancel):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / (token + ".png")
        fd, temp_name = tempfile.mkstemp(prefix=".thumb-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
            with _DISK_LOCK:
                if cancel is not None and cancel.is_cancelled():
                    return False
                try:
                    old_size = path.stat().st_size
                except FileNotFoundError:
                    old_size = 0
                os.replace(temp_name, path)
                self._disk_bytes += len(data) - old_size
                self._writes_until_scan -= 1
                if self._writes_until_scan <= 0 or self._disk_bytes > self.max_disk_bytes:
                    self._trim_disk()
            return True
        finally:
            Path(temp_name).unlink(missing_ok=True)

    def _trim_disk(self):
        # Reconcile external writers periodically. Reclaim some headroom
        # when full so adding a nearby card does not scan the directory again.
        entries = []
        with os.scandir(self.root) as listing:
            for entry in listing:
                if not entry.name.endswith(".png"):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                entries.append((info.st_mtime_ns, info.st_size, entry.path))
        used = sum(size for _, size, _ in entries)
        if used > self.max_disk_bytes:
            target = self.max_disk_bytes * 9 // 10
            for _, size, path in sorted(entries)[:-1]:
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    continue
                used -= size
                if used <= target:
                    break
        self._disk_bytes = used
        self._writes_until_scan = 32
