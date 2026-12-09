"""V10 bounded retrieval: temporal neighbors plus one visual candidate.
No episode partition, model inference, persistent index or all-pairs matrix.
"""
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from math import dist, isfinite
import sqlite3
import struct

from ..sources.capture_timeline import clock_for
from ..sources.fingerprints import FingerprintCancelled
from .scenes import has_deliverable_source
from .variants import family_digest
from .shoot_selector_v2 import _base

LOCAL_RADIUS = 2
GLOBAL_K = 1
MAX_BUCKET_PROBES = 8
MAX_BUCKET_RADIUS = 4


def check(cancel):
    if cancel and cancel():
        raise FingerprintCancelled()


def eligible(row):
    return (has_deliverable_source(row) and family_digest(row) is not None
            and not row.quality_evidence.get("merge_protected")
            and row.decision.override is None and _base(row)[0]=="keep")


def canonical(a,b):
    return tuple(sorted((a,b)))


def dino_cache_reader(identity):
    """Existing pinned PCA profile only; lookup is advisory, never a proof."""
    from ..models.pilot_assets import REFERENCE_FILES
    from ..models.embeddings import VERSION
    model=f"dino/{REFERENCE_FILES['dino'][1]}/{VERSION}/{REFERENCE_FILES['pca'][1]}"
    conn=getattr(identity,"connection",None)
    def read(row):
        value=row.quality_evidence.get("group_embedding",{}).get(model)
        if value is None and conn is not None:
            digest=row.source_fingerprints.get(str(row.asset.path),{}).get("sha256")
            try:
                raw=conn.execute("SELECT vector FROM group_vectors WHERE source_sha=? AND model=?",
                                 (digest,model)).fetchone()
                if raw and len(raw[0])==512:
                    value=struct.unpack("<128f",raw[0])
            except (sqlite3.Error,TypeError,ValueError,struct.error):
                return None
        if not isinstance(value,(list,tuple)) or len(value)!=128:
            return None
        try:
            v=tuple(float(x) for x in value)
            if all(isfinite(x) for x in v):
                return v
        except (TypeError,ValueError,OverflowError):
            pass
        return None
    return read


@dataclass(frozen=True)
class Feature:
    asset_id: str
    name: str
    seconds: float | None
    stream: tuple | None
    folder: tuple
    scene: str | None
    phash: int | None
    color: tuple
    dino: tuple | None


@dataclass(frozen=True)
class Retrieval:
    pairs: tuple
    deep_pairs: tuple
    local_pairs: frozenset
    global_pairs: frozenset
    score_ops: int
    eligible_count: int
    dino_count: int


def features(row, read_vector):
    clock=clock_for(row.asset)
    key,seconds=(clock[0],clock[1]) if clock else (None,None)
    # The folder/name fallback is merely a weak ordering hint.
    folder=(str(row.asset.root),str(row.asset.path.parent))
    h=row.phash
    h=int.from_bytes(h,"big") if isinstance(h,bytes) and len(h)==32 else None
    try:
        color=tuple(float(x) for x in (row.color_signature or ()))
        if not all(isfinite(x) for x in color): color=()
    except (ValueError,TypeError,OverflowError):
        color=()
    return Feature(row.asset.asset_id,row.asset.relative_path,seconds,key,folder,
                   row.quality_evidence.get("burst_v3",{}).get("scene_id"),
                   h,color,read_vector(row))


def bucket_keys(f):
    keys=[]
    if f.scene: keys.append(("scene",f.scene))
    if f.phash is not None:
        keys.extend(("hash",i,(f.phash>>(i*64))&255) for i in range(4))
    if f.dino:
        keys.extend(("dino",j,sum((f.dino[8*j+i]>=0)<<i for i in range(8))) for j in range(2))
    return keys[:MAX_BUCKET_PROBES]


def retrieve(rows,identity=None,should_cancel=None):
    """P0 S2 Top-1, selected on linked cached reference. Only cheap scores here."""
    check(should_cancel)
    vector=dino_cache_reader(identity)
    fs={}
    for r in rows:
        check(should_cancel)
        if eligible(r):
            f=features(r,vector)
            fs[f.asset_id]=f
    order=sorted(fs,key=lambda a:(fs[a].seconds is None,fs[a].seconds or 0,fs[a].name,a))
    positions={a:i for i,a in enumerate(order)}
    streams=defaultdict(list)
    buckets=defaultdict(list)
    for a in order:
        f=fs[a];pos=positions[a]
        streams[(f.stream,f.folder)].append(pos)
        for key in bucket_keys(f):buckets[key].append(pos)
    local=set();global_pairs=set();scores={}
    score_ops=0
    def score(a,b):
        nonlocal score_ops
        pair=canonical(a,b)
        if pair in scores:
            return scores[pair]
        x,y=fs[a],fs[b]
        score_ops+=1
        h=(x.phash^y.phash).bit_count() if x.phash is not None and y.phash is not None else 256
        col=dist(x.color,y.color) if x.color and len(x.color)==len(y.color) else 1e6
        d=sum(u*v for u,v in zip(x.dino,y.dino))/4 if x.dino and y.dino else -1.
        dt=abs(x.seconds-y.seconds) if x.seconds is not None and y.seconds is not None and x.stream==y.stream else 1e9
        score_value=(int(bool(x.scene and x.scene==y.scene)),d,-h,-col,-dt)
        scores[pair]=score_value
        return score_value
    for a in order:
        check(should_cancel)
        f=fs[a];pos=positions[a]
        lane=streams[(f.stream,f.folder)]
        j=bisect_left(lane,pos)
        loc={order[t] for t in lane[max(0,j-LOCAL_RADIUS):j+LOCAL_RADIUS+1]}-{a}
        local.update(canonical(a,b) for b in loc)
        cand=set()
        for key in bucket_keys(f):
            lane=buckets[key];j=bisect_left(lane,pos)
            cand.update(order[t] for t in lane[max(0,j-MAX_BUCKET_RADIUS):j+MAX_BUCKET_RADIUS+1])
        cand-={a}|loc
        # At most seven bounded buckets; max 56 scored neighbors per query.
        if cand:
            b=max(cand,key=lambda b:(score(a,b),b))
            global_pairs.add(canonical(a,b))
    pairs=local|global_pairs
    for a,b in pairs:
        check(should_cancel);score(a,b)
    ranked=tuple(sorted(pairs,key=lambda p:(scores[p],p),reverse=True))
    return Retrieval(ranked,ranked[:2*len(fs)],frozenset(local),frozenset(global_pairs),
                     score_ops,len(fs),sum(f.dino is not None for f in fs.values()))
