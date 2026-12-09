"""CM02: non-destructive, idempotent import of pre-SQLite manual decisions."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json

from ..domain.contracts import MigrationReport
from .repository import ProjectRepository


def migrate_legacy_overrides(
    json_path: Path, *, repo: ProjectRepository, run_id: str
) -> MigrationReport:
    """Keep legacy JSON byte-for-byte intact, even after successful migration.

    Invalid legacy files must not reset the new DB. Unknown IDs are counted
    as skipped and never create orphan decisions.
    """
    source = Path(json_path)
    if not source.is_file():
        return MigrationReport(imported=0, skipped=0, errors=("LEGACY_FILE_MISSING",))
    try:
        data_bytes = source.read_bytes()
        parsed = json.loads(data_bytes.decode("utf-8-sig"))
        if not isinstance(parsed, dict):
            raise ValueError("LEGACY_NOT_DICTIONARY")
    except (OSError, UnicodeError, ValueError, TypeError):
        return MigrationReport(imported=0, skipped=0, errors=("INVALID_JSON",))
    mapped: dict[str, bool] = {}
    invalid = 0
    for key, value in parsed.items():
        if isinstance(key, str) and key and isinstance(value, bool):
            mapped[key] = value
        else:
            invalid += 1
    fingerprint = sha256(data_bytes).hexdigest()
    imported, skipped = repo._import_legacy_mapping(run_id, mapped, fingerprint)
    return MigrationReport(imported=imported, skipped=skipped + invalid)
