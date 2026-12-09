"""CM15: conservative dual-root JPG/RAW/XMP COPY with preflight across roots.

Original photos are never deleted or modified. Destination uses explicit
JPG/ and RAW/ prefixes, so the same basename cannot silently collide.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Sequence
from uuid import uuid4

from ..core import record_outcome
from ..engine import PhotoAnalysis
from .plan import (
    COMPANION_EXTENSIONS, DecisionSnapshot, PlannedMember, TransferPlan, prepare_copy_plan
)
from .preflight import (
    TransferPreflightError, validate_roots, _reject_reparse, validate_capacity
)
from . import copy_manifest
from .journal import TransferJournal, latest_event, read_events
from .windows_locks import transaction_lock
from .copy_transaction import CopyOutcome, VerifiedCopyService


@dataclass(frozen=True)
class MultiRootTransferPlan:
    tx_id: str
    source_root: Path
    raw_root: Path
    dest_root: Path
    plans: tuple[TransferPlan,...]
    members: tuple[PlannedMember,...]
    mode: str = "COPY"
    run_id: str | None = None
    decisions: tuple[DecisionSnapshot, ...] = ()


def prepare_dual_root_copy(
    jpg_root: Path, raw_root: Path, dest_root: Path,
    selected_records: Sequence[PhotoAnalysis], *, expected_keep: bool = True
) -> MultiRootTransferPlan:
    for root in (jpg_root, raw_root, dest_root):
        _reject_reparse(Path(root))
    source = Path(jpg_root).resolve(strict=True)
    raw = Path(raw_root).resolve(strict=True)
    if not source.is_dir() or not raw.is_dir() or source==raw:
        raise TransferPreflightError("INVALID_INDEPENDENT_SOURCE_ROOTS")
    if raw.is_relative_to(source) or source.is_relative_to(raw):
        raise TransferPreflightError("NESTED_SOURCE_ROOTS_UNSAFE")
    dest = Path(dest_root).resolve(strict=False)
    validate_roots(source,dest/"JPG")
    validate_roots(raw,dest/"RAW")
    if dest.is_relative_to(source) or dest.is_relative_to(raw):
        raise TransferPreflightError("DESTINATION_INSIDE_SOURCE")
    if source.is_relative_to(dest) or raw.is_relative_to(dest):
        raise TransferPreflightError("SOURCE_INSIDE_DESTINATION")
    if not isinstance(expected_keep, bool):
        raise TransferPreflightError("INVALID_TRANSFER_SELECTION")
    selected = [record for record in selected_records
                if record_outcome(record) is expected_keep]
    if not selected:
        raise TransferPreflightError("EMPTY_TRANSFER_SELECTION")
    selected_by_root={source:set(),raw:set()}
    for record in selected:
        physical=[record.asset.path,*record.asset.companions]
        for path in physical:
            item=Path(path)
            try:
                _reject_reparse(item)
                absolute=item.resolve(strict=True)
            except OSError as exc:
                raise TransferPreflightError("SOURCE_MISSING:"+str(item.name)) from exc
            owner=(source if absolute.is_relative_to(source) else
                   raw if absolute.is_relative_to(raw) else None)
            if owner is None:
                raise TransferPreflightError("FAMILY_MEMBER_OUTSIDE_SOURCE_ROOTS")
            selected_by_root[owner].add(
                absolute.relative_to(owner).as_posix()
            )
    plans=[]
    if selected_by_root[source]:
        plans.append(prepare_copy_plan(
            source,dest/"JPG",sorted(selected_by_root[source])
        ))
    if selected_by_root[raw]:
        plans.append(prepare_copy_plan(
            raw,dest/"RAW",sorted(selected_by_root[raw])
        ))
    members=tuple(member for plan in plans for member in plan.members)
    if not members:
        raise TransferPreflightError("EMPTY_TRANSFER_PLAN")
    validate_capacity(dest, sum(m.size_bytes for m in members))
    return MultiRootTransferPlan(
        tx_id=str(uuid4()),source_root=source,raw_root=raw,
        dest_root=dest,plans=tuple(plans),members=members
    )


class VerifiedMultiRootCopyService:
    def __init__(self, journal_root: Path):
        self.journal_root = Path(journal_root)

    def _pending(self, plan, service, resume):
        if plan.mode != "COPY" or not plan.plans:
            raise TransferPreflightError("EXPECTED_NONEMPTY_COPY")
        allowed = {(plan.source_root, plan.dest_root / "JPG"), (plan.raw_root, plan.dest_root / "RAW")}
        for source in (plan.source_root, plan.raw_root):
            validate_roots(source, plan.dest_root)
            if self.journal_root.resolve(strict=False).is_relative_to(source):
                raise TransferPreflightError("JOURNAL_INSIDE_SOURCE")
        # RAW pairing uses the same root-relative directory and case-folded stem
        # even when one of the roots contained no selected member at preview.
        expected = {m.source_path for m in plan.members}
        families = {}
        for member in plan.members:
            relative = Path(member.relative_path)
            families.setdefault(relative.parent, set()).add(relative.stem.casefold())
        for root in (plan.source_root, plan.raw_root):
            for parent, stems in families.items():
                directory = root / parent
                _reject_reparse(directory)
                if directory.exists():
                    for item in directory.iterdir():
                        if (item.stem.casefold() in stems and item.suffix.casefold() in COMPANION_EXTENSIONS
                                and item not in expected):
                            raise TransferPreflightError("FAMILY_CHANGED_SINCE_PREVIEW")
        ids = {plan.tx_id}
        pending = []
        for child in plan.plans:
            roots = (child.source_root, child.dest_root)
            if child.tx_id in ids or roots not in allowed or child.restore_subset:
                raise TransferPreflightError("INVALID_COPY_SUBPLAN")
            allowed.remove(roots)
            ids.add(child.tx_id)
            pending.append(service.pending(child, resume=resume))
        if tuple(m for p in plan.plans for m in p.members) != plan.members:
            raise TransferPreflightError("COPY_FAMILY_MISMATCH")
        validate_capacity(plan.dest_root, sum(m.size_bytes for todo, _ in pending for m in todo))
        return pending

    def commit(self, plan: MultiRootTransferPlan) -> CopyOutcome:
        published = []
        resume = False
        try:
            path = copy_manifest.manifest_path(self.journal_root, plan.tx_id)
            resume = path.is_file()
            if resume and copy_manifest.load(self.journal_root, plan.tx_id) != plan:
                raise TransferPreflightError("COPY_MANIFEST_CHANGED")
            service = VerifiedCopyService(self.journal_root, internal=True)
            self._pending(plan, service, resume)
            with ExitStack() as locks:
                for tx_id in sorted([plan.tx_id] + [child.tx_id for child in plan.plans]):
                    locks.enter_context(transaction_lock(self.journal_root, tx_id))
                pending = self._pending(plan, service, resume)
                events = read_events(self.journal_root, plan.tx_id)
                if not resume:
                    if events:
                        raise TransferPreflightError("TRANSACTION_ALREADY_STARTED")
                    copy_manifest.persist(self.journal_root, plan)
                journal = TransferJournal(self.journal_root, plan.tx_id)
                if not events:
                    journal.append("PREPARED", extra={"children": [p.tx_id for p in plan.plans],
                                                      "decisions": plan.decisions, "run_id": plan.run_id})
                for child, (todo, owned) in zip(plan.plans, pending):
                    result = service.publish(child, todo, owned)
                    published.extend((child.dest_root / rel).relative_to(plan.dest_root).as_posix()
                                     for rel in result.copied)
                    if result.status != "COMMITTED":
                        status = "PARTIAL" if published else "ABORTED"
                        journal.append(status, extra={"child": child.tx_id})
                        return CopyOutcome(plan.tx_id, status, tuple(published), result.diagnostic)
                with ExitStack() as guards:
                    for child, (_, owned) in zip(plan.plans, pending):
                        guards.enter_context(service.verified_destinations(child, owned))
                    if not events or latest_event(events)["stage"] != "COMMITTED":
                        journal.append("COMMITTED", extra={"count": len(published)})
                return CopyOutcome(plan.tx_id, "COMMITTED", tuple(published))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            status = "CONFLICT_NEEDS_USER" if resume else ("PARTIAL" if published else "ABORTED")
            return CopyOutcome(plan.tx_id, status, tuple(published), str(exc))
