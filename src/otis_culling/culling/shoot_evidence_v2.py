"""R2 bounded direct comparison evidence, independent of legacy set membership."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from math import atan2, degrees, hypot

from ..diagnostics import timing
from ..models.face_identity import valid_box
from ..models.delivery_roster import match_faces
from ..models.shoot_roles_v2 import RoleProof, resolve_role_view
from ..models.shoot_roster_v2 import RosterEvidence, match_roster
from ..sources.fingerprints import FingerprintCancelled
from .variants import family_digest, _frame_distance

MAX_PAIRS = 2016
MAX_ORB = 6


@dataclass(frozen=True)
class BackgroundEvidence:
    state: str = "UNKNOWN"
    full_coverage: bool = False
    reason: str = ""
    support_ratios: tuple[float, ...] = ()
    content_coverage: bool = False
    whole_frame_agreement: bool = False


@dataclass(frozen=True)
class PairEvidence:
    context: str = "UNKNOWN"
    roster: RosterEvidence = RosterEvidence("UNKNOWN", "UNKNOWN")
    background: BackgroundEvidence = BackgroundEvidence()
    content: str = "UNKNOWN"
    replacement: str = "NONE"
    witness_ids: tuple[str, ...] = ()
    reason: str = "UNKNOWN"
    stable: bool = True
    route: str = "UNKNOWN"
    cap_key: str = ""


def _check(cancel):
    if cancel and cancel():
        raise FingerprintCancelled()


def _key(row):
    return row.asset.asset_id


def _canonical(a, b):
    return (a, b) if _key(a) <= _key(b) else (b, a)


class EpisodePairCache:
    """Cache canonical direct proof only; transient budget exhaustion is not a negative."""
    def __init__(self, should_cancel=None):
        self.entries = {}
        self.epoch = None
        self.should_cancel = should_cancel
        self.stats = Counter()

    def get_or_compute(self, a, b, epoch, provider):
        _check(self.should_cancel)
        if epoch != self.epoch:
            self.entries.clear()
            self.epoch = epoch
        first, second = _canonical(a, b)
        if first is second or _key(first) == _key(second):
            return PairEvidence(reason="SAME_ASSET")
        da, db = family_digest(first), family_digest(second)
        if da is None or db is None:
            return PairEvidence(reason="SOURCE_FINGERPRINT_MISSING")
        key = (_key(first), da, _key(second), db)
        if key in self.entries:
            self.stats["pair_cache_hits"] += 1
            return self.entries[key]
        if len(self.entries) >= MAX_PAIRS:
            return PairEvidence(reason="PAIR_BUDGET", stable=False)
        self.stats["pair_attempts"] += 1
        result = provider(first, second)
        _check(self.should_cancel)
        if result.stable:
            self.entries[key] = result
        self.stats["reason_" + result.reason] += 1
        return result


def _background_mask(row, rgb):
    import numpy as np
    h, w = rgb.shape[:2]
    mask = np.full((h, w), 255, np.uint8)
    boxes = [f.get("face_region") for f in row.face_evidence.get("face_observations", ())]
    boxes += [b.get("region") for b in row.quality_evidence.get("variant_observation", {}).get("people", ())]
    for box in boxes:
        if not valid_box(box):
            return None
        x, y, bw, bh = box
        # ORB descriptor support must not straddle a measured subject.
        pad = 16
        mask[max(0, int(y*h)-pad):min(h, int((y+bh)*h)+pad),
             max(0, int(x*w)-pad):min(w, int((x+bw)*w)+pad)] = 0
    return mask


def _thumbnail(row):
    from io import BytesIO
    from PIL import Image
    import numpy as np
    from .v9_source import _resize
    if not row.thumbnail_png:
        return None
    with Image.open(BytesIO(row.thumbnail_png)) as im:
        if im.width*im.height > 4_000_000:
            return None
        return _resize(np.asarray(im.convert("RGB")))


@timing.timed("SHOOT_BACKGROUND_ORB")
def background_geometry(a, b):
    """Masked existing thumbnail ORB; no full source or model inference.

    Common background proves context, not interchangeable foreground/content.
    Overlap alone never proves interchangeable content.
    """
    import cv2
    import numpy as np
    from .moments import _image_agreement
    try:
        rgb = [_thumbnail(a), _thumbnail(b)]
        if any(im is None for im in rgb):
            return BackgroundEvidence(reason="THUMBNAIL_MISSING")
        masks = [_background_mask(row, im) for row, im in zip((a,b), rgb)]
        if any(m is None or not m.any() for m in masks):
            return BackgroundEvidence(reason="BACKGROUND_MASK_UNKNOWN")
        gray = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in rgb]
        orb = cv2.ORB_create(1500)
        features = [orb.detectAndCompute(im, mask) for im,mask in zip(gray,masks)]
        if any(desc is None for _,desc in features):
            return BackgroundEvidence(reason="BACKGROUND_FEATURES_MISSING")
        (ka, da), (kb, db) = features
        matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da,db)
        if len(matches) < 120:
            return BackgroundEvidence(reason="BACKGROUND_FEATURES_MISSING")
        pa = np.float32([ka[m.queryIdx].pt for m in matches])
        pb = np.float32([kb[m.trainIdx].pt for m in matches])
        matrix, inliers = cv2.estimateAffinePartial2D(pa,pb,method=cv2.RANSAC,ransacReprojThreshold=3.)
        if matrix is None or inliers is None or not np.isfinite(matrix).all():
            return BackgroundEvidence(reason="BACKGROUND_TRANSFORM_UNKNOWN")
        count = int(inliers.sum())
        scale = hypot(*matrix[:,0])
        angle = degrees(atan2(matrix[1,0],matrix[0,0]))
        if count < 120 or count/len(matches) < .40 or abs(angle) > 4 or not .5 <= scale <= 2:
            return BackgroundEvidence(reason="BACKGROUND_TRANSFORM_UNKNOWN")
        reverse = cv2.invertAffineTransform(matrix)
        coverage, ratios, covered_content, whole = [], [], [], []
        for source,target,sm,tm,mat in ((rgb[0],rgb[1],masks[0],masks[1],matrix),
                                        (rgb[1],rgb[0],masks[1],masks[0],reverse)):
            size = target.shape[1],target.shape[0]
            support = cv2.warpAffine(np.ones(source.shape[:2],np.float32),mat,size) >= 1.-1e-6
            ratios.append(float(support.mean()))
            if ratios[-1] < .45:
                return BackgroundEvidence(reason="BACKGROUND_SUPPORT_UNKNOWN")
            overlap = (cv2.warpAffine((sm>0).astype(np.float32),mat,size) >= 1.-1e-6) & (tm>0)
            aligned = cv2.warpAffine(source,mat,size)
            agreement = _image_agreement(aligned,target,4,overlap)
            if not agreement or agreement[0] < .90 or agreement[1] < .72 or agreement[2] > 18 or agreement[3]:
                return BackgroundEvidence(reason="BACKGROUND_CONTENT_UNKNOWN")
            coverage.append(bool(support.all()))
            # Missing warped pixels need independent exact same-coordinate
            # corroboration; a high overlap fraction by itself is insufficient.
            covered = coverage[-1] or (source.shape == target.shape
                and np.array_equal(source[~support],target[~support]))
            covered_content.append(bool(covered))
            detail = _image_agreement(aligned,target,4,support) if covered else None
            whole.append(bool(detail and detail[0]>=.94 and detail[1]>=.85
                              and detail[2]<=12 and not detail[3]))
        return BackgroundEvidence("DIRECT", all(coverage), "MASKED_ORB",
                                  tuple(ratios), all(covered_content) and all(whole), all(whole))
    except (OSError, ValueError, TypeError, cv2.error):
        return BackgroundEvidence(reason="BACKGROUND_UNAVAILABLE")


def _observations(row):
    return {f.get("face_id"): f for f in row.face_evidence.get("face_observations", ())}


def _linked(row, face_id):
    faces = row.face_evidence.get("face_observations", ())
    return [b for b in row.quality_evidence.get("variant_observation", {}).get("people", ())
            if type(b.get("face_index")) is int and 0 <= b["face_index"] < len(faces)
            and faces[b["face_index"]].get("face_id") == face_id and valid_box(b.get("region"))]


def _live_proofs(a,b,pairs,background,settings):
    """Positive nonrigid change + independent background + semantic body link.

    Existing face/pose detectors alone cannot distinguish a print/statue.
    Require a reliable measured blink transition or corroborated nonrigid
    joint change of a linked live candidate. All other physical types HOLD.
    """
    result = {_key(a): {}, _key(b): {}}
    if background.state != "DIRECT":
        return result
    fa,fb = _observations(a),_observations(b)
    for x,y in pairs.items():
        first,second = fa[x],fb[y]
        if not all(f.get("validity") == "VALID" and f.get("head_direction") == "FRONT"
                   and all(f.get("visibility",{}).get(side) == "CLEAR" for side in ("left_eye","right_eye"))
                   for f in (first,second)):
            continue
        left_body,right_body = _linked(a,x),_linked(b,y)
        if len(left_body)!=1 or len(right_body)!=1:
            continue
        # Positive nonrigid change from existing normalized joint measures.
        # One detector discrepancy alone is not sufficient.
        from .variants import _vector_distance
        changes=[_vector_distance(left_body[0].get("pose",{}).get(j),
                                  right_body[0].get("pose",{}).get(j))
                 for j in ("11","12","13","14","15","16")]
        nonrigid=sum(v is not None and .24<v<=.65 for v in changes)>=2
        from .portrait_rank import bilateral_blink_vote
        blink=({first.get("eye_status"),second.get("eye_status")}=={"OPEN","CLOSED"}
               and any(bilateral_blink_vote(f,settings) for f in (first,second) if f.get("eye_status")=="CLOSED"))
        if not (nonrigid or blink):
            continue
        roles = [row.quality_evidence.get("subject_roles_v5",{}).get(fid,{})
                 for row,fid in ((a,x),(b,y))]
        if not all(role.get("role") in {"PRIMARY","SECONDARY"} and
                   role.get("confidence") == "HIGH" and "BODY_HEAD_LINK" in role.get("supporting_signals",())
                   for role in roles):
            continue
        for row,fid,role in ((a,x,roles[0]),(b,y,roles[1])):
            result[_key(row)][fid] = RoleProof("LIVE_PERSON",role["role"],True,True,(_key(a),_key(b)))
    return result


def _strict_frame(a,b):
    frame = _frame_distance(a.quality_evidence.get("variant_observation",{}),
                            b.quality_evidence.get("variant_observation",{}))
    return frame is not None and frame[0] <= 1.4 and frame[1] <= 6 and frame[2] <= 12


def _content_proof(a,b,roster,background,route):
    """Do not infer equal ceremony/action from time, background, or absent wrists."""
    qa,qb = a.quality_evidence,b.quality_evidence
    intent_a,intent_b = qa.get("effective_scene_intent"),qb.get("effective_scene_intent")
    if intent_a != intent_b or any(q.get("burst_v3",{}).get("review_conflict") for q in (qa,qb)):
        return "PROTECTED_DISTINCT"
    # A downsampled whole-frame signature cannot certify unseen crop
    # content. Geometry may establish membership but not replacement.
    if (background.state != "DIRECT" or roster.state != "DIRECT" or roster.count_status != "VERIFIED"
            or not (background.full_coverage or background.content_coverage)):
        return "UNKNOWN"
    natural = intent_a == "NATURAL"
    if route == "LIVE" and roster.matched_ids:
        if natural and any("EDGE_INTRUDER" in row.decision.issues
                           or row.quality_evidence.get("edge_regions") for row in (a,b)):
            return "UNKNOWN"
        minor = True
        # Preserve known large action changes independently of missing limbs.
        from .variants import _vector_distance
        for x,y in roster.matched_ids:
            p,q = _linked(a,x),_linked(b,y)
            if len(p)!=1 or len(q)!=1:
                return "UNKNOWN"
            distances = {j:_vector_distance(p[0].get("pose",{}).get(j),q[0].get("pose",{}).get(j))
                         for j in ("11","12","13","14","15","16","23","24")}
            if any(v is not None and v > (1.15 if j in ("15","16") else .70 if j in ("23","24") else .65)
                   for j,v in distances.items()):
                return "PROTECTED_DISTINCT"
            if any(distances[j] is None for j in ("11","12","13","14","15","16")):
                return "UNKNOWN"
            if natural:
                # Reuse existing V1 minor-pose limits, not its quota.
                box_a,box_b = p[0]["region"],q[0]["region"]
                scale = max(box_a[3]/box_b[3],box_b[3]/box_a[3])
                if (max(distances[j] for j in ("11","12","13","14"))>.24
                        or max(distances[j] for j in ("15","16"))>.48 or scale>1.4
                        or any(distances[j] is not None and distances[j]>.30 for j in ("23","24"))):
                    minor = False
                from .burst import HAND
                for side in ("left","right"):
                    ha,hb = ((body.get("hands") or {}).get(side) for body in (p[0],q[0]))
                    if bool(ha)!=bool(hb):
                        return "UNKNOWN"
                    if ha and hb:
                        distance = _vector_distance(ha.get("shape"),hb.get("shape"))
                        if distance is None:
                            return "UNKNOWN"
                        if distance>HAND[1]:
                            return "PROTECTED_DISTINCT"
                        if distance>HAND[0]:
                            minor = False
        # Existing legacy intent is the only available semantic evidence.
        # In reportage/natural contexts, preserve material action unless strict
        # whole-frame detail independently corroborates interchangeability.
        from .delivery_context import _visual
        if natural and minor and background.whole_frame_agreement and _strict_frame(a,b) and _visual(a,b):
            return "SAME_SETUP_ALTERNATIVE"
        if intent_a in {"GROUP","PORTRAIT"}:
            if _visual(a,b):
                return "SAME_SETUP_ALTERNATIVE"
        if intent_a in {"GROUP","PORTRAIT"} and _strict_frame(a,b):
            return "SAME_SETUP_ALTERNATIVE"
    # Static/mixed object correspondence needs positive object proof. No such
    # production semantic provider has been approved/validated (E05 HOLD).
    return "UNKNOWN"


class ShootEpisodeEvidence:
    """Episode-scoped source validated adapter. No native work on cached-only path."""
    def __init__(self, episode, settings, identity, validated_ids, should_cancel=None):
        self.rows = {_key(row):row for row in episode}
        self.settings = settings
        self.identity = identity
        self.validated = frozenset(validated_ids)
        self.cancel = should_cancel
        self.cache = EpisodePairCache(should_cancel)
        self.epoch = ("shoot-v2-r2.1", repr(settings.decision_policy))
        self.stats = Counter()
        self.vectors = {}
        self.role_proofs = {k:{} for k in self.rows}
        self.prepared = False
        self.source_checks = {}
        self.orb_remaining = MAX_ORB if identity is not None and not identity.cached_only else 0

    def role_view(self, row):
        return resolve_role_view(row,self.role_proofs.get(_key(row),{}))

    def _collect(self,row):
        key = _key(row)
        if key not in self.vectors:
            face_ids = tuple(_observations(row))
            self.vectors[key] = self.identity.collect(row, requested_face_ids=face_ids)
            self.stats["identity_requested_faces"] += len(face_ids)
            self.stats["identity_available_faces"] += len(self.vectors[key])
        else:
            self.stats["identity_row_cache_hits"] += 1
        return self.vectors[key]

    def pair(self,a,b):
        if _key(a) not in self.rows or _key(b) not in self.rows:
            return PairEvidence(reason="OUTSIDE_EPISODE")
        first,second = _canonical(a,b)
        base = self.cache.get_or_compute(first,second,self.epoch,self._compute)
        if base.reason != "OBSERVED_FACE_MATCH":
            return base
        # A cached observed pair is immutable. Resolve current per-row role
        # evidence again, since another direct pair may have witnessed it.
        left,right = self.role_view(first),self.role_view(second)
        roster = match_roster(left,right,self.vectors)
        if (roster.state!="DIRECT" or roster.count_status!="VERIFIED"
                or left.route!="LIVE" or right.route!="LIVE"):
            self.stats["resolved_role_or_roster_hold"] += 1
            return base
        witnesses = {_key(first),_key(second)}
        for view in (left,right):
            for entry in view.entries:
                witnesses.update(entry.evidence_ids)
        content = _content_proof(first,second,roster,base.background,left.route)
        count = len(left.participants)
        cap = "solo_cap" if count==1 else "duo_cap" if count==2 else "group_cap"
        self.stats["resolved_"+content] += 1
        return replace(base,roster=roster,content=content,
                       replacement="SAFE" if content=="SAME_SETUP_ALTERNATIVE" else "NONE",
                       witness_ids=tuple(sorted(witnesses)),reason="DIRECT_"+content,
                       route=left.route,cap_key=cap)

    def _candidate_reason(self,a,b):
        if not {_key(a),_key(b)} <= self.validated or self.identity is None:
            return "SOURCE_UNVERIFIED"
        if self.identity.cached_only:
            return "CACHED_BACKGROUND_PROOF_UNAVAILABLE"
        counts=[]
        for row in (a,b):
            faces=row.face_evidence.get("face_observations",())
            if not faces:
                return "STATIC_SEMANTIC_HOLD"
            if (len(faces)!=row.face_count or any(
                    not isinstance(f.get("face_id"),str) or not f["face_id"]
                    or f.get("validity")!="VALID" or not valid_box(f.get("face_region"))
                    for f in faces) or len(_observations(row))!=len(faces)):
                return "OBSERVED_ROSTER_UNRESOLVED"
            counts.append(len(faces))
        if counts[0]!=counts[1]:
            return "OBSERVED_COUNT_MISMATCH"
        if (a.quality_evidence.get("effective_scene_intent")!=b.quality_evidence.get("effective_scene_intent")
                or any(r.quality_evidence.get("burst_v3",{}).get("review_conflict") for r in (a,b))):
            return "CONTENT_BOUNDARY"
        return None

    def prepare(self):
        """Bounded adjacent/skip-one probes, reserving half the ORB budget."""
        if self.prepared:
            return
        self.prepared = True
        if self.identity is None or self.identity.cached_only or len(self.rows)<3:
            return
        from ..core import _policy_disposition_without_delivery, disposition
        from .delivery_context import _visual
        rows = list(self.rows.values())
        keeps = {k:(_policy_disposition_without_delivery(r.status,r.decision,r.quality_evidence)[0]
                    if r.quality_evidence.get("policy_result") else disposition(r))=="keep"
                 for k,r in self.rows.items()}
        candidates=[]
        for i,a in enumerate(rows):
            _check(self.cancel)
            for j in (i+1,i+2):
                if j>=len(rows):
                    continue
                b=rows[j]
                if not (keeps[_key(a)] or keeps[_key(b)]) or self._candidate_reason(a,b):
                    continue
                # Visual evidence is only a scheduling preference.
                if not _visual(a,b):
                    continue
                candidates.append((-(int(keeps[_key(a)])+int(keeps[_key(b)])),j-i,i,j))
        limit=min(MAX_ORB//2,self.orb_remaining)
        start=self.orb_remaining
        for _,_,i,j in sorted(candidates):
            if start-self.orb_remaining>=limit:
                break
            self.pair(rows[i],rows[j])
        self.stats["preprobe_orb_attempts"] += start-self.orb_remaining

    def _current_source(self,row):
        key=_key(row)
        if key not in self.source_checks:
            if self.identity.cached_only:
                self.source_checks[key]=key in self.validated
            else:
                from ..workflows.reclassification_evidence import source_matches_saved
                self.source_checks[key]=timing.measure_call("SHOOT_SOURCE_VERIFY",source_matches_saved,
                                                            row,should_cancel=self.cancel)
                self.stats["source_checks"]+=1
        return self.source_checks[key]

    def _compute(self,a,b):
        _check(self.cancel)
        reason = self._candidate_reason(a,b)
        if reason:
            self.stats["cheap_holds"] += 1
            return PairEvidence(reason=reason)
        if not self.orb_remaining:
            return PairEvidence(reason="ORB_BUDGET",stable=False)
        # Thumbnail geometry before source hashing, decode or SFace, even on
        # descriptor-supported pairs. A thumbnail miss never rejects a row.
        self.orb_remaining -= 1
        self.stats["orb_attempts"] += 1
        background = background_geometry(a,b)
        if background.state != "DIRECT":
            return PairEvidence(background=background,reason=background.reason)
        self.stats["direct_background_pairs"] += 1
        self.stats["partial_background_pairs"] += int(not background.full_coverage)
        self.stats["content_coverage_pairs"] += int(background.content_coverage)
        if not self._current_source(a) or not self._current_source(b):
            return PairEvidence(reason="SOURCE_STALE")
        av,bv = self._collect(a),self._collect(b)
        pairs = match_faces(tuple(_observations(a)),tuple(_observations(b)),av,bv)
        if pairs is None or len(pairs)!=len(_observations(a)) or len(pairs)!=len(_observations(b)):
            return PairEvidence(reason="ROSTER_UNRESOLVED")
        proofs = _live_proofs(a,b,pairs,background,self.settings)
        for key,entries in proofs.items():
            for fid,proof in entries.items():
                old=self.role_proofs[key].get(fid)
                if old is None:
                    self.role_proofs[key][fid]=proof
                    self.stats["verified_live_observations"] += 1
                elif old.physical_type!=proof.physical_type or old.importance!=proof.importance:
                    self.role_proofs[key][fid]=replace(old,conflict=True)
        # Direct observation of matched face competitors is not verified
        # physical participant count or a content/replacement license.
        roster=RosterEvidence("PARTIAL","UNKNOWN",tuple(sorted(pairs.items())),
                              reason="OBSERVED_FACE_MATCH")
        return PairEvidence("DIRECT",roster,background,"UNKNOWN","NONE",
                            (_key(a),_key(b)),"OBSERVED_FACE_MATCH",True,"OBSERVED","")
