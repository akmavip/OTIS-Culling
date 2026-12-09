"""CM15: verified no-overwrite COPY; never modifies source photos."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from typing import Callable

from .plan import TransferPlan, file_sha256, validate_family
from .preflight import TransferPreflightError, validate_destinations, validate_roots, validate_member, validate_capacity, _reject_reparse
from .journal import TransferJournal, latest_event, read_events, validate_transaction_id
from .windows_locks import staged_output, transaction_lock, verified_handle, parents_of, pin_directories
from . import copy_manifest


@dataclass(frozen=True)
class CopyOutcome:
    tx_id: str
    status: str
    copied: tuple[str,...]
    diagnostic: str | None = None


class VerifiedCopyService:
    def __init__(self, journal_root: Path, *, fault_hook: Callable | None = None, internal=False):
        self.journal_root = Path(journal_root)
        self.fault_hook = fault_hook
        self.internal = internal

    def _event(self, stage, member):
        if self.fault_hook is not None:
            self.fault_hook(stage, member)

    def pending(self, plan, *, resume):
        """Read-only checks for the entire selection, including previously published objects."""
        validate_transaction_id(plan.tx_id)
        if plan.mode != "COPY" or not plan.members:
            raise TransferPreflightError("EXPECTED_NONEMPTY_COPY")
        src, dest = validate_roots(plan.source_root, plan.dest_root)
        if (src, dest) != (plan.source_root, plan.dest_root):
            raise TransferPreflightError("ROOT_CHANGED")
        if self.journal_root.resolve(strict=False).is_relative_to(src):
            raise TransferPreflightError("JOURNAL_INSIDE_SOURCE")
        events = read_events(self.journal_root, plan.tx_id)
        if events and not resume:
            raise TransferPreflightError("TRANSACTION_ALREADY_STARTED")
        if not plan.restore_subset:
            validate_family(plan)
        owned = {}
        for row in events:
            if row["stage"] == "PUBLISHED":
                rel = row["member"]
                if rel in owned:
                    raise TransferPreflightError("DUPLICATE_PUBLICATION")
                owned[rel] = tuple(row["extra"]["file_id"])
        pending = []
        for member in plan.members:
            current = validate_member(src, member.relative_path)
            if current != member.source_path or member.destination_path != dest/member.relative_path:
                raise TransferPreflightError("MEMBER_PATH_CHANGED")
            meta = current.stat()
            if ((meta.st_size, meta.st_mtime_ns) != (member.size_bytes, member.mtime_ns)
                    or file_sha256(current) != member.sha256_hex):
                raise TransferPreflightError("SOURCE_CHANGED")
            target = member.destination_path
            _reject_reparse(target)
            if member.relative_path in owned:
                if not target.is_file():
                    raise TransferPreflightError("OWNED_DESTINATION_MISSING")
                info = target.stat()
                if (info.st_dev, info.st_ino) != owned[member.relative_path] or file_sha256(target) != member.sha256_hex:
                    raise TransferPreflightError("OWNED_DESTINATION_CHANGED")
            else:
                pending.append(member)
        if not set(owned).issubset({m.relative_path for m in plan.members}):
            raise TransferPreflightError("UNKNOWN_JOURNALED_MEMBER")
        validate_destinations(dest, [m.relative_path for m in pending])
        validate_capacity(dest, sum(m.size_bytes for m in pending))
        return pending, owned

    def commit(self, plan: TransferPlan) -> CopyOutcome:
        resume = False
        try:
            manifest = copy_manifest.manifest_path(self.journal_root, plan.tx_id)
            resume = not self.internal and manifest.is_file()
            if resume and copy_manifest.load(self.journal_root, plan.tx_id) != plan:
                raise TransferPreflightError("COPY_MANIFEST_CHANGED")
            self.pending(plan, resume=resume)
            with transaction_lock(self.journal_root, plan.tx_id):
                todo, owned = self.pending(plan, resume=resume)
                if not self.internal and not resume:
                    copy_manifest.persist(self.journal_root, plan)
                return self.publish(plan, todo, owned)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            return CopyOutcome(plan.tx_id, "CONFLICT_NEEDS_USER" if resume else "ABORTED", (), str(exc))

    @contextmanager
    def verified_destinations(self, plan, owned):
        with ExitStack() as guards:
            guards.enter_context(pin_directories(parents_of(m.destination_path for m in plan.members)))
            for member in plan.members:
                identity = owned[member.relative_path]
                if os.name == "nt":
                    guards.enter_context(verified_handle(member.destination_path, member, expected_id=identity))
                else:
                    _reject_reparse(member.destination_path)
                    info = member.destination_path.stat()
                    if ((info.st_dev, info.st_ino) != tuple(identity)
                            or file_sha256(member.destination_path) != member.sha256_hex):
                        raise TransferPreflightError("PUBLISHED_MEMBER_CHANGED")
            yield

    def publish(self, plan, todo, owned):
        copied = list(owned)
        journal = None
        try:
            journal = TransferJournal(self.journal_root, plan.tx_id)
            if not read_events(self.journal_root, plan.tx_id):
                journal.append("PREPARED", extra={"count": len(plan.members), "decisions": plan.decisions,
                                                   "run_id": plan.run_id, "internal": self.internal})
                self._event("PREPARED", None)
            for member in todo:
                destination=member.destination_path
                _reject_reparse(destination)
                with staged_output(destination.parent) as (output, publish):
                    digest=sha256()
                    with member.source_path.open("rb") as source:
                        while chunk:=source.read(1024*1024):
                            output.write(chunk)
                            digest.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                    self._event("TEMP_WRITTEN", member)
                    if digest.hexdigest()!=member.sha256_hex or os.fstat(output.fileno()).st_size!=member.size_bytes:
                        raise IOError("TEMP_SHA256_MISMATCH")
                    journal.append("TEMP_VERIFIED",member=member.relative_path)
                    self._event("TEMP_VERIFIED",member)
                    publish(destination)
                    copied.append(member.relative_path)  # even if a later checkpoint fails
                    self._event("BEFORE_PUBLICATION_RECORD", member)
                    published = os.fstat(output.fileno())
                    named = destination.stat(follow_symlinks=False)
                    if (named.st_dev, named.st_ino) != (published.st_dev, published.st_ino):
                        raise TransferPreflightError("PUBLISHED_NAME_IDENTITY_MISMATCH")
                    journal.append("PUBLISHED", member=member.relative_path,
                                   extra={"file_id": [published.st_dev, published.st_ino]})
                    owned[member.relative_path] = (published.st_dev, published.st_ino)
                    self._event("PUBLISHED",member)
                    # The open handle still pins the published file; verify its stored bytes.
                    output.seek(0)
                    actual = sha256()
                    for block in iter(lambda: output.read(1024 * 1024), b""):
                        actual.update(block)
                    if actual.hexdigest() != member.sha256_hex:
                        raise IOError("PUBLISHED_SHA256_MISMATCH")
                    journal.append("ITEM_VERIFIED",member=member.relative_path)
                    self._event("ITEM_VERIFIED", member)
            with self.verified_destinations(plan, owned):
                if latest_event(read_events(self.journal_root, plan.tx_id))["stage"] != "COMMITTED":
                    journal.append("COMMITTED",extra={"count":len(copied)})
            return CopyOutcome(plan.tx_id,"COMMITTED",tuple(copied))
        except Exception as exc:
            if journal is not None:
                try:
                    journal.append("PARTIAL" if copied else "ABORTED",
                                   extra={"exception":type(exc).__name__})
                except (OSError, ValueError, sqlite3.Error):
                    pass
            return CopyOutcome(
                plan.tx_id, "PARTIAL" if copied else "ABORTED",
                tuple(copied),type(exc).__name__+":"+str(exc),
            )
