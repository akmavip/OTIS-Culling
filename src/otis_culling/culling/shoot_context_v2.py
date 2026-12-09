"""R2 contexts are certified direct relationships, not clock clusters."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from ..sources.fingerprints import FingerprintCancelled


@dataclass(frozen=True)
class ShootContext:
    context_id: str
    member_ids: tuple[str, ...]
    route: str
    roster_anchor_ids: tuple[str, ...]
    coverage_units: tuple[tuple[str, ...], ...]
    protection_reasons: tuple[tuple[str,str], ...]
    cap_key: str = ""


def _id(row):
    return row.asset.asset_id


def _direct(proof):
    return (proof.context == "DIRECT" and proof.roster.state in {"DIRECT","PARTIAL"}
            and proof.background.state == "DIRECT" and proof.route != "UNKNOWN"
            and (proof.route != "OBSERVED" or (proof.roster.state=="PARTIAL" and not proof.cap_key))
            and proof.content != "PROTECTED_DISTINCT")


def _same(proof):
    return (_direct(proof) and proof.route!="OBSERVED" and proof.roster.state=="DIRECT" and proof.roster.count_status == "VERIFIED"
            and proof.content == "SAME_SETUP_ALTERNATIVE" and proof.replacement == "SAFE")


def _check(cancel):
    if cancel and cancel():
        raise FingerprintCancelled()


def build_shoot_contexts(episode, evidence, options, should_cancel=None):
    """Require direct anchor and last membership; content is a separate relation."""
    rows, units, anchors, protected = [], [], [], {}
    route, cap_key = "UNKNOWN", ""

    def finish():
        ids = tuple(map(_id, rows))
        ctx = "shoot-" + sha256("\0".join(ids).encode()).hexdigest()[:24]
        return ShootContext(ctx, ids, route, tuple(map(_id,anchors)),
                            tuple(tuple(map(_id,u)) for u in units),
                            tuple(sorted(protected.items())),cap_key)

    for row in episode:
        _check(should_cancel)
        if not rows:
            rows, units, anchors = [row], [[row]], [row]
            protected = {}
            route, cap_key = "UNKNOWN", ""
            continue
        p = evidence.pair(rows[0],row)
        q = p if len(rows)==1 else evidence.pair(rows[-1],row)
        if (not _direct(p) or not _direct(q) or p.route != q.route
                or p.cap_key != q.cap_key
                or (route != "UNKNOWN" and (p.route != route or p.cap_key != cap_key))):
            if route == "UNKNOWN":
                protected[_id(rows[0])] = p.reason
            yield finish()
            rows, units, anchors = [row], [[row]], [row]
            protected = {}
            route, cap_key = "UNKNOWN", ""
            continue
        route, cap_key = p.route,p.cap_key
        # Keep independent direct coverage units; do not chain equivalent poses.
        placed = False
        for unit in units:
            first = evidence.pair(unit[0],row)
            last = first if len(unit)==1 else evidence.pair(unit[-1],row)
            if _same(first) and _same(last):
                unit.append(row)
                placed = True
                break
        if not placed:
            units.append([row])
            protected[_id(row)] = "CONTENT_UNRESOLVED"
        if len(anchors)<3 and all(_direct(evidence.pair(anchor,row)) for anchor in anchors):
            anchors.append(row)
        rows.append(row)
    if rows:
        if route == "UNKNOWN":
            protected.setdefault(_id(rows[0]),"UNVERIFIED_CONTEXT")
        yield finish()
