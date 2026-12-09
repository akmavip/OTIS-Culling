"""Approved isolated non-Qt contracts for V9 UI/export hotfix."""
import json
import sqlite3
from copy import deepcopy
from dataclasses import replace

import pytest

from otis_culling.core import CullingSettings
from otis_culling.otis_profiles import FACTORY, ProfileStore, factory_snapshot


def test_default_ui_profile_migration_once_and_preserves_snapshots():
    marker = "otis_v9_ui_default_less_review_v1"
    settings = CullingSettings()
    modes = ("automatic", "less_review", "cautious", "standard")
    before = {mode: factory_snapshot(mode) for mode in modes}
    with sqlite3.connect(":memory:") as db:
        assert ProfileStore(db, settings, migrate_v7_default=False,
                            ui_less_review_default=True).default() == (FACTORY, "less_review")
    with sqlite3.connect(":memory:") as db:
        assert ProfileStore(db, settings).default() == (FACTORY, "automatic")
    for mode in modes:
        with sqlite3.connect(":memory:") as db:
            old = ProfileStore(db, settings, migrate_v7_default=False)
            old.set_default(FACTORY, mode)
            custom = old.save(factory_snapshot("cautious", policy_version=0),
                              "Legacy", copy=True)
            old.save_factory_delivery(old.snapshot(FACTORY, "less_review"))
            db.execute("CREATE TABLE saved_fixture(payload TEXT)")
            db.execute("INSERT INTO saved_fixture VALUES(?)", (json.dumps(before[mode]),))
            db.commit()
            payload = db.execute("SELECT * FROM decision_profiles").fetchall()
            delivery = db.execute("SELECT * FROM factory_delivery_options").fetchall()
            saved = db.execute("SELECT * FROM saved_fixture").fetchall()
            snapshots = [old.snapshot(FACTORY, m) for m in modes]
            new = ProfileStore(db, settings, migrate_v7_default=False, ui_less_review_default=True)
            assert new.default() == (FACTORY, "less_review" if mode == "automatic" else mode)
            assert db.execute("SELECT * FROM decision_profiles").fetchall() == payload
            assert db.execute("SELECT * FROM factory_delivery_options").fetchall() == delivery
            assert db.execute("SELECT * FROM saved_fixture").fetchall() == saved
            assert [new.snapshot(FACTORY, m) for m in modes] == snapshots
            assert new.snapshot(custom, "cautious")["policy_version"] == 0
            new.set_default(FACTORY, "automatic")
            assert ProfileStore(db, settings, migrate_v7_default=False,
                                ui_less_review_default=True).default() == (FACTORY, "automatic")
            assert db.execute("SELECT COUNT(*) FROM ui_migrations WHERE name=?", (marker,)).fetchone() == (1,)
    with sqlite3.connect(":memory:") as db:
        old = ProfileStore(db, replace(settings, blur_sensitivity=50), migrate_v7_default=False)
        chosen = old.default()
        assert chosen[0] != FACTORY and chosen[1] == "automatic"
        assert ProfileStore(db, settings, migrate_v7_default=False,
                            ui_less_review_default=True).default() == chosen
    with sqlite3.connect(":memory:") as db:
        fresh_custom = ProfileStore(db, replace(settings, blur_sensitivity=50),
                                    migrate_v7_default=False, ui_less_review_default=True)
        assert fresh_custom.default()[0] != FACTORY and fresh_custom.default()[1] == "automatic"
    with sqlite3.connect(":memory:") as db:
        old = ProfileStore(db, settings, migrate_v7_default=False)
        db.execute("CREATE TRIGGER fail_marker BEFORE INSERT ON ui_migrations "
                   "WHEN NEW.name='otis_v9_ui_default_less_review_v1' "
                   "BEGIN SELECT RAISE(ABORT, 'marker failure'); END")
        with pytest.raises(sqlite3.IntegrityError, match="marker failure"):
            ProfileStore(db, settings, migrate_v7_default=False, ui_less_review_default=True)
        assert old.default() == (FACTORY, "automatic")
        assert db.execute("SELECT COUNT(*) FROM ui_migrations WHERE name=?", (marker,)).fetchone() == (0,)
    assert factory_snapshot() == before["automatic"]
    assert {m: factory_snapshot(m) for m in modes} == before


def test_notification_snapshot_migration_and_same_run_history(tmp_path):
    from types import SimpleNamespace
    from otis_culling.storage.notification_snapshot import (
        ensure_schema, insert_notification, read_notifications, result_snapshot, snapshot_lines,
    )

    db = sqlite3.connect(tmp_path / "notifications.db")
    db.execute("""CREATE TABLE otis_notifications(
        id INTEGER PRIMARY KEY, job_id TEXT, kind TEXT NOT NULL,
        status TEXT NOT NULL, dest TEXT, run_id TEXT, diagnostic TEXT,
        copied INTEGER, created_utc TEXT NOT NULL, read INTEGER NOT NULL DEFAULT 0)""")
    fields = ("id", "job_id", "kind", "status", "dest", "run_id", "diagnostic",
              "copied", "created_utc", "read")
    old = [(8, None, "analysis", "COMMITTED", None, "run", "", 0, "old-time", 0),
           (9, "copy-job", "copy", "COMMITTED", "out", "run", "", 12, "copy-time", 1)]
    db.executemany("INSERT INTO otis_notifications VALUES (?,?,?,?,?,?,?,?,?,?)", old)
    db.execute("CREATE TABLE saved_runs (id TEXT, payload TEXT)")
    db.execute("INSERT INTO saved_runs VALUES ('run', 'unchanged')")
    db.commit()
    ensure_schema(db)
    ensure_schema(db)
    columns = db.execute("PRAGMA table_info(otis_notifications)").fetchall()
    assert [c[1] for c in columns].count("result_json") == 1
    assert next(c for c in columns if c[1] == "result_json")[3] == 0
    assert db.execute("SELECT " + ",".join(fields) + " FROM otis_notifications ORDER BY id").fetchall() == old

    def event(kind, status="COMMITTED", **kwargs):
        return dict(job_id=None, kind=kind, status=status, dest=None, run_id="run",
                    diagnostic="", copied=0, created_utc="new-time", read=False, **kwargs)

    policy = factory_snapshot("automatic")
    entry = SimpleNamespace(total=844, kept=451, review_count=0, rejected=393)
    first = result_snapshot(entry, SimpleNamespace(decision_policy=policy))
    first_id = insert_notification(db, event("analysis", result=first))
    first["kept"] = 1
    policy["mode"] = "cautious"
    entry.kept, entry.rejected = 446, 398
    second = result_snapshot(entry, SimpleNamespace(decision_policy=factory_snapshot("less_review")))
    second_id = insert_notification(db, event("refilter", result=second))
    unknown = insert_notification(db, event("analysis", result=result_snapshot(entry, None)))
    copy_id = insert_notification(db, event("copy", result=second))
    failed_id = insert_notification(db, event("analysis", "FAILED", result=second))
    malformed_id = insert_notification(db, event("analysis"))
    db.execute("UPDATE otis_notifications SET result_json='[broken' WHERE id=?", (malformed_id,))
    db.commit()
    got = {item["id"]: item for item in read_notifications(db, 20)}
    assert got[first_id]["result"]["mode"] == "automatic"
    assert got[first_id]["result"]["kept"] == 451
    assert got[first_id]["result"]["total"] == 844
    assert got[first_id]["result"]["rejected"] == 393
    assert got[second_id]["result"] == second
    assert got[second_id]["result"]["mode"] == "less_review"
    assert got[second_id]["result"]["kept"] == 446
    assert "451" in " ".join(snapshot_lines(got[first_id]))
    assert "446" in " ".join(snapshot_lines(got[second_id]))
    assert got[unknown]["result"]["mode"] is None
    assert "không xác định" in " ".join(snapshot_lines(got[unknown])).casefold()
    for i in (8, 9, copy_id, failed_id, malformed_id):
        assert got[i].get("result") is None
        assert not snapshot_lines(got[i])
    for original in old:
        assert tuple(got[original[0]][k] for k in fields) == original
    assert db.execute("SELECT * FROM saved_runs").fetchall() == [("run", "unchanged")]
    db.close()


def test_tag_exclusion_export_exact_ids_and_revalidation():
    from pathlib import Path
    from copy import deepcopy
    from otis_culling.core import PhotoAsset, PhotoDecision, record_outcome
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.desktop.review_filters import ReviewFilterIndex, eligible_keep_ids, select_export_records

    root = Path("synthetic")
    policy = factory_snapshot("automatic", policy_version=1)

    def record(i, issues=(), *, action="keep", winning="NO_ISSUE", manual=None, status="OK", duplicate=False, family=False):
        key = str(i)
        asset = PhotoAsset(key, root / (key + ".jpg"), root, key + ".jpg",
                           companions=(root / (key + ".raw"),) if family else ())
        decision = PhotoDecision(key, set(issues), action == "keep", override=manual, revision=7)
        evidence = {"policy_result": {"action": action, "winning": winning, "profile": policy}}
        if duplicate:
            evidence["burst_v3"] = {"set_id": "fixture"}
        return PhotoAnalysis(asset, decision, status=status, quality_evidence=evidence, workflow_version=3)

    rows = [record(0, ("BLUR",), manual=True, duplicate=True),
            record(1, ("MOTION_BLUR",), winning="BLUR", duplicate=True),
            record(2, ("BLUR_SUSPECTED_GLOBAL",)),
            record(3, manual=True, family=True),
            record(4, duplicate=True)]
    rows += [record(i) for i in range(5, 466)]
    rows += [record("reject", ("BLUR",), action="reject", winning="BLUR"),
             record("review", action="review", winning="SIMILAR_REVIEW"),
             record("technical", status="UNREADABLE")]
    before = deepcopy(rows)
    index = ReviewFilterIndex()
    for row in rows:
        index.update(row)
    original = frozenset(str(i) for i in range(466))
    assert index.counts["KEEP"]["ANY"] == 466
    assert index.counts["KEEP"]["BLUR"] == 3
    assert index.counts["KEEP"]["DUPLICATE"] == 3
    assert index.counts["KEEP"]["why/BLUR"] == 1
    assert index.counts["KEEP"]["tag/BLUR"] == 3
    keys = frozenset({"BLUR"})
    ids = eligible_keep_ids(index, keys)
    assert ids == original - {"0", "1", "2"}
    assert len(ids) == 463
    selected = select_export_records(rows, keep=True, excluded_keys=keys, expected_keep_ids=ids)
    assert [r.asset.asset_id for r in selected] == [str(i) for i in range(3, 466)]
    assert selected[0] is rows[3] and selected[0].asset.companions == (root / "3.raw",)
    assert index.counts["KEEP"]["ANY"] == 466
    assert eligible_keep_ids(index, {"BLUR", "DUPLICATE"}) == original - {"0", "1", "2", "4"}
    assert eligible_keep_ids(index, {"why/BLUR"}) == original - {"1"}
    assert eligible_keep_ids(index, {"tag/BLUR"}) == ids
    assert eligible_keep_ids(index, {"unknown"}) == original
    assert eligible_keep_ids(index, set()) == original
    assert not eligible_keep_ids(index, {"why/NO_ISSUE", "tag/MANUAL_KEEP", "BLUR"})
    assert select_export_records(rows, keep=True) == [r for r in rows if record_outcome(r) is True]
    assert select_export_records(rows, keep=False, excluded_keys=keys, expected_keep_ids=ids) == [rows[466]]
    assert rows == before
    changed = deepcopy(rows)
    changed[5].decision.issues.add("BLUR")
    with pytest.raises(ValueError):
        select_export_records(changed, keep=True, excluded_keys=keys, expected_keep_ids=ids)
    changed = deepcopy(rows)
    changed[5].decision.override = False
    with pytest.raises(ValueError):
        select_export_records(changed, keep=True, excluded_keys=keys, expected_keep_ids=ids)
    assert rows == before


def test_aggregate_variant_filter_only():
    """Aggregate gallery/KEEP-export membership without changing displayed signs."""
    from pathlib import Path
    from otis_culling.core import PhotoAsset, PhotoDecision, record_outcome
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.culling.scenes import relation_label
    from otis_culling.desktop.review_filters import (
        HIDDEN_GALLERY_SIGNS, ReviewFilterIndex, eligible_keep_ids, indexed_photo,
        select_export_records, tags, primary_reason,
    )

    root = Path("synthetic")
    policy = factory_snapshot("less_review", policy_version=1)

    def row(key, *, state=None, region=None, action="keep", issues=(), winning="NO_ISSUE"):
        asset = PhotoAsset(key, root / (key + ".jpg"), root, key + ".jpg")
        decision = PhotoDecision(key, set(issues), action == "keep", revision=7)
        evidence = {"policy_result": {"action": action, "winning": winning, "profile": policy}}
        if state is not None:
            evidence["burst_v3"] = {"state": state, "region": region}
        return PhotoAnalysis(asset, decision, quality_evidence=evidence, workflow_version=3)

    variant_regions = ("body", "left_hand", "right_hand", "face", "frame", "other")
    variants = [row(region, state="VARIANT", region=region) for region in variant_regions]
    scene_review = row("scene_review", state="REVIEW", region="body", issues=("BLUR",))
    existing_sign = row("existing_sign", issues=("VARIANT",))
    plain = row("plain")
    unrelated = row("unrelated_review", winning="SIMILAR_REVIEW")
    scene = row("scene", state="SCENE")
    confirmed = row("confirmed", state="CONFIRMED")
    rejected = row("rejected", state="REVIEW", action="reject", winning="BLUR")
    reviewing = row("reviewing", state="REVIEW", action="review", winning="SIMILAR_REVIEW")
    rows = [*variants, scene_review, existing_sign, plain, unrelated, scene, confirmed, rejected, reviewing]
    # Relation labels only rely on real display metadata; CONFIRMED without a
    # representative is an intentionally incomplete negative for membership.
    before = deepcopy(rows)
    labels = [relation_label(r) for r in [*variants, scene_review]]
    assert labels == ["Khác dáng thân", "Khác tay trái", "Khác tay phải",
                      "Khác nét mặt", "Khác bố cục", "Cùng cảnh · cách chụp khác",
                      "Cùng cảnh · cần so"]
    index = ReviewFilterIndex()
    for r in rows:
        index.update(r)
    key = "tag/VARIANT"
    included = frozenset([*variant_regions, "scene_review", "existing_sign"])
    expected = frozenset({"plain", "unrelated_review", "scene", "confirmed"})
    assert index.counts["KEEP"][key] == len(included)
    assert index.counts["KEEP"]["ANY"] == len(included | expected)
    assert index.counts["REVIEW"][key] == index.counts["REJECT"][key] == 1
    assert {a for a, entry in index.photos.items() if entry.category == "KEEP" and key in entry.keys} == included
    for r in rows:
        entry = indexed_photo(r)
        assert entry.signs == tags(r, reason=primary_reason(r)) - HIDDEN_GALLERY_SIGNS
    assert "VARIANT" not in index.photos["scene_review"].signs
    assert "SIMILAR_REVIEW" in index.photos["scene_review"].signs
    assert [relation_label(r) for r in [*variants, scene_review]] == labels
    assert eligible_keep_ids(index, {key}) == expected
    assert eligible_keep_ids(index, {key, "BLUR"}) == expected
    assert eligible_keep_ids(index, set()) == included | expected
    assert {r.asset.asset_id for r in select_export_records(rows, keep=True, excluded_keys={key},
                                                            expected_keep_ids=expected)} == expected
    assert select_export_records(rows, keep=False, excluded_keys={key}) == [rejected]
    assert rows == before
    # A changed saved relation must invalidate the frozen COPY scope.
    changed = deepcopy(rows)
    changed[0].quality_evidence["burst_v3"]["state"] = "SCENE"
    with pytest.raises(ValueError):
        select_export_records(changed, keep=True, excluded_keys={key}, expected_keep_ids=expected)
    index.update(changed[0])
    assert index.counts["KEEP"][key] == len(included) - 1
    assert eligible_keep_ids(index, {key}) == expected | {variant_regions[0]}


def test_unified_filter_choices_and_mask():
    """One exact row/key and explicit checkbox assignment; search is presentation-only."""
    from pathlib import Path
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.desktop.review_filters import (
        ReviewFilterIndex, eligible_keep_ids, filter_search_text, indexed_photo,
        reset_keep_exclusions, select_export_records, unified_filter_choices, updated_filter_exclusions,
    )
    root = Path("synthetic")
    policy = factory_snapshot("less_review", policy_version=1)

    def make(key, state=None, issues=(), action="keep", winning="NO_ISSUE"):
        asset = PhotoAsset(key, root / (key + ".jpg"), root, key + ".jpg")
        decision = PhotoDecision(key, set(issues), action == "keep")
        evidence = {"policy_result": {"action": action, "winning": winning, "profile": policy}}
        if state:
            evidence["burst_v3"] = {"state": state, "region": "body"}
        return PhotoAnalysis(asset, decision, quality_evidence=evidence, workflow_version=3)

    rows = [make("variant", "VARIANT"), make("overlap", "REVIEW"),
            make("blur", issues=("BLUR",), winning="BLUR"), make("plain"),
            make("rejected", "VARIANT", action="reject", winning="BLUR")]
    before = deepcopy(rows)
    index = ReviewFilterIndex()
    for item in rows:
        index.update(item)
    variant = "tag/VARIANT"
    review = "tag/SIMILAR_REVIEW"
    options = unified_filter_choices(index, "KEEP")
    keys = [c.key for c in options]
    assert len(keys) == len(set(keys))
    assert "ANY" not in keys and keys.count(variant) == 1
    by_key = {c.key: c for c in options}
    assert by_key[variant].count == 2 and by_key[variant].included
    assert by_key[review].count == 1
    assert by_key["BLUR"].section == 0
    assert by_key["why/BLUR"].section == 1
    assert by_key["tag/BLUR"].section == 2
    assert by_key["BLUR"].label != by_key["why/BLUR"].label
    assert [c.key for c in unified_filter_choices(index, "KEEP", query="bien the khac")] == [variant]
    assert [c.key for c in unified_filter_choices(index, "KEEP", query="BIẾN THỂ KHÁC")] == [variant]
    assert [c.key for c in unified_filter_choices(index, "KEEP", query="VARIANT")] == [variant]
    assert filter_search_text("ĐẠT") == "dat"
    assert not unified_filter_choices(index, "KEEP", query="not a filter")
    mask = updated_filter_exclusions((), variant, False)
    # v11.18 PD-02: variants are shown by default (empty default mask).
    assert reset_keep_exclusions(()) == frozenset()
    assert reset_keep_exclusions(mask, preserve_variant=True) == mask
    assert updated_filter_exclusions(mask, variant, False) == mask
    assert updated_filter_exclusions(mask, "ANY", False) == mask
    assert eligible_keep_ids(index, mask) == {"blur", "plain"}
    assert not next(c for c in unified_filter_choices(index, "KEEP", mask, query="bien the") if c.key == variant).included
    assert next(c for c in unified_filter_choices(index, "REJECT", mask) if c.key == variant).included
    assert next(c for c in unified_filter_choices(index, "REJECT", mask) if c.key == variant).count == 1
    both = updated_filter_exclusions(mask, review, False)
    assert eligible_keep_ids(index, both) == eligible_keep_ids(index, mask)
    assert {r.asset.asset_id for r in select_export_records(
        rows, keep=True, excluded_keys=both, expected_keep_ids={"blur", "plain"})} == {"blur", "plain"}
    restored = updated_filter_exclusions(both, variant, True)
    assert reset_keep_exclusions(restored, preserve_variant=True) == frozenset()
    assert reset_keep_exclusions(restored) == frozenset()
    assert eligible_keep_ids(index, restored) == {"variant", "blur", "plain"}
    assert updated_filter_exclusions(restored, variant, True) == restored
    assert eligible_keep_ids(index, updated_filter_exclusions(restored, review, True)) == {
        "variant", "overlap", "blur", "plain"}
    zero = "tag/MANUAL_KEEP"
    assert zero not in keys
    assert next(c for c in unified_filter_choices(index, "KEEP", (zero,)) if c.key == zero).included is False
    assert next(c for c in unified_filter_choices(index, "KEEP", selected_key=zero) if c.key == zero).count == 0
    assert "VARIANT" not in indexed_photo(rows[1]).signs
    assert rows == before
