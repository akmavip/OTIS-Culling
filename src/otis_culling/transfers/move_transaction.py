"""Experimental CM16 reversible MOVE; production entry point stays disabled.

No source file is removed until every destination and private recovery-vault
copy of every family member is hash-verified and durably journaled. The vault is
retained after commit/rollback; user photos are never used by automated tests.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import json
import os
import re
import sqlite3
from typing import Callable

from .copy_transaction import VerifiedCopyService
from .journal import TERMINAL_STAGES, TornJournal, TransferJournal, latest_event, read_events
from .plan import TransferPlan, PlannedMember, file_sha256, validate_family
from .preflight import (
    TransferPreflightError, validate_destinations, validate_member, validate_roots, _reject_reparse, validate_capacity, existing_parent,
)


from .windows_locks import (
    parents_of, pin_directories, remove_verified_handle, transaction_lock, verified_handle,
)


@dataclass(frozen=True)
class MoveOutcome:
    status: str = "MOVE_DISABLED"
    diagnostic: str = "RECOVERABLE_MOVE_NOT_VERIFIED"
    tx_id: str = ""


def commit_physical_move(plan: TransferPlan, confirmation=None) -> MoveOutcome:
    """Public production API: prohibited until the complete safety gate passes."""
    return MoveOutcome(tx_id=plan.tx_id)


class MoveService:
    """Explicitly experimental, recoverable COPY+backup+guarded source removal."""

    def __init__(
        self,
        journal_root: Path,
        vault_root: Path,
        *,
        experimental_enabled: bool = False,
        fault_hook: Callable | None = None,
    ):
        self.journal_root = Path(journal_root)
        self.vault_root = Path(vault_root)
        self.experimental_enabled = bool(experimental_enabled)
        self.fault_hook = fault_hook

    def _emit(self, stage: str, member: PlannedMember | None = None):
        if self.fault_hook is not None:
            self.fault_hook(stage, member)

    def _validate(self, plan: TransferPlan):
        if plan.mode != "MOVE":
            raise TransferPreflightError("EXPECTED_MOVE_PLAN")
        if not re.fullmatch(r"[0-9a-zA-Z_-]{1,80}", plan.tx_id):
            raise TransferPreflightError("INVALID_TRANSACTION_ID")
        source, destination = validate_roots(plan.source_root, plan.dest_root)
        if source != plan.source_root or destination != plan.dest_root:
            raise TransferPreflightError("SOURCE_OR_DESTINATION_ROOT_CHANGED")
        _reject_reparse(self.vault_root)
        _reject_reparse(self.journal_root)
        vault = (self.vault_root / plan.tx_id).resolve(strict=False)
        journal = self.journal_root.resolve(strict=False)
        for location in (vault, journal):
            if (location == source or location.is_relative_to(source) or
                location == destination or location.is_relative_to(destination) or
                source.is_relative_to(location) or destination.is_relative_to(location)):
                raise TransferPreflightError("RECOVERY_DIRECTORY_OVERLAPS_PHOTOS")
        if not plan.members:
            raise TransferPreflightError("EMPTY_MOVE_PLAN")
        validate_family(plan)
        required = sum(m.size_bytes for m in plan.members)
        same_volume = existing_parent(destination).stat().st_dev == existing_parent(vault).stat().st_dev
        validate_capacity(destination, required * (2 if same_volume else 1))
        validate_capacity(vault, required)
        validate_destinations(destination, [m.relative_path for m in plan.members])
        for member in plan.members:
            if validate_member(source, member.relative_path) != member.source_path:
                raise TransferPreflightError("SOURCE_PATH_CHANGED")
            stat = member.source_path.stat()
            if (stat.st_size != member.size_bytes or
                stat.st_mtime_ns != member.mtime_ns or
                file_sha256(member.source_path) != member.sha256_hex):
                raise TransferPreflightError("SOURCE_CHANGED")
        return source, destination, vault

    @staticmethod
    def _canonical(payload: dict) -> bytes:
        return json.dumps(
            payload, sort_keys=True, ensure_ascii=False,
            separators=(",", ":")
        ).encode("utf-8")

    def _write_manifest(self, plan: TransferPlan):
        """Persist the restore map BEFORE any source removal; no overwrite."""
        payload = {
            "version": 2,
            "decisions": list(plan.decisions),
            "run_id": plan.run_id,
            "tx_id": plan.tx_id,
            "source_root": str(plan.source_root),
            "dest_root": str(plan.dest_root),
            "members": [{
                "relative_path": member.relative_path,
                "size_bytes": member.size_bytes,
                "mtime_ns": member.mtime_ns,
                "sha256_hex": member.sha256_hex,
                "file_id": member.file_id,
            } for member in plan.members],
        }
        envelope = {
            "plan": payload,
            "checksum_sha256": sha256(self._canonical(payload)).hexdigest(),
        }
        self.journal_root.mkdir(parents=True, exist_ok=True)
        path = self.journal_root / (plan.tx_id + ".plan.json")
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(self._canonical(envelope).decode("utf-8") + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return path

    def _load_manifest(self, path: Path) -> TransferPlan:
        """Validate stored paths and checksum; never deserialize executable code."""
        _reject_reparse(path)
        envelope = json.loads(path.read_text(encoding="utf-8"))
        body = envelope["plan"]
        if sha256(self._canonical(body)).hexdigest() != envelope["checksum_sha256"]:
            raise ValueError("RECOVERY_MANIFEST_CHECKSUM_MISMATCH")
        tx_id = body["tx_id"]
        if (body["version"] not in (1, 2) or
            not isinstance(tx_id, str) or
            not re.fullmatch(r"[0-9a-zA-Z_-]{1,80}", tx_id) or
            path.name != tx_id + ".plan.json"):
            raise ValueError("RECOVERY_MANIFEST_ID_INVALID")
        source, destination = validate_roots(
            Path(body["source_root"]), Path(body["dest_root"])
        )
        members = []
        seen = set()
        for item in body["members"]:
            relative = item["relative_path"]
            relative_path = Path(relative)
            if (not relative or relative_path.is_absolute()
                or ".." in relative_path.parts
                or ":" in relative
                or relative.casefold() in seen):
                raise ValueError("RECOVERY_MANIFEST_RELATIVE_PATH_INVALID")
            seen.add(relative.casefold())
            digest = item["sha256_hex"]
            if (not isinstance(digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", digest)):
                raise ValueError("RECOVERY_MANIFEST_SHA_INVALID")
            size = int(item["size_bytes"])
            mtime = int(item["mtime_ns"])
            if size < 0 or mtime < 0:
                raise ValueError("RECOVERY_MANIFEST_STAT_INVALID")
            members.append(PlannedMember(
                source_path=source / relative_path,
                destination_path=destination / relative_path,
                relative_path=relative,
                size_bytes=size, mtime_ns=mtime, sha256_hex=digest,
                file_id=tuple(item["file_id"]) if item.get("file_id") else None,
            ))
        if not members:
            raise ValueError("RECOVERY_MANIFEST_EMPTY")
        return TransferPlan(
            tx_id=tx_id, source_root=source, dest_root=destination,
            members=tuple(members), mode="MOVE",
            run_id=body.get("run_id"),
            decisions=tuple(tuple(row) for row in body.get("decisions", [])),
        )

    @staticmethod
    def _verify_copy(plan: TransferPlan, target_root: Path):
        for member in plan.members:
            target = target_root / member.relative_path
            _reject_reparse(target)
            if not target.is_file() or target.is_symlink():
                raise TransferPreflightError("BACKUP_OR_DESTINATION_MISSING")
            if target.stat().st_size != member.size_bytes:
                raise TransferPreflightError("BACKUP_OR_DESTINATION_SIZE_MISMATCH")
            if file_sha256(target) != member.sha256_hex:
                raise TransferPreflightError("BACKUP_OR_DESTINATION_HASH_MISMATCH")

    def _copy_plan(self, plan: TransferPlan, dest: Path, suffix: str) -> TransferPlan:
        return replace(
            plan, tx_id=plan.tx_id + "-" + suffix, mode="COPY", dest_root=dest,
            members=tuple(replace(
                member, destination_path=dest / member.relative_path
            ) for member in plan.members),
        )

    def commit(self, plan: TransferPlan, *, confirmation_id: str | None = None) -> MoveOutcome:
        if (not self.experimental_enabled or confirmation_id != plan.tx_id):
            return MoveOutcome(tx_id=plan.tx_id)
        try:
            self._validate(plan)
            with transaction_lock(self.journal_root, plan.tx_id):
                return self._commit_locked(plan)
        except (OSError, ValueError) as exc:
            return MoveOutcome("PARTIAL", str(exc), plan.tx_id)

    def _commit_locked(self, plan):
        journal = None
        try:
            source, dest, vault = self._validate(plan)
            if vault.exists() or vault.is_symlink():
                raise TransferPreflightError("RECOVERY_VAULT_ALREADY_EXISTS")
            self._write_manifest(plan)
            journal = TransferJournal(self.journal_root, plan.tx_id)
            journal.append("MOVE_PREPARED", extra={"count": len(plan.members)})
            self._emit("MOVE_PREPARED")
            copied = VerifiedCopyService(self.journal_root, fault_hook=self._emit, internal=True).commit(
                self._copy_plan(plan, dest, "destination")
            )
            if copied.status != "COMMITTED":
                raise IOError("DESTINATION_COPY_FAILED:" + str(copied.diagnostic))
            self._verify_copy(plan, dest)
            journal.append("DESTINATION_VERIFIED")
            self._emit("DESTINATION_VERIFIED")

            archived = VerifiedCopyService(self.journal_root, fault_hook=self._emit, internal=True).commit(
                self._copy_plan(plan, vault, "vault")
            )
            if archived.status != "COMMITTED":
                raise IOError("RECOVERY_VAULT_FAILED:" + str(archived.diagnostic))
            self._verify_copy(plan, vault)
            journal.append("RECOVERY_VAULT_VERIFIED")
            self._emit("RECOVERY_VAULT_VERIFIED")

            destinations = self._published_ids(plan)
            paths = [path for item in plan.members for path in
                     (item.source_path, item.destination_path, vault / item.relative_path)]
            with pin_directories(parents_of(paths)), ExitStack() as backups, ExitStack() as originals:
                validate_family(plan)
                handles = {}
                for item in plan.members:
                    backups.enter_context(verified_handle(item.destination_path, item,
                                                         expected_id=destinations[item.relative_path]))
                    backups.enter_context(verified_handle(vault / item.relative_path, item))
                    context = verified_handle(item.source_path, item, remove=True,
                                              expected_id=item.file_id, expected_mtime=item.mtime_ns)
                    guard = originals.enter_context(ExitStack())
                    handles[item.relative_path] = (guard.enter_context(context), guard)
                self._emit("BEFORE_SOURCE_REMOVAL")
                validate_family(plan)
                for item in plan.members:
                    handle, guard = handles[item.relative_path]
                    journal.append("SOURCE_REMOVE_INTENT", member=item.relative_path)
                    remove_verified_handle(handle)
                    # Closing this file handle makes the deletion visible before its journal checkpoint.
                    guard.close()
                    journal.append("SOURCE_REMOVED", member=item.relative_path)
                    self._emit("SOURCE_REMOVED", item)
                self._emit("BEFORE_MOVE_COMMIT")
                journal.append("MOVE_COMMITTED")
            return MoveOutcome("MOVE_COMMITTED", "VAULT_RETAINED", plan.tx_id)
        except Exception as exc:
            if journal is not None:
                try:
                    journal.append("PARTIAL", extra={"error": type(exc).__name__})
                except (OSError, ValueError, sqlite3.Error):
                    pass
            return MoveOutcome("PARTIAL", type(exc).__name__ + ":" + str(exc), plan.tx_id)

    def _restore_originals(self, plan: TransferPlan, *, vault_only=False, removal_intents=None) -> MoveOutcome:
        try:
            _reject_reparse(plan.source_root)
            _reject_reparse(self.vault_root / plan.tx_id)
            source = plan.source_root
            vault = self.vault_root / plan.tx_id
            if not source.is_dir():
                raise TransferPreflightError("ORIGINAL_ROOT_UNAVAILABLE")
            restore_root = vault
            try:
                self._verify_copy(plan, vault)
            except (OSError, ValueError):
                if vault_only:
                    raise
                # A damaged vault does not destroy the independently verified
                # destination. Restore originals from that copy if intact.
                self._verify_copy(plan, plan.dest_root)
                restore_root = plan.dest_root
            if removal_intents is None:
                removal_intents = {e["member"] for e in self._events(plan.tx_id)
                                   if e["stage"] == "SOURCE_REMOVE_INTENT"}
            absent = []
            for member in plan.members:
                target = source / member.relative_path
                if target.is_file() and not target.is_symlink():
                    if file_sha256(target) != member.sha256_hex:
                        raise TransferPreflightError("ORIGINAL_CONFLICT:" + member.relative_path)
                elif target.exists() or target.is_symlink():
                    raise TransferPreflightError("ORIGINAL_UNSAFE:" + member.relative_path)
                else:
                    if member.relative_path not in removal_intents:
                        raise TransferPreflightError("UNEXPLAINED_MISSING_ORIGINAL:" + member.relative_path)
                    archived = restore_root / member.relative_path
                    absent.append(replace(
                        member, source_path=archived, destination_path=target,
                        mtime_ns=archived.stat().st_mtime_ns, file_id=None,
                    ))
            if absent:
                restore_plan = TransferPlan(
                    tx_id="restore-" + uuid4().hex, source_root=restore_root,
                    dest_root=source, members=tuple(absent), mode="COPY", restore_subset=True
                )
                outcome = VerifiedCopyService(self.journal_root, internal=True).commit(restore_plan)
                if outcome.status != "COMMITTED":
                    raise IOError("RESTORE_COPY_FAILED:" + str(outcome.diagnostic))
            self._verify_copy(plan, source)
            diagnostic = ("ORIGINALS_RESTORED_FROM_VERIFIED_DESTINATION"
                          if restore_root != vault else "ORIGINALS_HASH_VERIFIED")
            return MoveOutcome("RECOVERED", diagnostic, plan.tx_id)
        except Exception as exc:
            return MoveOutcome("CONFLICT_NEEDS_USER",
                               type(exc).__name__ + ":" + str(exc), plan.tx_id)

    def _events(self, tx_id):
        return read_events(self.journal_root, tx_id)

    def _published_ids(self, plan):
        events = self._events(plan.tx_id + "-destination")
        if not events or latest_event(events)["stage"] != "COMMITTED":
            raise TransferPreflightError("DESTINATION_JOURNAL_INCOMPLETE")
        ids = {event["member"]: event.get("extra", {}).get("file_id") for event in events
               if event["stage"] == "PUBLISHED"}
        if any(not ids.get(item.relative_path) for item in plan.members):
            raise TransferPreflightError("DESTINATION_IDENTITY_UNAVAILABLE")
        return ids

    def inventory(self):
        """Read-only inventory of stored operations, including interrupted rollbacks."""
        rows = {}
        for manifest in sorted(self.journal_root.glob("*.plan.json")):
            tx_id = manifest.name[:-len(".plan.json")]
            try:
                plan = self._load_manifest(manifest)
                rows[tx_id] = (plan, self._state(tx_id))
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                rows[tx_id] = (None, "CONFLICT_NEEDS_USER")
        from . import copy_manifest
        for manifest in sorted(self.journal_root.glob("*.copy-plan.json")):
            tx_id = manifest.name[:-len(".copy-plan.json")]
            try:
                events = self._events(tx_id)
                if events and latest_event(events)["stage"] == "COMMITTED":
                    continue
                if tx_id in rows:
                    raise ValueError("TRANSACTION_ID_CONFLICT")
                rows[tx_id] = (copy_manifest.load(self.journal_root, tx_id), "COPY_INTERRUPTED")
            except (OSError, ValueError, KeyError, TypeError):
                rows[tx_id] = (None, "CONFLICT_NEEDS_USER")
        # Manifest-less older COPY logs have no immutable preview. Use parent
        # journal links to suppress internal children without trusting name prefixes.
        manifest_ids = {p.name.split(".", 1)[0] for p in self.journal_root.glob("*.json")
                        if p.name.endswith((".plan.json", ".copy-plan.json"))}
        child_ids = {tx + suffix for tx in rows for suffix in (
            "-vault", "-destination", "-rollback", "-degraded-recovery")}
        legacy = {}
        for path in self.journal_root.glob("*.jsonl"):
            try:
                events = self._events(path.stem)
                if not events:
                    continue
                extra = events[0].get("extra", {})
                children = extra.get("children", [])
                if isinstance(children, list):
                    child_ids.update(k for k in children if isinstance(k, str))
                if extra.get("internal") or latest_event(events)["stage"] in TERMINAL_STAGES:
                    continue
                legacy[path.stem] = (None, "LEGACY_REVIEW_REQUIRED")
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                legacy[path.stem] = (None, "CONFLICT_NEEDS_USER")
        for key, diagnostic in legacy.items():
            if key not in manifest_ids and key not in child_ids:
                rows[key] = diagnostic
        return rows

    def _state(self, tx_id):
        try:
            events = self._events(tx_id)
        except TornJournal as torn:
            stages = [row["stage"] for row in torn.events]
            if ("RECOVERY_VAULT_VERIFIED" not in stages or "SOURCE_REMOVE_INTENT" not in stages
                    or "MOVE_COMMITTED" in stages or "ORIGINALS_RECOVERED" in stages
                    or self._events(tx_id + "-rollback")):
                raise TransferPreflightError("AMBIGUOUS_DAMAGED_MOVE_JOURNAL")
            saved = self._events(tx_id + "-degraded-recovery")
            digest = file_sha256(self.journal_root / (tx_id + ".jsonl"))
            if (saved and saved[-1]["stage"] == "ORIGINALS_RECOVERED_DEGRADED"
                    and saved[-1]["extra"].get("journal_sha256") == digest):
                return "RECOVERED_DEGRADED"
            return "DEGRADED_RESTORE_ONLY"
        rollback = self._events(tx_id + "-rollback")
        if rollback:
            return "RESTORED" if latest_event(rollback)["stage"] == "RESTORED" else "ROLLBACK_PENDING"
        if events and latest_event(events)["stage"] in ("MOVE_COMMITTED", "ORIGINALS_RECOVERED"):
            return latest_event(events)["stage"]
        return "INTERRUPTED"

    def recover(self, plan, *, confirmation_id=None):
        return self.recover_one(plan.tx_id, confirmation_id=confirmation_id, expected_plan=plan)

    def recover_one(self, tx_id, *, confirmation_id, expected_plan=None):
        if confirmation_id != tx_id or expected_plan is None:
            return MoveOutcome("CONFIRMATION_REQUIRED", "REVIEW_STORED_PLAN", tx_id)
        try:
            from . import copy_manifest
            copy_path = copy_manifest.manifest_path(self.journal_root, tx_id)
            if copy_path.is_file():
                if (self.journal_root / (tx_id + ".plan.json")).exists():
                    raise TransferPreflightError("TRANSACTION_ID_CONFLICT")
                plan = copy_manifest.load(self.journal_root, tx_id)
                if expected_plan != plan:
                    raise TransferPreflightError("RECOVERY_MANIFEST_CHANGED")
                if isinstance(plan, TransferPlan):
                    return VerifiedCopyService(self.journal_root).commit(plan)
                from .multi_root_copy import VerifiedMultiRootCopyService
                return VerifiedMultiRootCopyService(self.journal_root).commit(plan)
            with transaction_lock(self.journal_root, tx_id):
                plan = self._load_manifest(self.journal_root / (tx_id + ".plan.json"))
                if expected_plan != plan:
                    raise TransferPreflightError("RECOVERY_MANIFEST_CHANGED")
                state = self._state(tx_id)
                if state == "DEGRADED_RESTORE_ONLY":
                    try:
                        self._events(tx_id)
                    except TornJournal as torn:
                        intended = {e["member"] for e in torn.events if e["stage"] == "SOURCE_REMOVE_INTENT"}
                    else:
                        raise TransferPreflightError("JOURNAL_CHANGED_DURING_RECOVERY")
                    restored = self._restore_originals(plan, vault_only=True, removal_intents=intended)
                    if restored.status != "RECOVERED":
                        return restored
                    original_log = self.journal_root / (tx_id + ".jsonl")
                    TransferJournal(self.journal_root, tx_id + "-degraded-recovery").append(
                        "ORIGINALS_RECOVERED_DEGRADED", extra={"journal_sha256": file_sha256(original_log)})
                    return MoveOutcome("RECOVERED_DEGRADED", "TORN_JOURNAL_PRESERVED_VAULT_VERIFIED", tx_id)
                if state == "ROLLBACK_PENDING":
                    return self._rollback_locked(plan, state)
                if state != "INTERRUPTED":
                    raise TransferPreflightError("TRANSACTION_ALREADY_FINISHED")
                try:
                    self._verify_copy(plan, plan.source_root)
                    outcome = MoveOutcome("SOURCE_INTACT", "NO_SOURCE_REMOVAL_DETECTED", tx_id)
                except (OSError, ValueError):
                    outcome = self._restore_originals(plan)
                if outcome.status in ("RECOVERED", "SOURCE_INTACT"):
                    TransferJournal(self.journal_root, tx_id).append("ORIGINALS_RECOVERED")
                return outcome
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            return MoveOutcome("CONFLICT_NEEDS_USER", str(exc), tx_id)

    def recover_unfinished(self):
        """Return read-only diagnostics. Every write requires a reviewed plan and explicit consent."""
        return {tx_id: MoveOutcome(state, "REVIEW_STORED_TRANSACTION", tx_id)
                for tx_id, (_, state) in self.inventory().items()
                if state in ("INTERRUPTED", "DEGRADED_RESTORE_ONLY", "COPY_INTERRUPTED",
                             "ROLLBACK_PENDING", "CONFLICT_NEEDS_USER", "LEGACY_REVIEW_REQUIRED")}

    def rollback(self, plan, *, confirmation_id=None):
        if confirmation_id != plan.tx_id or plan.mode != "MOVE":
            return MoveOutcome(tx_id=plan.tx_id)
        try:
            with transaction_lock(self.journal_root, plan.tx_id):
                saved = self._load_manifest(self.journal_root / (plan.tx_id + ".plan.json"))
                if saved != plan:
                    raise TransferPreflightError("RECOVERY_MANIFEST_CHANGED")
                return self._rollback_locked(saved, self._state(saved.tx_id))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            return MoveOutcome("CONFLICT_NEEDS_USER", str(exc), plan.tx_id)

    def _rollback_locked(self, plan, state):
        if state == "RESTORED":
            self._verify_copy(plan, plan.source_root)
            return MoveOutcome("RESTORED", "ORIGINALS_HASH_VERIFIED", plan.tx_id)
        if state not in ("MOVE_COMMITTED", "ROLLBACK_PENDING"):
            raise TransferPreflightError("MOVE_NOT_COMMITTED")
        published = self._published_ids(plan)
        previous = self._events(plan.tx_id + "-rollback")
        intents = {e["member"] for e in previous if e["stage"] == "DESTINATION_REMOVE_INTENT"}
        present = []
        for item in plan.members:
            path = item.destination_path
            _reject_reparse(path)
            if path.exists():
                metadata = path.stat()
                if (tuple(published[item.relative_path]) != (metadata.st_dev, metadata.st_ino)
                        or file_sha256(path) != item.sha256_hex):
                    raise TransferPreflightError("DESTINATION_CHANGED")
                present.append(item)
            elif item.relative_path not in intents:
                raise TransferPreflightError("DESTINATION_MISSING")
        journal = TransferJournal(self.journal_root, plan.tx_id + "-rollback")
        journal.append("ROLLBACK_PREPARED")
        restored = self._restore_originals(plan)
        if restored.status != "RECOVERED":
            return restored
        paths = [m.source_path for m in plan.members] + [m.destination_path for m in present]
        with pin_directories(parents_of(paths)), ExitStack() as originals, ExitStack() as copies:
            for item in plan.members:
                originals.enter_context(verified_handle(item.source_path, item))
            handles = {}
            for item in present:
                context = verified_handle(item.destination_path, item, remove=True,
                                          expected_id=published[item.relative_path])
                guard = copies.enter_context(ExitStack())
                handles[item.relative_path] = (guard.enter_context(context), guard)
            journal.append("ORIGINALS_VERIFIED")
            for item in present:
                journal.append("DESTINATION_REMOVE_INTENT", member=item.relative_path)
                handle, guard = handles[item.relative_path]
                remove_verified_handle(handle)
                guard.close()
                journal.append("DESTINATION_REMOVED", member=item.relative_path)
                self._emit("DESTINATION_REMOVED", item)
            journal.append("RESTORED")
        return MoveOutcome("RESTORED", "VAULT_RETAINED", plan.tx_id)
