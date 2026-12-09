"""CM10: validated immutable settings draft, atomic optional DB commit."""
from __future__ import annotations

from dataclasses import replace
import json

from ..domain.settings import (
    CullingSettings, serialize_settings, validate_settings
)
from ..storage.repository import ProjectRepository, StaleRevisionError


class SettingsController:
    def __init__(self, active: CullingSettings | None = None, *,
                 repository: ProjectRepository | None = None,
                 run_id: str | None = None):
        self.repository = repository
        self.run_id = run_id
        if active is None and repository is not None and run_id is not None:
            row = repository.connection.execute(
                "SELECT settings_json FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise ValueError("RUN_NOT_FOUND")
            active = validate_settings(json.loads(row["settings_json"]))
        self.active = active or CullingSettings()
        self.draft: CullingSettings | None = None
        self._revision: int | None = None

    def open_draft(self) -> CullingSettings:
        self.draft=replace(self.active)
        if self.repository is not None and self.run_id is not None:
            self._revision=self.repository._version(self.run_id)
        return self.draft

    def set_draft(self, name: str, value) -> CullingSettings:
        if self.draft is None:
            raise RuntimeError("SETTINGS_DRAFT_NOT_OPEN")
        candidate=validate_settings({
            **serialize_settings(self.draft),name:value
        })
        self.draft=candidate
        return candidate

    def reset_draft(self) -> CullingSettings:
        if self.draft is None:
            raise RuntimeError("SETTINGS_DRAFT_NOT_OPEN")
        self.draft=CullingSettings()
        return self.draft

    def discard(self) -> None:
        self.draft=None
        self._revision=None

    def commit(self) -> CullingSettings:
        if self.draft is None:
            raise RuntimeError("SETTINGS_DRAFT_NOT_OPEN")
        final=validate_settings(serialize_settings(self.draft))
        if self.repository is not None and self.run_id is not None:
            with self.repository._write() as db:
                current=self.repository._version(self.run_id)
                if current!=self._revision:
                    raise StaleRevisionError("SETTINGS_REVISION_CHANGED")
                db.execute("UPDATE runs SET settings_json=?,revision=? WHERE run_id=?",
                           (json.dumps(serialize_settings(final),ensure_ascii=False,
                                       sort_keys=True),current+1,self.run_id))
        self.active=final
        self.discard()
        return final
