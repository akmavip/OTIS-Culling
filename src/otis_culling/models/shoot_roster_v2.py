"""R2 direct local participant match; no global identity, no detector-count shortcut."""
from __future__ import annotations

from dataclasses import dataclass
from .delivery_roster import match_faces


@dataclass(frozen=True)
class RosterEvidence:
    state: str
    count_status: str
    matched_ids: tuple[tuple[str, str], ...] = ()
    unresolved: tuple[str, ...] = ()
    reason: str = ""


def match_roster(left, right, vectors):
    """All valid face competitors must participate in the mutual match.

    A missing face requires positive separate crop/occlusion evidence; absent
    such evidence the count stays unknown. A body count is not an identity.
    """
    if left.route == right.route == "STATIC" and not left.competitors and not right.competitors:
        return RosterEvidence("DIRECT", "VERIFIED", reason="STATIC_NO_LIVE")
    lv, rv = vectors.get(left.asset_id, {}), vectors.get(right.asset_id, {})
    lf, rf = left.competitors, right.competitors
    if not lf or not rf:
        return RosterEvidence("UNKNOWN", "UNKNOWN", reason="FACE_EVIDENCE_MISSING")
    pairs = match_faces(lf, rf, lv, rv)
    if pairs is None:
        return RosterEvidence("UNKNOWN", "UNKNOWN", reason="COMPETITOR_VECTOR_MISSING")
    lp, rp = set(left.participants), set(right.participants)
    matched = tuple(sorted((a, b) for a, b in pairs.items() if a in lp and b in rp))
    unresolved = tuple(sorted(set(left.unresolved) | set(right.unresolved)))
    if left.route == "UNKNOWN" or right.route == "UNKNOWN" or unresolved:
        # Known identical faces despite body-count noise can support a
        # candidate roster, but missing actual count never authorizes a cap.
        if (lp and len(matched)==len(lp)==len(rp) and unresolved
                and all(rid.startswith("body-") for rid in unresolved)
                and not any(e.face and e.confidence!="VERIFIED" for v in (left,right) for e in v.entries)):
            return RosterEvidence("PARTIAL","UNKNOWN",matched,unresolved,"BODY_COUNT_UNRESOLVED")
        return RosterEvidence("UNKNOWN", "UNKNOWN", matched, unresolved, "UNRESOLVED_ROLE")
    if len(matched) != len(lp) or len(matched) != len(rp):
        return RosterEvidence("UNKNOWN", "UNKNOWN", matched, reason="UNMATCHED_PARTICIPANT")
    if not lp and left.route != "STATIC":
        return RosterEvidence("UNKNOWN", "UNKNOWN", reason="NO_LIVE_ROSTER")
    return RosterEvidence("DIRECT", "VERIFIED", matched, reason="MUTUAL_SFACE")


def build_roster_anchors(episode, evidence, limit=3):
    """Independent direct witnesses only; never a chain/union of face identities."""
    if type(limit) is not int or not 1 <= limit <= 3:
        raise ValueError("INVALID_ROSTER_ANCHOR_LIMIT")
    anchors = []
    for row in episode:
        view = evidence.role_view(row)
        if view.route == "UNKNOWN" or view.unresolved:
            continue
        if all(evidence.pair(anchor, row).roster.state == "DIRECT" for anchor in anchors):
            anchors.append(row)
        if len(anchors) == limit:
            break
    return tuple(anchors)
