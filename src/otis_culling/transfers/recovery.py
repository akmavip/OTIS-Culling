"""CM16 non-destructive recovery inventory. Never auto-delete source photos."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .plan import TransferPlan, file_sha256


@dataclass(frozen=True)
class RecoveryInspection:
    status: str
    verified_destination_members: tuple[str,...]
    diagnostics: tuple[str,...]
    safe_to_delete_original: bool = False


def inspect_interrupted_transfer(plan:TransferPlan,journal_root:Path)->RecoveryInspection:
    verified=[]
    problems=[]
    for member in plan.members:
        source=member.source_path
        dest=member.destination_path
        if not source.is_file():
            problems.append("ORIGINAL_SOURCE_MISSING:"+member.relative_path)
        elif file_sha256(source)!=member.sha256_hex:
            problems.append("ORIGINAL_CHANGED:"+member.relative_path)
        if dest.is_file():
            if file_sha256(dest)==member.sha256_hex:
                verified.append(member.relative_path)
            else:
                problems.append("DESTINATION_CONFLICT:"+member.relative_path)
        elif dest.exists() or dest.is_symlink():
            problems.append("DESTINATION_UNSAFE:"+member.relative_path)
    if problems:
        state="CONFLICT_NEEDS_USER"
    elif verified:
        state="NEEDS_MANUAL_RECOVERY"
    else:
        state="NOT_PUBLISHED"
    return RecoveryInspection(
        state,tuple(sorted(verified)),tuple(problems),
        safe_to_delete_original=False
    )
