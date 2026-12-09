"""Run snapshots are independent of the user's mutable profile catalog."""
from copy import deepcopy
from dataclasses import replace
import sqlite3
import json
import pytest

from otis_culling.core import CullingSettings
from otis_culling.otis_profiles import FACTORY, ProfileStore, factory_snapshot, snapshot_settings
from otis_culling.storage.session_catalog import SessionCatalog


def test_profile_migration_and_atomic_independent_modes(tmp_path):
    db = sqlite3.connect(tmp_path / "profiles.db")
    store = ProfileStore(db, replace(CullingSettings(), minimum_eye_openness=.16))
    custom, mode = store.default()
    assert mode == "automatic"
    inherited = store.snapshot(custom, mode)
    assert inherited["name"] == "Cấu hình đang dùng của tôi"
    assert inherited["params"]["minimum_eye_openness"] == .16
    edited = deepcopy(inherited)
    edited["params"]["intentional_tilt_deg"] = 20
    edited["params"]["tilt_enabled"] = True
    edited["rules"]["EYE_UNCERTAIN"]["action"] = "review"
    portrait = store.save(edited, "Chân dung", copy=True)
    group = store.save(factory_snapshot("automatic"), "Ảnh nhóm")
    store.set_default(portrait, "automatic")
    db.close()

    db = sqlite3.connect(tmp_path / "profiles.db")
    store = ProfileStore(db, CullingSettings())
    assert store.default() == (portrait, "automatic")
    assert store.snapshot(group, mode)["params"]["intentional_tilt_deg"] == 10
    auto = store.snapshot(portrait, "automatic")
    assert auto["rules"]["EYE_UNCERTAIN"]["action"] == "review"
    assert auto["rules"]["EYES_CLOSED"]["action"] == "reject"
    stale = deepcopy(auto)
    store.save(auto, "Thử lại")
    with pytest.raises(ValueError):
        store.save(stale, "Xung đột")
    assert store.snapshot(portrait, "automatic")["name"] == "Thử lại"
    db.close()


def test_archived_profile_survives_rename_edit_delete(tmp_path):
    catalog = SessionCatalog(tmp_path / "catalog.db")
    store = ProfileStore(catalog.connection, CullingSettings())
    assert store.choices() == [(FACTORY, "OTIS mặc định")]
    assert store.default() == (FACTORY, "automatic")
    draft = factory_snapshot("automatic", less_review_policy_version=0)
    draft["params"]["minimum_eye_openness"] = .10
    key = store.save(draft, "Tự nhiên")
    store.set_default(key, "automatic")
    snapshot = store.snapshot(key, "automatic")
    settings = snapshot_settings(CullingSettings(workflow_version=3), snapshot)
    entry = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[], settings=settings)
    snapshot["params"]["minimum_eye_openness"] = .16
    store.save(snapshot, "Đổi tên")
    store.delete(store.snapshot(key, "automatic"))
    archived = catalog.load_run_snapshot(entry.run_id)[2].decision_policy
    assert (archived["name"], archived["version"], archived["params"]["minimum_eye_openness"]) == ("Tự nhiên", 1, .10)
    assert store.default() == (FACTORY, "automatic")
    assert archived.get("less_review_policy_version", 0) == 0
    catalog.close()
def test_v7_default_migration_is_once_and_preserves_saved_gu():
    marker = "otis_v7_default_automatic_v1"
    with sqlite3.connect(":memory:") as db:
        store = ProfileStore(db, CullingSettings())
        assert store.default() == (FACTORY, "automatic")
        assert db.execute("SELECT name FROM ui_migrations").fetchone() == (marker,)

        old_payload = json.dumps({"policy_version": 1, "params": {}, "rules": {}})
        with db:
            db.execute("INSERT INTO decision_profiles VALUES('old','Gu cũ',1,?)", (old_payload,))
        for previous, expected in (
            ((FACTORY, "less_review"), (FACTORY, "automatic")),
            (("old", "less_review"), ("old", "less_review")),
            ((FACTORY, "cautious"), (FACTORY, "cautious")),
        ):
            store.set_default(*previous)
            with db:
                db.execute("DELETE FROM ui_migrations WHERE name=?", (marker,))
            assert ProfileStore(db, CullingSettings()).default() == expected
            store.set_default(FACTORY, "less_review")
            assert ProfileStore(db, CullingSettings()).default() == (FACTORY, "less_review")

        assert db.execute("SELECT payload FROM decision_profiles WHERE id='old'").fetchone() == (old_payload,)
        old = store.snapshot("old", "less_review")
        assert old.get("less_review_policy_version", 0) == 0
        assert old["rules"]["EYES_CLOSED"]["action"] == "review"
        store.save(old, "Gu cũ đổi tên")
        copied = store.save(store.snapshot("old", "automatic"), "Bản sao cũ", copy=True)
        fresh = store.save(factory_snapshot("cautious"), "Gu mới", copy=True)
        for identifier, version, action in ((copied, 0, "review"), (fresh, 1, "reject")):
            for mode in ("automatic", "cautious", "less_review"):
                snapshot = store.snapshot(identifier, mode)
                assert snapshot.get("less_review_policy_version", 0) == version
            assert snapshot["rules"]["EYES_CLOSED"]["action"] == action
        for schema, recipe in ((1, True), (1, 2), (0, 1)):
            bad = factory_snapshot("less_review", policy_version=schema)
            bad["less_review_policy_version"] = recipe
            with pytest.raises(ValueError, match="less_review_policy_version"):
                snapshot_settings(CullingSettings(), bad)

        with db:
            db.execute("DELETE FROM ui_migrations WHERE name=?", (marker,))
            db.execute("""CREATE TRIGGER fail_marker BEFORE INSERT ON ui_migrations
                          BEGIN SELECT RAISE(ABORT, 'marker failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="marker failure"):
            ProfileStore(db, CullingSettings())
        assert store.default() == (FACTORY, "less_review")
        assert db.execute("SELECT name FROM ui_migrations").fetchone() is None
