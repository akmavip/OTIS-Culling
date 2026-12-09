"""Carry an explicit review only across an attested physical photo family."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re


def _hash(fingerprint):
    value = (fingerprint or {}).get("sha256")
    return value.lower() if isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{64}", value) else None


def _member(root, relative, fingerprint):
    value = _hash(fingerprint)
    if root is None or not value or not relative:
        return None
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or path.drive:
        return None
    return (str(Path(root)), path.as_posix(), value)


def _family(record, roots):
    paths = (record.asset.path, *record.asset.companions)
    result = []
    for path in paths:
        root = next((r for r in roots if r and path.is_relative_to(r)), None)
        item = _member(root, path.relative_to(root).as_posix() if root else "",
                       record.source_fingerprints.get(str(path)))
        if item is None:
            return None
        result.append(item)
    if len({(root.casefold(), rel.casefold()) for root, rel, _ in result}) != len(result):
        return None
    return (result[0], *sorted(result[1:]))


def _saved_family(primary, companions, roots):
    result = [_member(roots.get(m["role"]), m["relative"], m.get("analysis_fingerprint"))
              for m in (primary, *companions)]
    if any(m is None for m in result):
        return None
    return (result[0], *sorted(result[1:]))


def _ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS v3_verified_review_locks (
               asset_id TEXT PRIMARY KEY, family_json TEXT NOT NULL, choice INTEGER CHECK(choice IN (0,1)))""")


def remember_review_lock(db, record, roots):
    # Called only for explicit review/undo/redo, inside its owning transaction.
    family = _family(record, roots)
    if not family and record.status == "PENDING" and not record.source_fingerprints:
        # A user may choose a pending frame before the worker measures it.
        # Attest that explicit click to the disk content visible at that time.
        from copy import copy
        from ..sources.fingerprints import capture_source_fingerprints
        try:
            pending = copy(record)
            pending.source_fingerprints = capture_source_fingerprints((record.asset.path, *record.asset.companions))
            family = _family(pending, roots)
        except OSError:
            pass
    if family:
        _ensure(db)
        db.execute("INSERT OR REPLACE INTO v3_verified_review_locks VALUES(?,?,?)",
                   (record.asset.asset_id, json.dumps(family), record.decision.override))


class ReviewLocks:
    def __init__(self, db, roots):
        self.db, self.roots = db, roots
        self.by_path = defaultdict(dict)
        self.directory_names = {}
        _ensure(db)
        # Select only this album's member identities. Keep the latest snapshot
        # per exact primary path, including a newer withdrawn/unverified choice.
        args = [str(p) if p else None for p in roots]
        rows = db.execute("""SELECT r.source_root,r.raw_root,a.asset_id,
                    json_extract(a.payload_json,'$.primary'),json_extract(a.payload_json,'$.companions'),
                    json_extract(a.payload_json,'$.decision.override'),
                    json_extract(a.payload_json,'$.pair_conflict')
                FROM session_catalog r JOIN run_photo_snapshots a USING(run_id)
                WHERE (r.source_root IN (?,?) OR r.raw_root IN (?,?))
                AND (COALESCE(json_extract(r.settings_json,'$.workflow_version'),2)<3 OR EXISTS (
                    SELECT 1 FROM ui_review_history h WHERE h.run_id=r.run_id AND h.asset_id=a.asset_id))
                ORDER BY r.created_at_utc DESC,r.rowid DESC""", args + args)
        for jpg, raw, old_id, primary, companions, choice, conflict in rows:
            primary = json.loads(primary)
            locations = {"JPG": jpg, "RAW": raw}
            root = locations.get(primary["role"])
            if not root:
                continue
            exact = (str(Path(root)), Path(primary["relative"]).as_posix())
            key = tuple(v.casefold() for v in exact)
            if exact not in self.by_path[key]:
                self.by_path[key][exact] = (old_id, choice, None if conflict else
                        _saved_family(primary, json.loads(companions or "[]"), locations))

    def _unambiguous(self, family):
        # Check only directories containing an actual prior lock. This also
        # guards the first provisional result before the scan sees its twin.
        for root, relative, _ in family:
            parent = Path(root)
            for name in Path(relative).parts:
                spelling = name.casefold()
                if parent not in self.directory_names:
                    try:
                        with os.scandir(parent) as entries:
                            self.directory_names[parent] = Counter(entry.name.casefold() for entry in entries)
                    except OSError:
                        return False
                if self.directory_names[parent][spelling] != 1:
                    return False
                parent = parent / name
        return True

    def choice(self, record):
        family = _family(record, self.roots)
        if not family:
            return None
        explicit = self.db.execute("SELECT family_json,choice FROM v3_verified_review_locks WHERE asset_id=?",
                                   (record.asset.asset_id,)).fetchone()
        if explicit:
            before = tuple(tuple(m) for m in json.loads(explicit[0]))
            # A sidecar discovered after a live click may extend the same
            # primary. Replaced or removed known members invalidate the lock.
            if before[0] == family[0] and set(before).issubset(family) and explicit[1] is not None:
                return bool(explicit[1])
            return None
        if record.asset.pair_conflict or record.status != "OK":
            return None
        root, rel, _ = family[0]
        candidates = self.by_path.get((root.casefold(), rel.casefold()), {})
        old = candidates.get((root, rel))
        if len(candidates) != 1 or old is None:
            return None
        old_id, choice, saved = old
        if choice is None or saved != family or not self._unambiguous(family):
            return None
        # A durable null means the previous action was undone. A conflicting
        # current choice cannot be attributed to this immutable snapshot.
        current = self.db.execute("SELECT override_json FROM ui_review_current WHERE asset_id=?", (old_id,)).fetchone()
        if current and json.loads(current[0]) is not bool(choice):
            return None
        return bool(choice)


def applied_run_choices(db, run_id):
    """Latest explicitly applied choices from this run, when its ledger is available."""
    if not db.execute(
        "SELECT 1 FROM pragma_table_info('ui_review_history') WHERE name='run_id'"
    ).fetchone():
        return {}
    choices = {"true": True, "false": False}
    return {
        asset_id: choices.get(after)
        for asset_id, after in db.execute(
            "SELECT asset_id,after_json FROM ui_review_history WHERE run_id=? AND applied=1 ORDER BY id",
            (run_id,),
        )
    }


def restore_scan_choice(window, record, *, final=False):
    from ..diagnostics.delivery_patch import fresh_run_active
    if fresh_run_active(window):
        record.decision.override = None
        record.decision.restored_override = False
        return None
    if window.settings.workflow_version < 3:
        return window.session_store.load_override(record.asset.asset_id)
    roots = window.source_folder, window.raw_folder
    scope = window._live_generation, roots, final
    if getattr(window, "_verified_locks_scope", None) != scope:
        window._verified_locks = ReviewLocks(window.session_catalog.connection, roots)
        window._verified_locks_scope = scope
    choice = window._verified_locks.choice(record)
    # The worker may return cached analysis. Only the matching active review
    # ledger can restore or clear a manual override for this source identity.
    record.decision.override = choice
    return choice
