from contextlib import closing
import sqlite3

from otis_culling.storage.workflow_catalog import catalog_for_workflow
from otis_culling.domain.settings import validate_settings


def test_first_launch_includes_wal_and_isolates_prior_decisions(tmp_path):
    old = catalog_for_workflow(tmp_path, 2)
    with closing(sqlite3.connect(old)) as v2:
        v2.execute("pragma journal_mode=WAL")
        v2.execute("create table decisions(id primary key, keep integer)")
        v2.execute("insert into decisions values ('DSC_12',1)")
        v2.commit()
        with closing(sqlite3.connect(catalog_for_workflow(tmp_path, 3))) as v3:
            assert v3.execute("select * from decisions").fetchall() == [('DSC_12',1)]
            v3.execute("update decisions set keep=0")
            v3.commit()
        assert v2.execute("select keep from decisions").fetchone() == (1,)
    with closing(sqlite3.connect(catalog_for_workflow(tmp_path, 3))) as reopened:
        assert reopened.execute("select keep from decisions").fetchone() == (0,)


def test_older_settings_keep_their_original_workflow():
    assert validate_settings({}).workflow_version == 2
    assert validate_settings({"workflow_version":3}).workflow_version == 3


def test_v3_manual_review_and_undo_cannot_change_the_legacy_json_mirror(tmp_path):
    from otis_culling.app import SessionStore

    old = SessionStore(tmp_path)
    old.save_override("same-id", True)
    legacy_bytes = old.path.read_bytes()
    new = SessionStore(tmp_path, workflow_version=3)
    assert new.load_override("same-id") is True and new.path != old.path
    new.save_override("same-id", False)
    assert old.path.read_bytes() == legacy_bytes
    assert SessionStore(tmp_path).load_override("same-id") is True
    new.save_override("same-id", None)
    old.save_override("later-v2", True)
    reopened = SessionStore(tmp_path, workflow_version=3)
    assert reopened.load_override("same-id") is None and reopened.load_override("later-v2") is None
