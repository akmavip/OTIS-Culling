"""CM13 persisted project lifecycle. Database forget never removes photos."""
from pathlib import Path

from ..storage.repository import ProjectRepository


class ProjectService:
    def __init__(self, repo: ProjectRepository):
        self.repo = repo

    def list_runs(self) -> list[str]:
        return self.repo.list_runs()

    def inspect_run(self, run_id: str) -> tuple[str, ...]:
        roots = self.repo.connection.execute(
            "SELECT sr.canonical_path FROM source_roots sr "
            "JOIN runs r ON r.project_id=sr.project_id WHERE r.run_id=?",
            (run_id,)
        ).fetchall()
        if not roots:
            return ("RUN_NOT_FOUND",)
        issues = []
        for row in roots:
            root = Path(row["canonical_path"])
            if not root.is_dir():
                issues.append("SOURCE_ROOT_MISSING")
            elif root.is_symlink() or (hasattr(root, "is_junction") and root.is_junction()):
                issues.append("SOURCE_REPARSE_UNSAFE")
        return tuple(dict.fromkeys(issues))

    def forget_project(self, project_id: str) -> bool:
        """Purge only our DB metadata, never file system user content."""
        with self.repo._write() as db:
            found = db.execute(
                "SELECT 1 FROM projects WHERE project_id=?", (project_id,)
            ).fetchone()
            if found is None:
                return False
            runs = [row["run_id"] for row in db.execute(
                "SELECT run_id FROM runs WHERE project_id=?", (project_id,)
            ).fetchall()]
            roots = [row["root_id"] for row in db.execute(
                "SELECT root_id FROM source_roots WHERE project_id=?", (project_id,)
            ).fetchall()]
            for run_id in runs:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='review_actions'"
                ).fetchone():
                    db.execute("DELETE FROM review_actions WHERE run_id=?", (run_id,))
                for table in ("decision_history", "decisions", "legacy_imports",
                              "run_assets"):
                    db.execute("DELETE FROM " + table + " WHERE run_id=?", (run_id,))
                db.execute("DELETE FROM runs WHERE run_id=?", (run_id,))
            for root_id in roots:
                db.execute("DELETE FROM photo_assets WHERE root_id=?", (root_id,))
                db.execute("DELETE FROM source_roots WHERE root_id=?", (root_id,))
            db.execute("DELETE FROM projects WHERE project_id=?", (project_id,))
        return True
