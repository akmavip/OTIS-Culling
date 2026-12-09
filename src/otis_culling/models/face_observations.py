"""Reclassify measured per-face inputs without inference or invented scores."""
from __future__ import annotations

from ..core import CullingSettings
from ..media.quality_metrics import FaceBlurObservation, classify_face_blur

def measured_eye_status(item, sensitivity, minimum_eye_openness=None, studio_pitch_deg=None):
    if minimum_eye_openness is not None:
        return scene_eye_status(item, sensitivity, minimum_eye_openness, studio_pitch_deg)
    from ..face import EAR_CLOSED_THRESHOLD, PITCH_LOOKDOWN_EXCLUDE, SQUINT_SMILE_THRESHOLD, _tau, classify_eye_metrics
    ear, pitch = item.get("ear"), item.get("pitch")
    squint, blink = item.get("squint"), item.get("blink_score")
    width = item.get("face_width_px")
    if item.get("validity", "UNKNOWN") != "VALID" or (width is not None and width < 40):
        return "UNKNOWN"
    if item.get("eye_rule") == 2 and sensitivity and ear is not None:
        left, right = item.get("left_ear"), item.get("right_ear")
        if left is not None and right is not None and max(left,right) > 2.5 * max(min(left,right), .01):
            return "UNKNOWN"
        if ear <= EAR_CLOSED_THRESHOLD:
            if pitch is not None and pitch >= PITCH_LOOKDOWN_EXCLUDE:
                return "HEAD_DOWN"
            if blink is not None and blink < _tau(sensitivity) and ear <= .09:
                return "UNKNOWN"
            if squint is not None and squint >= SQUINT_SMILE_THRESHOLD:
                smile = item.get("smile")
                if smile is None or (smile >= .5 and blink is not None and blink >= _tau(sensitivity)):
                    return "UNKNOWN"
                if smile < .5:
                    squint = None
    return classify_eye_metrics(ear=ear, squint=squint, blink_score=blink, pitch=pitch,
                                sensitivity=sensitivity)


def classify_face_observations(observations:list[dict],settings:CullingSettings, *, subject_ids=None)->dict:
    if getattr(settings, "workflow_version", 2) >= 3:
        return classify_scene_faces(observations, settings, subject_ids=subject_ids)
    statuses=[]
    uncertain = False
    for item in observations:
        status = measured_eye_status(item, settings.eye_sensitivity)
        if (status == "UNKNOWN" and settings.eye_sensitivity and item.get("eye_rule") == 2
                and item.get("validity") == "VALID" and item.get("significance") != "BACKGROUND"
                and item.get("face_width_px", 0) >= 40):
            uncertain = True
        item["eye_status"] = status
        if item.get("significance") != "BACKGROUND":
            statuses.append(status)
    issues = {"EYE_UNCERTAIN"} if uncertain else set()
    if "CLOSED" in statuses:
        overall="CLOSED"
        issues.add("EYES_CLOSED")
    elif "HEAD_DOWN" in statuses:
        overall="HEAD_DOWN"
    elif statuses and all(state=="OPEN" for state in statuses):
        overall="OPEN"
    else:
        overall="UNKNOWN" if observations else "NO_FACE"
    if "HEAD_DOWN" in statuses:
        issues.add("HEAD_DOWN_EYE")
    blur=classify_face_blur([
        FaceBlurObservation(str(item.get("face_id",i)),item.get("normalized_face_blur"))
        for i,item in enumerate(observations) if item.get("significance") != "BACKGROUND"
    ],settings.blur_sensitivity)
    if blur.issue_code:
        issues.add(blur.issue_code)
    return {"eye_status":overall,"issues":sorted(issues)}


def _finite(value):
    from math import isfinite
    return type(value) in (int, float) and isfinite(value)


def scene_eye_status(item, sensitivity, minimum_eye_openness, studio_pitch_deg=None):
    """Require independent bilateral evidence before confirming closure."""
    from ..face import _tau
    tau = _tau(sensitivity)
    width = item.get("face_width_px")
    if tau is None or item.get("validity") != "VALID" or not _finite(width) or width < 40:
        return "UNKNOWN"
    eyes = (item.get("left_ear"), item.get("right_ear"))
    visibility = item.get("visibility") or {}
    if not all(_finite(ear) and 0 <= ear <= 1 for ear in eyes):
        return "UNKNOWN"
    if any(visibility.get(side) != "CLEAR" for side in ("left_eye", "right_eye")):
        return "UNKNOWN"
    sharpness = item.get("normalized_face_blur")
    if _finite(sharpness) and sharpness < .035:
        return "UNKNOWN"
    if max(eyes) > 2.3 * max(.01, min(eyes)):
        return "UNKNOWN"
    from .eye_votes import MAX_YAW, closed_votes
    votes, available = closed_votes(item, minimum_eye_openness)
    item["closed_votes"] = votes
    pitch, baseline_pitch = item.get("pitch"), item.get("pitch_baseline")
    relative_pitch = (pitch - baseline_pitch if _finite(pitch) and _finite(baseline_pitch)
                      else pitch if _finite(pitch) else None)
    yaw = item.get("yaw")
    sharp = _finite(item.get("normalized_face_blur")) and item["normalized_face_blur"] >= .035
    if sharp and available >= 2 and votes >= 2 and (not _finite(yaw) or abs(yaw) <= MAX_YAW):
        smile, cheek, look_down = item.get("smile"), item.get("cheek_squint"), item.get("eye_look_down")
        smiling = _finite(smile) and smile >= .5
        if smiling and _finite(cheek) and cheek >= .4:
            return "SQUINT_SMILE"
        if smiling and (item.get("head_direction") == "DOWN"
                        or (relative_pitch is not None and relative_pitch >= 20)):
            return "SQUINT_SMILE"
        if (_finite(look_down) and look_down >= .5 and relative_pitch is not None and relative_pitch >= 15
                and max(eyes) > .05):
            return "HEAD_DOWN"
        if not (smiling and not _finite(cheek)):
            # A smile measured without cheek data (older sessions) keeps the legacy path below.
            return "CLOSED"
    down = item.get("head_direction") == "DOWN"
    if _finite(item.get("pitch")) and _finite(item.get("pitch_baseline")):
        down = item.get("head_direction") != "SIDE" and item["pitch"] - item["pitch_baseline"] >= 20
    if studio_pitch_deg is not None and _finite(item.get("pitch")):
        down = item.get("head_direction") != "SIDE" and item["pitch"] >= studio_pitch_deg
    if down or item.get("eye_gaze") == "DOWN":
        return "HEAD_DOWN"
    baseline = item.get("open_ear_baseline")
    # Scale the photographer's reference EAR by the subject's measured open eyes.
    threshold = minimum_eye_openness
    tracked_reference = (item.get("match_confidence") == "HIGH" and _finite(baseline)
                         and .09 <= baseline <= .55)
    if tracked_reference:
        threshold *= max(.55, min(1.3, baseline / .25))
    scores = (item.get("left_blink_score"), item.get("right_blink_score"))
    average = item.get("blink_score")
    blink_unavailable = scores == (None, None) and average is None
    # The pinned BlinkCNN returns raw signed scores, not probabilities. Its
    # combined score, when present, comes from averaging these same two eyes.
    scores_valid = all(_finite(v) for v in scores)
    if not blink_unavailable:
        if not scores_valid or (average is not None and
                (not _finite(average) or not min(scores) <= average <= max(scores))):
            return "UNKNOWN"
    if min(eyes) > threshold:
        if scores_valid and max(scores) >= tau:
            return "UNKNOWN"
        return "OPEN"
    if max(eyes) > threshold:
        return "UNKNOWN"
    # Below the source-crop refinement boundary, the eyes may still be too
    # small to distinguish eyelids from shadows. Unknown iris gaze is normal
    # when eyelids are shut, but a side gaze or non-frontal head is ambiguous.
    if (width < 80 or not _finite(sharpness) or item.get("head_direction") != "FRONT"
            or item.get("eye_gaze") not in ("CAMERA", "UNKNOWN")
            or item.get("manual_obstruction") in ("LEFT_HAIR", "RIGHT_HAIR", "HAND", "FLOWERS", "FOREGROUND")):
        return "UNKNOWN"
    squint, smile = item.get("squint"), item.get("smile")
    if not all(_finite(v) and 0 <= v <= 1 for v in (squint, smile)):
        return "UNKNOWN"
    if squint >= .70 and smile >= .5:
        if not scores_valid or not all(v >= tau for v in scores):
            return "SQUINT_SMILE"
        return "UNKNOWN"
    if scores_valid and all(v >= tau for v in scores):
        return "CLOSED"
    if blink_unavailable and tracked_reference and max(eyes) < threshold * .45:
        return "CLOSED"
    return "UNKNOWN"


def overall_eye_status(statuses, *, fallback="UNKNOWN"):
    return next((state for state in ("CLOSED", "UNKNOWN", "HEAD_DOWN", "SQUINT_SMILE", "OPEN")
                 if state in statuses), fallback)


def selected_subjects(observations, scope, subject_ids=None):
    candidates = [f for f in observations if f.get("significance") not in {"BACKGROUND","PICTURED"}]
    if subject_ids is not None:
        return [f for f in candidates if f.get("face_id") in subject_ids]
    if scope != "primary" or not candidates:
        return candidates
    return ([f for f in candidates if f.get("significance") == "PINNED"]
            or [max(candidates, key=lambda f: f.get("face_width_px") or 0)])


def classify_scene_faces(observations, settings, *, subject_ids=None):
    statuses, significant = [], []
    snapshot = getattr(settings, "decision_policy", None)
    scope = snapshot.get("params", {}).get("subject_scope", "primary") if snapshot else "all"
    selected = {id(f) for f in selected_subjects(observations, scope, subject_ids)}
    for item in observations:
        item["eye_status"] = scene_eye_status(item, settings.eye_sensitivity, settings.minimum_eye_openness,
                                             settings.studio_pitch_deg if settings.learn_preferences else None)
        item["eye_reference"] = "BURST" if _finite(item.get("open_ear_baseline")) else "GENERAL"
        if id(item) in selected:
            status = item["eye_status"]
            if status == "CLOSED" and item.get("significance") not in ("SUBJECT", "PINNED"):
                # Keep the per-face observation visible until the photographer
                # confirms whether this person belongs to the group.
                status = "UNKNOWN"
            statuses.append(status)
            significant.append(item)
    issues = set()
    for status, code in (("CLOSED", "EYES_CLOSED"), ("HEAD_DOWN", "HEAD_DOWN_EYE"), ("UNKNOWN", "EYE_UNCERTAIN")):
        if status in statuses and settings.eye_sensitivity:
            issues.add(code)
    if snapshot and "SQUINT_SMILE" in statuses and settings.eye_sensitivity:
        issues.add("HEAD_DOWN_EYE")
    primary = max(significant, key=lambda f: f.get("face_width_px") or 0) if significant else None
    blur = classify_face_blur([FaceBlurObservation(str(primary.get("face_id", 0)), primary.get("normalized_face_blur"))]
                              if primary is not None else [], settings.blur_sensitivity)
    if blur.issue_code:
        issues.add(blur.issue_code)
    overall = overall_eye_status(statuses, fallback="UNKNOWN" if observations else "NO_FACE")
    return {"eye_status": overall, "issues": sorted(issues)}
