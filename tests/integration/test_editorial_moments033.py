from copy import deepcopy
from hashlib import sha256

import numpy as np
from PIL import Image

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.culling.groups import DuplicateService
from otis_culling.culling.scenes import KEY, relation_label, resolve_manual_choices
from otis_culling.engine import PhotoAnalysis
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.workflows.reclassify import CachedReclassifier


def settings(style="balanced"):
    policy = factory_snapshot("automatic")
    policy["params"]["moment_style"] = style
    policy["params"]["burst_gap_s"] = 0.0
    return snapshot_settings(CullingSettings(workflow_version=3), policy)


def burst(tmp_path, times=(100, 101, 102)):
    # Slight exposure differences, same textured subject, camera clock and framing.
    rng = np.random.default_rng(408)
    texture = np.asarray(Image.fromarray(rng.integers(30, 175, (64, 80, 3), dtype=np.uint8))
                         .resize((400, 320), Image.Resampling.BILINEAR))
    records = []
    for index, stamp in enumerate(times):
        key = str(index)
        path = tmp_path / f"frame-{index}.jpg"
        Image.fromarray(texture + index * 2).save(path, quality=94)
        rec = PhotoAnalysis(PhotoAsset(key, path, tmp_path, path.name, captured_at=stamp),
                            PhotoDecision(key), sharpness=80 - index, face_count=1, eye_status="UNKNOWN",
                            phash=bytes(32), color_signature=(60., 90., 30.))
        rec.source_fingerprints[str(path)] = {"sha256": sha256(path.read_bytes()).hexdigest()}
        # The subject is seen from behind. A tiny guest face has no matched body.
        rec.quality_evidence["variant_observation"] = {"version":1, "status":"MEASURED", "people":[
            {"region":[.3,.15,.4,.8], "center":[.49,.45], "pose":{"11":[-.5,0], "12":[.5,0]}}]}
        rec.face_evidence["face_observations"] = [
            {"face_region":[.02,.34,.028,.04], "validity":"VALID", "face_width_px":25}]
        records.append(rec)
    return records


def test_direct_source_comparison_selects_and_retargets_named_representative(tmp_path):
    rows = burst(tmp_path)
    groups = DuplicateService().apply_groups(rows, settings())
    assert len(groups) == 1
    assert [r.decision.auto_keep for r in rows] == [True, False, False]
    for row in rows[1:]:
        rel = row.quality_evidence[KEY]
        assert rel["state"] == "MOMENT" and rel["kind"] == "editorial" and rel["basis"]
        assert rel["representative_name"] == rows[0].asset.path.name
        assert "DUPLICATE" not in row.decision.issues
        assert rel["representative_name"] in relation_label(row)
    rows[0].decision.set_manual(False)
    resolve_manual_choices(rows)
    assert {r.quality_evidence[KEY]["representative_name"] for r in rows} == {rows[1].asset.path.name}
    # Old results can be reopened and re-filtered with a different studio preference.
    rerun = CachedReclassifier().reclassify(rows, settings("off"))
    assert [r.decision.is_kept for r in rerun] == [False, True, True]
    assert all("SAME_MOMENT" not in r.decision.issues for r in rerun)


def test_no_transitive_collapse_across_capture_interval(tmp_path):
    rows = burst(tmp_path, (100, 104, 108))
    groups = DuplicateService().apply_groups(rows, settings())
    assert len(groups) == 1 and len(groups[0].member_ids) == 2
    assert sum(r.decision.auto_keep for r in rows) == 2


def test_preserve_measured_hand_change_even_with_an_unmatched_guest(tmp_path):
    rows = burst(tmp_path)
    for i, row in enumerate(rows):
        body = row.quality_evidence["variant_observation"]["people"][0]
        body["hands"] = {"right":{"shape":[[0.,0.], [.6 if i == 2 else .05,.1]]}}
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False, True]
    assert rows[2].quality_evidence[KEY]["region"] == "right_hand"


def test_preserve_mouth_shape_change_with_similar_smile_scores(tmp_path):
    rows = burst(tmp_path)
    for i, row in enumerate(rows):
        face = {"face_region":[.4,.24,.16,.20], "validity":"VALID", "face_width_px":120,
                "smile":.6, "eye_gaze":"CAMERA", "head_direction":"FRONT", "pitch":1., "yaw":1.,
                "region_boxes":{"mouth":[.45,.38,.06,.024 if i==2 else .011]},
                "visibility_measured":{k:"CLEAR" for k in ("nose","mouth","left_eye","right_eye")}}
        row.face_evidence["face_observations"].append(face)
        row.face_count += 1
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False, True]
    assert rows[2].quality_evidence[KEY]["region"] == "face"


def test_reject_untrusted_or_unavailable_visual_evidence_and_old_policy(tmp_path):
    rows = burst(tmp_path)
    for case in ("modified", "missing", "filesystem_clock", "stale_model", "old_profile", "pair_conflict"):
        items = deepcopy(rows)
        options = settings()
        if case == "old_profile":
            del options.decision_policy["params"]["moment_style"]
        for item in items:
            if case == "modified": item.source_fingerprints[str(item.asset.path)]["sha256"] = "f" * 64
            if case == "missing": item.asset.path = tmp_path / "missing.img"
            if case == "filesystem_clock": item.asset.timestamp_confidence = "FALLBACK_MTIME"
            if case == "stale_model": item.diagnostics.append("METRICS_CACHE_STALE_REANALYZE")
            if case == "pair_conflict": item.decision.issues.add("PAIR_CONFLICT")
        assert not any(r.quality_evidence.get(KEY, {}).get("state") == "MOMENT"
                       for r in CachedReclassifier().reclassify(items, options)), case


def test_unmeasured_local_change_in_subject_survives_a_nearly_identical_background(tmp_path):
    rows = burst(tmp_path)
    row = rows[-1]
    with Image.open(row.asset.path) as source:
        changed = np.asarray(source.convert("RGB")).copy()
    # A local action has appeared below the subject's face. Other areas still match.
    changed[133:176, 194:241] = [232, 208, 173]
    changed[142:165, 202:226] = [55, 36, 45]
    Image.fromarray(changed).save(row.asset.path, quality=94)
    row.source_fingerprints[str(row.asset.path)]['sha256'] = sha256(row.asset.path.read_bytes()).hexdigest()
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False, True]
    assert row.quality_evidence[KEY].get("review_conflict")
    assert row.quality_evidence[KEY]["peer_id"] in {"0","1"}


def test_mixed_exact_copy_changes_relation_after_manual_rep_switch(tmp_path):
    rows = burst(tmp_path)
    original, copy, similar = rows
    copy.asset.path.write_bytes(original.asset.path.read_bytes())
    copy.source_fingerprints[str(copy.asset.path)] = dict(original.source_fingerprints[str(original.asset.path)])
    DuplicateService().apply_groups(rows, settings())
    assert copy.quality_evidence[KEY]["state"] == "CONFIRMED"
    assert copy.quality_evidence[KEY]["kind"] == "source"
    assert similar.quality_evidence[KEY]["state"] == "MOMENT"
    similar.decision.set_manual(True)
    resolve_manual_choices(rows)
    assert all(r.quality_evidence[KEY]["kind"] == "editorial" for r in rows)
    assert all(r.quality_evidence[KEY]["representative_name"] == similar.asset.path.name for r in rows)


def test_unavailable_representatives_cannot_acquire_rejected_secondaries(tmp_path):
    rows = burst(tmp_path)
    profile = settings()
    profile.decision_policy["rules"]["DARK_IMAGE"]["action"] = "review"
    profile.dark_warning_enabled = True
    for r in rows:
        r.quality_evidence["exposure"] = {"low_luma_fraction":.95}
    DuplicateService().apply_groups(rows, profile)
    assert all(r.quality_evidence[KEY]["representative_id"] is None for r in rows)
    assert all(r.quality_evidence[KEY]["exception"] == "NO_USABLE_REP" for r in rows)
    rows[1].decision.set_manual(True)
    resolve_manual_choices(rows)
    assert all(r.quality_evidence[KEY]["representative_name"] == rows[1].asset.path.name for r in rows)


def test_manual_keep_cannot_designate_a_source_conflict_as_deliverable(tmp_path):
    rows = burst(tmp_path)
    original, bad, other = rows
    bad.asset.path.write_bytes(original.asset.path.read_bytes())
    bad.source_fingerprints[str(bad.asset.path)] = dict(original.source_fingerprints[str(original.asset.path)])
    bad.decision.issues.add("PAIR_CONFLICT")
    bad.decision.set_manual(True)
    DuplicateService().apply_groups(rows, settings())
    assert original.quality_evidence[KEY]["representative_id"] == original.asset.asset_id
    assert bad.quality_evidence[KEY]["representative_id"] != bad.asset.asset_id


def test_camera_jpeg_with_embedded_mpf_thumbnail_and_upright_orientation(tmp_path):
    from io import BytesIO
    import struct
    from otis_culling.culling.moments import _preview
    rows = burst(tmp_path)
    for i, row in enumerate(rows):
        with Image.open(row.asset.path) as src:
            full = src.copy()
        tag = Image.Exif()
        tag[274] = 8
        primary, thumbnail = BytesIO(), BytesIO()
        full.save(primary, format="JPEG", exif=tag)
        full.resize((80, 64)).save(thumbnail, format="JPEG")
        # Construct a CIPA MP Index IFD. Only the last file declares a second viewpoint.
        mp_type = 0x020002 if i == 2 else 0x010002
        p, t = primary.getvalue(), thumbnail.getvalue()
        directory = (b"II*\0" + struct.pack("<IH", 8, 3) + struct.pack("<HHI4s", 0xB000, 7, 4, b"0100")
                     + struct.pack("<HHII", 0xB001, 4, 1, 2) + struct.pack("<HHII", 0xB002, 7, 32, 50)
                     + bytes(4))
        # TIFF offset is byte 10 of the file. APP2 has 90 bytes.
        primary_size = len(p) + 90
        entries = (struct.pack("<IIIHH", 0x20030000, primary_size, 0, 0, 0)
                   + struct.pack("<IIIHH", 0x40000000 | mp_type, len(t), primary_size - 10, 0, 0))
        marker = b"\xff\xe2" + struct.pack(">H", 88) + b"MPF\0" + directory + entries
        row.asset.path.write_bytes(p[:2] + marker + p[2:] + t)
        row.source_fingerprints[str(row.asset.path)]["sha256"] = sha256(row.asset.path.read_bytes()).hexdigest()
    with Image.open(rows[0].asset.path) as source:
        assert source.format == "MPO" and source.n_frames == 2
    image = _preview(rows[0])
    assert image is not None and image.shape[:2] == (400, 320)
    assert _preview(rows[2]) is None
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False, True]


def test_matching_source_hand_can_resolve_a_noisy_landmark_prediction(tmp_path):
    rows = burst(tmp_path)
    for i, row in enumerate(rows):
        p = row.quality_evidence["variant_observation"]["people"][0]
        p["hands"] = {"left":{"region":[.37,.64,.11,.15], "shape":[[0.,0.],[i*.4,.3]]}}
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False, False]
    # Same model output, but a distinct fingertip now occupies the source hand crop.
    row = rows[-1]
    with Image.open(row.asset.path) as image:
        changed = np.array(image.convert("RGB"))
    changed[218:240, 162:178] = [242, 225, 181]
    Image.fromarray(changed).save(row.asset.path, quality=94)
    row.source_fingerprints[str(row.asset.path)]["sha256"] = sha256(row.asset.path.read_bytes()).hexdigest()
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False, True]


def test_independent_source_evidence_resolves_noisy_legacy_body_prediction(tmp_path):
    from otis_culling.culling.moments import compare_moment
    from otis_culling.culling.variants import PairFinding
    left, right, _ = burst(tmp_path)
    legacy = PairFinding("VARIANT", "Đổi vị trí cổ tay", "body", 0)
    assert compare_moment(left, right, "balanced", legacy).state == "MOMENT"


def test_stable_visible_mouth_can_resolve_a_marginal_change_in_detected_lip_bounds(tmp_path):
    rows = burst(tmp_path, (100,101))
    for i, row in enumerate(rows):
        face = {"face_region":[.39,.24,.18,.23], "validity":"VALID","face_width_px":170,
                "smile":.80, "region_boxes":{"mouth":[.43,.37,.08,.038+i*.0065]}}
        row.face_evidence["face_observations"] = [face]
        with Image.open(row.asset.path) as image:
            rgb = np.array(image.convert("RGB"))
        # Grayscale vertical structure unchanged over the slight change in crop height.
        rgb[112:138, 168:208] = np.repeat(np.arange(40)[None,:,None], 3, axis=2) * 4 + 45
        Image.fromarray(rgb).save(row.asset.path, quality=95)
        row.source_fingerprints[str(row.asset.path)]["sha256"] = sha256(row.asset.path.read_bytes()).hexdigest()
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, False]


def test_subject_focus_ranks_the_representative_over_sharp_guests(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = burst(tmp_path, (100, 101))
    opts = settings()
    DuplicateService().apply_groups(rows, opts)
    for i, row in enumerate(rows):
        row.quality_evidence["subject_context"] = {"face_ids":["lead"], "body_ids":[]}
        row.face_evidence["face_observations"] = [
            {"face_id":who, "face_region":[x,.25,.10,.16], "validity":"VALID", "face_width_px":140,
             "significance":"SUBJECT", "normalized_face_blur": sharp}
            for who, x, sharp in (("lead",.44,(.23,.76)[i]),("guest1",.12,(.98,.24)[i]),("guest2",.72,(.97,.21)[i]))]
        row.face_count = 3
    refresh_scene_variants(rows, opts)
    assert [r.decision.auto_keep for r in rows] == [False, True]


def test_representative_prefers_readable_subject_features_for_a_posed_portrait(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = burst(tmp_path, (100, 101))
    opts = settings()
    DuplicateService().apply_groups(rows, opts)
    for i, row in enumerate(rows):
        row.quality_evidence.update(subject_context={"face_ids":["lead"]}, effective_scene_intent="PORTRAIT")
        face = {"face_id":"lead", "face_region":[.41,.25,.11,.18], "validity":"VALID",
                "face_width_px":160, "significance":"SUBJECT", "normalized_face_blur":.6,
                "visibility":{"mouth": "CLEAR", "left_eye":"CLEAR", "right_eye":"CLEAR" if i else "UNCERTAIN"}}
        row.face_evidence["face_observations"] = [face]
    refresh_scene_variants(rows, opts)
    assert rows[1].quality_evidence[KEY]["representative_id"] == rows[1].asset.asset_id


def test_clean_confirmed_set_reports_one_representative_with_keep_spares_profile(tmp_path):
    from otis_culling.core import record_outcome
    rows = burst(tmp_path, (100,101))
    rows[1].asset.path.write_bytes(rows[0].asset.path.read_bytes())
    rows[1].source_fingerprints[str(rows[1].asset.path)] = dict(rows[0].source_fingerprints[str(rows[0].asset.path)])
    opts = settings("off")
    opts.decision_policy["rules"]["CONFIRMED_DUPLICATE"]["action"] = "keep"
    group, = DuplicateService().apply_groups(rows, opts)
    kept = [r.asset.asset_id for r in rows if record_outcome(r) is True]
    assert len(kept) == 1 and list(group.machine_selected_ids) == kept
    assert all(r.quality_evidence[KEY]["representative_id"] == kept[0] for r in rows)


def test_new_pinned_or_group_member_at_frame_edge_cannot_be_replaced(tmp_path):
    from PIL import ImageDraw
    rows = burst(tmp_path, (100,101))
    newcomer = rows[1]
    with Image.open(newcomer.asset.path) as image:
        rgb = image.convert("RGB")
    draw = ImageDraw.Draw(rgb)
    draw.ellipse((10,62,45,100), fill="#cd9c76")
    draw.rectangle((4,99,56,249), fill="#ead144")
    draw.rectangle((11,250,26,290), fill="#403838")
    rgb.save(newcomer.asset.path, quality=94)
    newcomer.source_fingerprints[str(newcomer.asset.path)]["sha256"] = sha256(newcomer.asset.path.read_bytes()).hexdigest()
    newcomer.quality_evidence["variant_observation"]["people"].append(
        {"region":[.01,.19,.14,.72], "center":[.08,.55], "pose":{"11":[-.5,0.],"12":[.5,0.]}})
    for scenario in ("pinned", "group", "selected", "background"):
        copies = deepcopy(rows)
        opts = settings()
        if scenario == "group":
            opts.decision_policy["params"]["scene_intent"] = "group_camera"
        elif scenario != "selected":
            role = "PINNED" if scenario == "pinned" else "BACKGROUND"
            copies[1].quality_evidence["subject_policy"] = {"roles":{"body-1":role}}
        DuplicateService().apply_groups(copies, opts)
        if scenario == "selected":
            from otis_culling.culling.scenes import refresh_scene_variants
            copies[1].quality_evidence["subject_context"] = {"body_ids":["body-1"]}
            refresh_scene_variants(copies, opts)
        states = [r.quality_evidence[KEY]["state"] for r in copies]
        if scenario == "background":
            assert states == ["MOMENT","MOMENT"]
        else:
            assert "MOMENT" not in states, scenario
            assert copies[1].quality_evidence[KEY]["region"] == "body", scenario
            assert not copies[1].quality_evidence[KEY].get("review_conflict"), scenario


def test_missing_back_view_body_track_can_use_verified_source_region(tmp_path):
    from otis_culling.culling.moments import compare_moment
    from otis_culling.culling.variants import compare_variants
    left, right = burst(tmp_path, (100,101))
    right.quality_evidence["variant_observation"]["people"].clear()
    left.quality_evidence["subject_context"] = {"body_ids":["body-0"]}
    assert compare_moment(left, right, "balanced", compare_variants(left, right)).state == "MOMENT"


def test_small_but_source_refined_faces_can_change_head_pose(tmp_path):
    rows = burst(tmp_path, (100,101))
    for i,r in enumerate(rows):
        r.face_evidence["face_observations"] = [
            {"face_id":"central", "face_region":[.49,.35,.028,.05], "face_width_px":110,
             "validity":"VALID", "eye_gaze":"UNKNOWN", "head_direction":"SIDE", "yaw":32., "pitch":float(i*23)}]
    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows] == [True, True]
    assert rows[1].quality_evidence[KEY]["region"] == "face"


def test_within_moment_independent_bilateral_eye_evidence_beats_frame_sharpness(tmp_path):
    from otis_culling.culling.ranker import rank_group
    first, second, wink = burst(tmp_path)
    for row, (left,right,score) in zip((first,second,wink), ((.03,.08,4.),(.26,.27,-3.),(.05,.28,4.))):
        face = {"face_id":"lead", "face_region":[.40,.2,.13,.20],"face_width_px":150,
                "validity":"VALID","significance":"SUBJECT", "normalized_face_blur":.8,
                "head_direction":"FRONT", "eye_gaze":"UNKNOWN", "eye_status":"UNKNOWN",
                "visibility":{"left_eye":"CLEAR","right_eye":"CLEAR"},
                "left_ear":left, "right_ear":right, "left_blink_score":score, "right_blink_score":score}
        row.face_evidence["face_observations"] = [face]
    ranked = rank_group((first,second,wink), settings(), editorial=True)
    assert [r.asset_id for r in ranked] == [second.asset.asset_id,wink.asset.asset_id,first.asset.asset_id]
    off = settings()
    off.eye_sensitivity = 0
    assert rank_group((first,second,wink),off,editorial=True)[0].asset_id == first.asset.asset_id


def test_group_rank_checks_a_missing_row_faces_pose_against_a_clear_neighbor(tmp_path):
    from otis_culling.culling.ranker import rank_group
    rows = burst(tmp_path)
    for i,row in enumerate(rows):
        row.quality_evidence["subject_context"] = {"face_ids":["middle","edge"], "row_ids":["middle","edge"]}
        row.face_evidence["face_observations"] = [{
            "face_id":"middle","face_region":[.45,.3,.08,.12],"face_width_px":132, "validity":"VALID",
            "significance":"SUBJECT","head_direction":"FRONT","eye_status":"OPEN","normalized_face_blur":.6},
            {"face_id":"edge","face_region":[.04,.25,.08,.13],"face_width_px":125 if i==2 else 35,
             "validity":"VALID" if i==2 else "UNKNOWN","significance":"SUBJECT",
             "head_direction":"FRONT" if i==2 else "UNKNOWN","eye_status":"OPEN" if i==2 else "UNKNOWN"}]
    with Image.open(rows[0].asset.path) as im:
        pixels = np.array(im.convert("RGB"))
    # The head has changed position inside the detected box. The detector
    # abstains in both of the sharpest frames, but only the first differs.
    pixels[80:122,16:48] = np.random.default_rng(78).integers(5,230,(42,32,3),dtype=np.uint8)
    Image.fromarray(pixels).save(rows[0].asset.path,quality=90)
    rows[0].source_fingerprints[str(rows[0].asset.path)]["sha256"] = sha256(rows[0].asset.path.read_bytes()).hexdigest()
    ranked = rank_group(rows,settings(),editorial=True)
    assert ranked[0].asset_id == rows[1].asset.asset_id


def test_pinned_small_face_with_refined_expression_survives_editorial_collapsing(tmp_path):
    rows = burst(tmp_path, (100,101))
    for i,r in enumerate(rows):
        r.quality_evidence["subject_policy"] = {"roles":{"edge":"PINNED"}}
        r.face_evidence["face_observations"] = [
            {"face_id":"edge", "face_region":[.10,.33,.033,.05], "face_width_px":140,
             "validity":"VALID", "smile":(.1,.95)[i], "pitch":2., "yaw":3.}]
    DuplicateService().apply_groups(rows, settings())
    assert all(r.decision.auto_keep for r in rows)
    assert rows[1].quality_evidence[KEY]["region"] == "face"


def test_coordinated_pose_selects_peak_and_does_not_replace_it_with_upright_group(tmp_path):
    from otis_culling.culling.ranker import rank_group
    from otis_culling.culling.variants import compare_variants
    from otis_culling.culling.moments import compare_moment
    rows = burst(tmp_path)
    ids = [f"face-{j}" for j in range(4)]
    for i,r in enumerate(rows):
        r.quality_evidence["subject_context"] = {"row_ids":ids,"face_ids":ids,"coordinated_motion":i>0}
        r.face_evidence["face_observations"] = [
            {"face_id":key,"face_region":[.13+j*.22,.32,.035,.065], "validity":"VALID","face_width_px":60,
             "normalized_face_blur":.6, "head_direction":"UNKNOWN", "eye_status":"UNKNOWN",
             "eye_gaze":"UNKNOWN", "pitch":float((0,-17,-30)[i] + j)}
            for j,key in enumerate(ids)]
    assert compare_moment(rows[0],rows[2],"balanced",compare_variants(rows[0],rows[2])).state == "VARIANT"
    assert rank_group(rows[1:],settings(),editorial=True)[0].asset_id == rows[2].asset.asset_id


def test_posed_row_camera_readiness_precedes_fine_focus_but_respects_natural_intent(tmp_path):
    from otis_culling.culling.ranker import rank_group
    rows = burst(tmp_path,(100,101))
    ids = [f"person-{j}" for j in range(5)]
    for i,r in enumerate(rows):
        r.quality_evidence["subject_context"] = {"row_ids":ids,"face_ids":ids}
        r.face_evidence["face_observations"] = [
            {"face_id":key, "face_region":[.11+j*.16,.32,.08,.12],"validity":"VALID","face_width_px":130,
             "head_direction":"FRONT","eye_status":"OPEN","normalized_face_blur":.68-i*.02,
             "eye_gaze":"CAMERA" if j<3+i else "UNKNOWN"} for j,key in enumerate(ids)]
    assert rank_group(rows,settings(),editorial=True)[0].asset_id == rows[1].asset.asset_id
    for r in rows:
        r.quality_evidence["subject_policy"] = {"intent":"REPORTAGE"}
    assert rank_group(rows,settings(),editorial=True)[0].asset_id == rows[0].asset.asset_id


def test_review_links_a_posed_row_members_observed_change_across_subgroups(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    from otis_culling.core import disposition
    rows = burst(tmp_path, (100,101))
    opts = settings()
    opts.decision_policy["rules"]["SIMILAR_REVIEW"]["action"] = "review"
    DuplicateService().apply_groups(rows, opts)
    ids = [f"person-{j}" for j in range(6)]
    for i,r in enumerate(rows):
        faces = [{"face_id":key,"face_region":[.04+j*.16,.25,.08,.14],"face_width_px":110,
                  "validity":"VALID","significance":"SUBJECT","eye_status":"OPEN","head_direction":"FRONT",
                  "eye_gaze":"CAMERA","pitch":1.,"yaw":0.,"normalized_face_blur":.6}
                 for j,key in enumerate(ids)]
        # A different person's measured gesture is worth keeping in the later frame.
        faces[-1]["smile"] = (.2,.7)[i]
        if i:
            faces[0].update(validity="UNKNOWN",eye_status="UNKNOWN",head_direction="UNKNOWN",eye_gaze="UNKNOWN")
        r.face_evidence["face_observations"] = faces
        r.quality_evidence["subject_context"] = {"row_ids":ids,"face_ids":ids}
    current = rows[1]
    with Image.open(current.asset.path) as im:
        pixels = np.array(im.convert("RGB"))
    pixels[80:125,16:48] = np.random.default_rng(80).integers(5,230,(45,32,3),dtype=np.uint8)
    Image.fromarray(pixels).save(current.asset.path,quality=95)
    current.source_fingerprints[str(current.asset.path)]["sha256"] = sha256(current.asset.path.read_bytes()).hexdigest()
    refresh_scene_variants(rows,opts)
    rel = current.quality_evidence[KEY]
    assert disposition(current) == "review" and rel["peer_id"] == rows[0].asset.asset_id
    assert rel["row_pose_alternative"]["face_id"] == ids[0] and rel["review_conflict"]
    assert disposition(rows[0]) == "keep"
    current.decision.set_manual(True)
    assert disposition(current) == "keep"
    # Expressly candid photography has no camera-facing row requirement.
    for r in rows:
        r.quality_evidence["subject_policy"] = {"intent":"REPORTAGE"}
    refresh_scene_variants(rows,opts)
    assert not current.quality_evidence[KEY].get("row_pose_alternative")

def test_missing_principal_body_data_preserves_the_image_without_assigning_a_review_task(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = burst(tmp_path, (100,101))
    opts = settings()
    DuplicateService().apply_groups(rows, opts)
    rows[1].quality_evidence["variant_observation"]["people"].clear()
    rows[0].quality_evidence["subject_context"] = {"body_ids":["body-0"]}
    rows[1].asset.path.unlink()
    refresh_scene_variants(rows,opts)
    for r in rows:
        rel = r.quality_evidence[KEY]
        assert r.decision.auto_keep and not rel["representative_id"]
        assert rel["state"] == "REVIEW" and not rel.get("review_conflict")
        assert rel["region"] == "body" and rel["reason"]


def portrait_pair(tmp_path):
    rows = burst(tmp_path, (100, 101))
    DuplicateService().apply_groups(rows, settings())
    for row in rows:
        row.quality_evidence.update(subject_context={"face_ids":["lead"], "body_ids":[]})
        face = dict(face_id="lead", scene_person_id="couple-1", match_confidence="HIGH", face_region=[.41,.25,.11,.18],
                    validity="VALID", face_width_px=160, significance="SUBJECT", eye_status="OPEN",
                    normalized_face_blur=.6, smile=.46, luma=.49, head_direction="FRONT",
                    visibility=dict(mouth="CLEAR", left_eye="CLEAR", right_eye="CLEAR"))
        row.face_evidence["face_observations"] = [face]
    return rows


def test_clean_portrait_selects_smiling_subject_over_sharper_background(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = portrait_pair(tmp_path)
    rows[1].face_evidence["face_observations"][0]["smile"] = .64
    refresh_scene_variants(rows, settings())
    assert {r.quality_evidence[KEY]["representative_id"] for r in rows} == {"1"}
    assert rows[1].decision.machine_rank == 1


def test_tied_expression_prefers_resolved_eye_detail(tmp_path):
    import base64
    from io import BytesIO
    from PIL import ImageFilter
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = portrait_pair(tmp_path)
    pixels = np.zeros((24,64), dtype=np.uint8) + 48
    pixels[:, ::4] = 185
    eye = Image.fromarray(pixels)
    for row, image in zip(rows, (eye.filter(ImageFilter.GaussianBlur(1.3)), eye)):
        buf = BytesIO()
        image.save(buf, format="JPEG", quality=88)
        row.face_evidence["face_observations"][0]["eye_crop_jpeg"] = base64.b64encode(buf.getvalue()).decode()
    refresh_scene_variants(rows, settings())
    assert rows[1].decision.machine_rank == 1


def test_comparable_faces_prefer_usable_light_and_clear_frame_edges(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = portrait_pair(tmp_path)
    a, b = [r.face_evidence["face_observations"][0] for r in rows]
    a["luma"] = .06
    refresh_scene_variants(rows, settings())
    assert rows[1].decision.machine_rank == 1
    a["luma"] = b["luma"]
    a["face_region"][0], b["face_region"][0] = .001, .021
    refresh_scene_variants(rows, settings())
    assert rows[1].decision.machine_rank == 1


def test_portrait_choice_respects_explicit_first_manual_and_unknown_subjects(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    for mode in ("first", "manual", "background", "different_person", "occluded", "invalid_smile"):
        rows = portrait_pair(tmp_path)
        opts = settings()
        face = rows[1].face_evidence["face_observations"][0]
        face["smile"] = .64
        if mode == "first":
            opts.decision_policy["params"]["representative"] = "first"
        elif mode == "manual":
            rows[0].decision.set_manual(True)
        elif mode == "background":
            face["significance"] = "BACKGROUND"
        elif mode == "different_person":
            face["scene_person_id"] = "guest"
        elif mode == "occluded":
            face["visibility"]["mouth"] = "UNCERTAIN"
        elif mode == "invalid_smile":
            face["smile"] = None
        refresh_scene_variants(rows, opts)
        if mode == "background" and not rows[0].quality_evidence[KEY]["set_id"]:
            assert all(r.decision.is_kept for r in rows)
        else:
            assert rows[0].quality_evidence[KEY]["representative_id"] == "0", mode


def test_weak_expression_noise_does_not_outweigh_clearly_better_light(tmp_path):
    from otis_culling.culling.scenes import refresh_scene_variants
    rows = portrait_pair(tmp_path)
    a, b = [r.face_evidence["face_observations"][0] for r in rows]
    a.update(smile=.20, luma=.05)
    b.update(smile=.02)
    refresh_scene_variants(rows, settings())
    assert rows[1].decision.machine_rank == 1


def test_clean_portrait_ranking_requires_an_eligible_complete_group(tmp_path):
    from otis_culling.culling.scenes import clean_portrait_preferences, refresh_scene_variants
    rows = portrait_pair(tmp_path)
    rows[1].face_evidence["face_observations"][0]["smile"] = .64
    refresh_scene_variants(rows, settings())
    for property_name in ("merge_protected", "source_requires_reanalysis"):
        rows[0].quality_evidence[property_name] = True
        assert clean_portrait_preferences(rows, settings()) == {}
        del rows[0].quality_evidence[property_name]
    rows[0].quality_evidence[KEY]["representative_eligible"] = False
    assert clean_portrait_preferences(rows, settings()) == {}
