"""R2 physical/importance overlay; never mutate legacy measurements or infer static from absence."""
from __future__ import annotations

from dataclasses import dataclass
from .face_identity import valid_box

PHYSICAL = frozenset({"LIVE_PERSON", "PICTURED", "STATUE", "OBJECT", "UNKNOWN"})
IMPORTANCE = frozenset({"PRIMARY", "PARTICIPANT", "SECONDARY", "BACKGROUND", "UNKNOWN"})
STATIC = frozenset({"PICTURED", "STATUE", "OBJECT"})


@dataclass(frozen=True)
class PhysicalRole:
    region_id: str
    physical_type: str
    importance: str
    evidence_ids: tuple[str, ...]
    confidence: str
    region: tuple[float, ...] = ()
    face: bool = False


@dataclass(frozen=True)
class RoleProof:
    """Ephemeral verified evidence from the active episode, not arbitrary saved labels."""
    physical_type: str
    importance: str
    semantic: bool
    independent_geometry: bool
    witness_ids: tuple[str, ...]
    owner_verified: bool = False
    conflict: bool = False

    @property
    def verified(self):
        return (not self.conflict and self.physical_type in PHYSICAL - {"UNKNOWN"}
                and self.importance in IMPORTANCE
                and bool(self.witness_ids) and len(self.witness_ids) <= 3
                and (self.owner_verified or (self.semantic and self.independent_geometry)))


@dataclass(frozen=True)
class RoleView:
    asset_id: str
    entries: tuple[PhysicalRole, ...]
    route: str

    @property
    def competitors(self):
        # Even positively classified background/depicted faces compete for identity.
        return tuple(e.region_id for e in self.entries if e.face)

    @property
    def participants(self):
        return tuple(e.region_id for e in self.entries if e.face and e.physical_type == "LIVE_PERSON"
                     and e.importance != "BACKGROUND")

    @property
    def unresolved(self):
        return tuple(e.region_id for e in self.entries if e.confidence != "VERIFIED"
                     or e.importance == "UNKNOWN")


def resolve_role_view(record, episode_evidence=None):
    """Physical types need positive evidence; missing body, face or motion never certifies a type."""
    aid = record.asset.asset_id
    q = record.quality_evidence
    faces = record.face_evidence.get("face_observations", ())
    bodies = q.get("variant_observation", {}).get("people", ())
    proofs = {} if episode_evidence is None else episode_evidence
    entries = []
    seen = set()

    def add(rid, box, is_face=False):
        if not isinstance(rid, str) or not rid or rid in seen:
            rid = "unresolved-" + str(len(entries))
            proof = None
        else:
            proof = proofs.get(rid)
        seen.add(rid)
        region = tuple(box) if valid_box(box) else ()
        if region and isinstance(proof, RoleProof) and proof.verified:
            entries.append(PhysicalRole(rid, proof.physical_type, proof.importance,
                                        proof.witness_ids, "VERIFIED", region, is_face))
        else:
            entries.append(PhysicalRole(rid, "UNKNOWN", "UNKNOWN", (), "UNKNOWN", region, is_face))

    for face in faces:
        add(face.get("face_id"), face.get("face_region"), True)
    # A body linked to a unique observed face is not a separate person.
    # Unlinked/duplicate links remain material unresolved regions.
    linked = set()
    for i, body in enumerate(bodies):
        idx = body.get("face_index")
        if type(idx) is int and 0 <= idx < len(faces) and idx not in linked:
            linked.add(idx)
            continue
        add("body-" + str(i), body.get("region"))
    if record.face_count != len(faces):
        add("unresolved-face-count", None)
    # Additional objects require a verified ROI from the evidence provider.
    # The adapter supplies (proof, box) only for independently measured regions.
    for rid, item in proofs.items():
        if rid not in seen and isinstance(item, tuple) and len(item) == 2:
            proof, box = item
            if isinstance(proof, RoleProof) and proof.verified and proof.physical_type in STATIC and valid_box(box):
                entries.append(PhysicalRole(rid, proof.physical_type, proof.importance,
                                            proof.witness_ids, "VERIFIED", tuple(box), False))
    material = [e for e in entries if e.importance != "BACKGROUND"]
    if not material or any(e.confidence != "VERIFIED" or e.importance == "UNKNOWN" for e in entries):
        route = "UNKNOWN"
    else:
        live = any(e.physical_type == "LIVE_PERSON" for e in material)
        static = any(e.physical_type in STATIC for e in material)
        route = "MIXED" if live and static else "LIVE" if live else "STATIC" if static else "UNKNOWN"
    return RoleView(aid, tuple(entries), route)
