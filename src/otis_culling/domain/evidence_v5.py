"""Raw V5 observation validity. No ranking, policy or manual decision mutation."""
from __future__ import annotations

VERSION = 5


def validate_observation(record):
    face = record.face_evidence or {}
    variant = (record.quality_evidence or {}).get("variant_observation", {})
    people, faces = variant.get("people", []), face.get("face_observations", [])
    codes = list(record.diagnostics) + list(face.get("diagnostics", ()))
    face_failed = (face.get("eye_status") == "UNAVAILABLE" or
                   any(c.startswith(("FACE_MODEL_ERROR", "MODEL_WORKER_", "MODEL_PROVIDER_UNAVAILABLE",
                                     "MODEL_UNAVAILABLE", "MODEL_MANIFEST_", "MODEL_HASH_MISMATCH"))
                       for c in codes))
    body_failed = (variant.get("status") == "UNAVAILABLE" or
                   str(variant.get("diagnostic", "")).startswith(("VARIANT_MODEL_UNAVAILABLE","VARIANT_EVIDENCE_FAILED")))
    body = ("FAILED" if body_failed else "VALID" if variant.get("status") == "MEASURED" and people
            else "NOT_APPLICABLE" if variant.get("status") == "MEASURED" else "UNKNOWN")
    no_human = face.get("eye_status") == "NO_FACE" and not faces and not people and body == "NOT_APPLICABLE"
    if face_failed:
        face_state = "FAILED"
    elif faces and all(f.get("validity") == "VALID" and f.get("measurement") != "DETECTION_ONLY" for f in faces):
        face_state = "VALID"
    elif no_human:
        face_state = "NOT_APPLICABLE"
    else:
        face_state = "UNKNOWN"
    back_supported = bool(people) and all(p.get("orientation") == "BACK_SUPPORTED" for p in people)
    subject = ("FAILED" if "FAILED" in (face_state, body) else
               "NOT_APPLICABLE" if no_human else
               "VALID" if face_state == "VALID" or back_supported else "UNKNOWN")
    eyes = ("FAILED" if face_failed else "NOT_APPLICABLE" if no_human or back_supported else
            "VALID" if face_state == "VALID" and face.get("eye_status") in ("OPEN","CLOSED") else "UNKNOWN")
    measurements = {"face":face_state, "body":body, "subject":subject, "eyes":eyes}
    state = ("FAILED" if record.status != "OK" or "FAILED" in measurements.values() else
             "NOT_APPLICABLE" if no_human else "UNKNOWN" if "UNKNOWN" in measurements.values() else "VALID")
    return dict(version=VERSION,state=state,measurements=measurements,diagnostics=list(dict.fromkeys(codes)))
