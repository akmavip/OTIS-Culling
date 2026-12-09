from copy import deepcopy
from dataclasses import replace

from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.culling.review_quota import apply_review_quota, quota_strategy
from otis_culling.culling.scenes import KEY, resolve_set
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.storage.session_catalog import SessionCatalog
from v3_records import face, photo, settings


def _measured(tmp_path, name, *, detail=.52, closed=True, **values):
    row = photo(tmp_path, name, issues={"EYES_CLOSED"} if closed else ())
    row.face_evidence["face_observations"] = [face(
        normalized_face_blur=detail, scene_person_id="person", match_confidence="HIGH",
        luma=.50, eye_status="CLOSED" if closed else "OPEN",
        **({"left_ear": .06, "right_ear": .06, "left_blink_score": .9,
            "right_blink_score": .9, "eye_blink_left": .9, "eye_blink_right": .9}
           if closed else {}))]
    row.face_evidence["face_observations"][0].update(values)
    row.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
    return row


def test_v7_policy_is_scoped_and_does_not_sample_reviews(tmp_path):
    opts = settings("less_review")
    weak = _measured(tmp_path, "weak.jpg", detail=.045, closed=False)
    weak.decision.issues.add("BLUR")
    weak.face_evidence["review_only"] = True
    weak.quality_evidence["review_quota"] = {"band": "REVIEW"}
    evaluate(weak, opts)
    assert disposition(weak) == "keep"
    assert "BLUR" in weak.decision.issues
    assert quota_strategy(opts) == "none" and opts.decision_policy["params"]["review_quota_percent"] == 10

    strong = _measured(tmp_path, "strong.jpg")
    evaluate(strong, opts)
    assert disposition(strong) == "reject"
    custom = deepcopy(opts.decision_policy)
    custom["rules"]["EYES_CLOSED"]["action"] = "review"
    evaluate(strong, snapshot_settings(opts, custom))
    assert disposition(strong) == "review"
    risky = _measured(tmp_path, "risky.jpg", closed=False, head_direction="SIDE")
    cohort = [weak, strong, risky, *[photo(tmp_path, f"clean-{i}.jpg") for i in range(10)]]
    for row in cohort:
        evaluate(row, opts)
    apply_review_quota(cohort, opts)
    assert disposition(risky) == "keep"
    assert all("review_quota" not in row.quality_evidence for row in cohort)
    for mode, recipe, expected, quota in (
        ("automatic", None, "reject", "soft"), ("standard", None, "reject", "hard"),
        ("cautious", None, "review", "none"), ("less_review", 0, "review", "soft"),
    ):
        previous = snapshot_settings(opts, factory_snapshot(mode, **(
            {} if recipe is None else {"less_review_policy_version": recipe})))
        evaluate(strong, previous)
        assert disposition(strong) == expected and quota_strategy(previous) == quota


def test_best_available_selection_preserves_guards_and_lifecycle(tmp_path):
    opts = settings("less_review")
    first = _measured(tmp_path, "first.jpg")
    better = _measured(tmp_path, "better.jpg", detail=.62)
    for rank, row in enumerate((first, better), 1):
        row.decision.machine_rank = rank
        row.quality_evidence[KEY] = dict(state="MOMENT", set_id="M-unit",
            display_name=row.asset.path.name, original_auto_keep=True, representative_eligible=False)
    initial = (first, better)

    def resolve(rows, config=opts):
        for row in rows:
            evaluate(row, config)
            row.quality_evidence[KEY]["representative_eligible"] = (
                row.quality_evidence["policy_result"]["action"] == "keep")
        resolve_set(rows)

    def outcomes(rows):
        return [disposition(row) for row in rows]

    rows = deepcopy(initial)
    resolve(rows)
    assert outcomes(rows) == ["reject", "keep"]
    for row in rows:
        evaluate(row, opts)
    apply_review_quota(rows, opts)
    assert outcomes(rows) == ["reject", "keep"]
    assert rows[1].quality_evidence["policy_result"]["final_reason"] == "LESS_REVIEW_BEST_AVAILABLE"
    assert rows[1].quality_evidence["policy_result"]["raw_action"] == "reject"
    assert all(row.decision.override is None and "EYES_CLOSED" in row.decision.issues for row in rows)
    for field in ("set_id", "representative_id"):
        changed = deepcopy(rows[1])
        changed.quality_evidence[KEY]["representative_fallback"][field] = "other"
        assert disposition(changed) == "reject"
    catalog = SessionCatalog(tmp_path / "policy.sqlite")
    run = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=rows, settings=opts)
    catalog.close()
    _, reopened, archived = SessionCatalog.load_run_snapshot_readonly(catalog.db_path, run.run_id)
    assert {row.asset.asset_id: disposition(row) for row in reopened} == {"first.jpg": "reject", "better.jpg": "keep"}
    assert archived.decision_policy == opts.decision_policy

    stale = deepcopy(rows[1])
    stale.quality_evidence["source_requires_reanalysis"] = True
    assert disposition(stale) == "technical"
    for mode, outcome in (("automatic", "reject"), ("cautious", "review"), ("standard", "reject")):
        changed = deepcopy(rows[1])
        evaluate(changed, settings(mode))
        assert disposition(changed) == outcome
        assert changed.quality_evidence["policy_result"]["final_reason"] != "LESS_REVIEW_BEST_AVAILABLE"

    tied = deepcopy(initial)
    tied[0].face_evidence["face_observations"][0].update(normalized_face_blur=.61, luma=.97)
    resolve(tied)
    assert outcomes(tied) == ["reject", "keep"]

    rows = deepcopy(initial)
    resolve(rows, settings("less_review", representative="first"))
    assert outcomes(rows) == ["keep", "reject"]
    rows[1].decision.set_manual(True)
    resolve(rows)
    assert outcomes(rows) == ["reject", "keep"]
    assert not any("representative_fallback" in row.quality_evidence[KEY] for row in rows)

    rows = deepcopy(initial)
    rows[1].decision.issues.remove("EYES_CLOSED")
    resolve(rows)
    assert outcomes(rows) == ["reject", "keep"]
    assert "representative_fallback" not in rows[1].quality_evidence[KEY]

    for guard in ("source", "pair", "technical", "merge", "stale", "BLUR", "MOTION_BLUR",
                  "DARK_IMAGE", "EDGE_INTRUDER", "manual", "missing", "identity", "review", "disabled_hard"):
        rows = deepcopy(initial)
        config = opts
        for row in rows:
            measured = row.face_evidence["face_observations"][0]
            if guard == "source":
                row.quality_evidence["source_requires_reanalysis"] = True
            elif guard == "pair":
                row.asset = replace(row.asset, pair_conflict=True)
            elif guard == "technical":
                row.quality_evidence["raw_evidence_v5"] = {"state": "FAILED"}
            elif guard == "merge":
                row.quality_evidence["merge_protected"] = True
            elif guard == "stale":
                row.diagnostics.append("METRICS_CACHE_STALE_REANALYZE")
            elif guard == "manual":
                row.decision.set_manual(False)
            elif guard == "missing":
                measured["normalized_face_blur"] = float("nan")
            elif guard == "identity":
                measured["scene_person_id"] = row.asset.asset_id
            elif guard in {"review", "disabled_hard"}:
                custom = deepcopy(opts.decision_policy)
                if guard == "review":
                    custom["rules"]["DARK_IMAGE"]["action"] = "review"
                else:
                    custom["rules"]["DARK_IMAGE"]["enabled"] = False
                config = snapshot_settings(opts, custom)
                row.quality_evidence["exposure"] = {"low_luma_fraction": 1.0}
                measured["luma"] = .10
            else:
                row.decision.issues.add(guard)
                if guard in {"BLUR", "MOTION_BLUR"}:
                    measured["normalized_face_blur"] = .04
                if guard == "DARK_IMAGE":
                    row.quality_evidence["exposure"] = {"low_luma_fraction": 1.0}
                    measured["luma"] = .10
                if guard == "EDGE_INTRUDER":
                    from otis_culling.models.edge_evidence import collect_edge_evidence, confirmed_intruder
                    outsider = face(face_id="edge", significance="BACKGROUND",
                                    face_region=[.93, .30, .07, .10], face_width_px=90,
                                    measurement="DETECTION_ONLY")
                    row.face_evidence["face_observations"].append(outsider)
                    row.quality_evidence["edge_regions"] = collect_edge_evidence(row, settings=config)
                    assert confirmed_intruder(row, config)
        resolve(rows, config)
        assert not any("representative_fallback" in row.quality_evidence[KEY] for row in rows), guard
