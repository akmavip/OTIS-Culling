"""R3 episode-local background geometry. No subject identity or full-frame gate."""
from __future__ import annotations

from dataclasses import dataclass, field
from math import atan2, ceil, degrees, hypot
from types import SimpleNamespace

import cv2
import numpy as np

from .shoot_evidence_v2 import _background_mask, _thumbnail, _check
from .variants import family_digest
from ..diagnostics import timing

SAME = "SAME_BACKGROUND"
DIFFERENT = "DIFFERENT_BACKGROUND"
UNKNOWN = "UNKNOWN_BACKGROUND"


@dataclass(frozen=True)
class BackgroundProof:
    state: str = UNKNOWN
    reason: str = "UNMEASURED"
    route: str = "UNKNOWN"
    measurements: dict = field(default_factory=dict)
    transform: tuple = ()
    witness_ids: tuple = ()


@dataclass(frozen=True)
class BackgroundFeatures:
    asset_id: str
    family_digest: str
    preview: np.ndarray
    mask: np.ndarray
    keypoints: tuple
    descriptors: np.ndarray


class EpisodeBudget:
    """Canonical pair admissions shared by layers, with reserved geometry tokens."""
    def __init__(self, n):
        if not 0 <= n <= 64:
            raise ValueError("Episode size outside frozen bound")
        self.pair_limit = min(4*n, n*(n-1)//2, 256)
        self.orb_limit = min(2*n, self.pair_limit, 128)
        # A small episode still needs n-1 direct comparisons to form a
        # context. Reuse those proofs during selection; never exceed total G(n).
        self.membership_limit = min(self.orb_limit, max(0,n-1,self.orb_limit-ceil(.4*self.orb_limit)))
        self.pairs = set()
        self.orb_pairs = set()
        self.replacement = False

    def admit(self, key):
        if key in self.pairs:
            return True
        if len(self.pairs) >= self.pair_limit:
            return False
        self.pairs.add(key)
        return True

    def geometry(self, key):
        if key in self.orb_pairs:
            return True
        limit = self.orb_limit if self.replacement else self.membership_limit
        if not self.admit(key) or len(self.orb_pairs) >= limit:
            return False
        self.orb_pairs.add(key)
        return True


@timing.timed("R3_BACKGROUND_FEATURES")
def extract_background(row, png=None):
    """One immutable feature set per source family and R3 episode.

    v11.13: `png` replaces `row.thumbnail_png` (a preview the fresh run measured), decoded
    the same way; without it behaviour is unchanged."""
    digest = family_digest(row)
    if digest is None:
        return None
    try:
        rgb = _thumbnail(row if png is None else SimpleNamespace(thumbnail_png=png))
        if rgb is None:
            return None
        mask = _background_mask(row, rgb)
        if mask is None or not mask.any():
            return None
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        points, desc = cv2.ORB_create(1500).detectAndCompute(gray, mask)
        if desc is None or len(points) < 60:
            return None
        for array in (rgb, mask, desc):
            array.setflags(write=False)
        return BackgroundFeatures(row.asset.asset_id, digest, rgb, mask, tuple(points), desc)
    except (OSError, ValueError, TypeError, cv2.error):
        return None


def _spread(points, support):
    ys, xs = np.where(support)
    if not len(xs):
        return 0
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    if x0 == x1 or y0 == y1:
        return 0
    bins = set()
    for x,y in points:
        ix, iy = round(float(x)), round(float(y))
        if 0 <= iy < support.shape[0] and 0 <= ix < support.shape[1] and support[iy,ix]:
            bins.add((x > (x0+x1)/2, y > (y0+y1)/2))
    return len(bins)


def masked_agreement(left, right, support):
    """R3 localized texture agreement, without V2's subject-center gate."""
    h,w = left.shape[:2]
    if min(h,w)<80:
        return None
    size = (round(200*w/max(h,w)), round(200*h/max(h,w)))
    left,right = (cv2.resize(im,size,interpolation=cv2.INTER_AREA) for im in (left,right))
    mask = cv2.resize(support.astype(np.float32),size,interpolation=cv2.INTER_AREA)>=1.-1e-6
    if not mask.any():
        return None
    color = float(np.abs(left[mask].mean(axis=0)-right[mask].mean(axis=0)).max())
    a,b = (cv2.cvtColor(im,cv2.COLOR_RGB2GRAY) for im in (left,right))
    scores, bins, conflicts = [], set(), set()
    height,width = a.shape
    ys,xs = np.where(mask)
    for y in range(4,height-19,20):
        for x in range(4,width-19,20):
            tile = a[y:y+20,x:x+20]
            y0,x0 = max(0,y-4),max(0,x-4)
            bounds = np.s_[y0:y+24,x0:x+24]
            if tile.std()<7 or not mask[bounds].all():
                continue
            area = b[bounds]
            _,score,_,(dx,dy) = cv2.minMaxLoc(cv2.matchTemplate(area,tile,cv2.TM_CCOEFF_NORMED))
            scores.append(float(score))
            bins.add((x+10>(xs.min()+xs.max())/2,y+10>(ys.min()+ys.max())/2))
            if score<.53:
                best=area[dy:dy+20,dx:dx+20]
                if np.quantile(np.abs(tile.astype(np.int16)-best.astype(np.int16)),.85)>55:
                    conflicts.add((x,y))
    if len(scores)<8 or len(bins)<3:
        return None
    adjacent=any((x+20,y) in conflicts or (x,y+20) in conflicts for x,y in conflicts)
    return dict(median=float(np.median(scores)),p12=float(np.quantile(scores,.12)),
                color=color,tiles=len(scores),spread=len(bins),
                conflict=adjacent,unexplained=bool(conflicts))


@timing.timed("SHOOT_BACKGROUND_ORB")
def _geometry(first, second):
    ids=(first.asset_id,second.asset_id)
    m={}
    def unknown(reason):
        return BackgroundProof(reason=reason,measurements=m,witness_ids=ids)
    try:
        matches=cv2.BFMatcher(cv2.NORM_HAMMING,crossCheck=True).match(first.descriptors,second.descriptors)
        m["matches"]=len(matches)
        if len(matches)<60:
            return unknown("FEATURE_SUPPORT")
        pa=np.float32([first.keypoints[x.queryIdx].pt for x in matches])
        pb=np.float32([second.keypoints[x.trainIdx].pt for x in matches])
        matrix,inliers=cv2.estimateAffinePartial2D(pa,pb,method=cv2.RANSAC,ransacReprojThreshold=3.)
        if matrix is None or inliers is None or not np.isfinite(matrix).all():
            return unknown("TRANSFORM_UNKNOWN")
        good=inliers.ravel().astype(bool)
        count=int(good.sum())
        scale=hypot(*matrix[:,0])
        angle=degrees(atan2(matrix[1,0],matrix[0,0]))
        m.update(inliers=count,ratio=count/len(matches),scale=scale,angle=angle)
        if count<60 or m["ratio"]<.35 or not .4<=scale<=2.5 or abs(angle)>30:
            return unknown("TRANSFORM_SUPPORT")
        delta=pa[good]@matrix[:,:2].T+matrix[:,2]-pb[good]
        rms=float(np.sqrt(np.mean(np.sum(delta**2,axis=1))))
        m["rms"]=rms
        if not np.isfinite(rms) or rms>3:
            return unknown("TRANSFORM_RESIDUAL")
        reverse=cv2.invertAffineTransform(matrix)
        metrics=[]
        strict=(count>=120 and m["ratio"]>=.40 and .5<=scale<=2 and abs(angle)<=4)
        from .moments import _image_agreement
        for source,target,mat,points in ((first,second,matrix,pb[good]),
                                         (second,first,reverse,pa[good])):
            size=target.preview.shape[1],target.preview.shape[0]
            support=cv2.warpAffine(np.ones(source.mask.shape,np.float32),mat,size)>=1.-1e-6
            overlap=(cv2.warpAffine((source.mask>0).astype(np.float32),mat,size)>=1.-1e-6)&(target.mask>0)
            ratio=float(overlap.sum()/np.count_nonzero(target.mask))
            spread=_spread(points,overlap)
            aligned=cv2.warpAffine(source.preview,mat,size)
            old=_image_agreement(aligned,target.preview,4,overlap) if strict else None
            strict=bool(strict and support.mean()>=.45 and old and old[0]>=.90
                        and old[1]>=.72 and old[2]<=18 and not old[3])
            agreement=masked_agreement(aligned,target.preview,overlap)
            metrics.append(dict(overlap=ratio,frame_support=float(support.mean()),point_spread=spread,agreement=agreement))
        m["directions"]=metrics
        ratios=[v["overlap"] for v in metrics]
        relaxed=(min(ratios)>=.20 and max(ratios)>=.45 and all(
            v["point_spread"]>=3 and v["agreement"] and v["agreement"]["median"]>=.85
            and v["agreement"]["p12"]>=.65 and v["agreement"]["color"]<=24
            and not v["agreement"]["unexplained"] for v in metrics))
        if not strict and not relaxed:
            # Unsuccessful alignment is not positive evidence of a new scene.
            return unknown("BACKGROUND_AGREEMENT_UNKNOWN")
        return BackgroundProof(SAME,"DIRECT_MASKED_GEOMETRY","STRICT" if strict else "RELAXED",
                               m,tuple(tuple(float(x) for x in row) for row in matrix),ids)
    except (ValueError, TypeError, cv2.error, OverflowError):
        return unknown("GEOMETRY_UNAVAILABLE")


class BackgroundCache:
    def __init__(self):
        self.features={}
        self.pairs={}

    def prepare(self,rows,workers,cancel=None):
        """Only feature extraction may run concurrently; publish in source order."""
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import copy_context
        rows=list(rows)
        with ThreadPoolExecutor(max_workers=workers,thread_name_prefix="OTIS-orb") as pool:
            for start in range(0,len(rows),2*workers):
                _check(cancel)
                batch=rows[start:start+2*workers]
                futures=[pool.submit(copy_context().run,extract_background,row) for row in batch]
                for row,future in zip(batch,futures):
                    _check(cancel)
                    self.features[(row.asset.asset_id,family_digest(row),"R3_MASK16")]=future.result()

    def feature(self,row):
        key=(row.asset.asset_id,family_digest(row),"R3_MASK16")
        if key not in self.features:
            self.features[key]=extract_background(row)
        return self.features[key]


def compare_background(left,right,cache,budget,cancel=None):
    _check(cancel)
    first,second=sorted((left,right),key=lambda r:r.asset.asset_id)
    key=(first.asset.asset_id,second.asset.asset_id)
    if key[0]==key[1]:
        return BackgroundProof(reason="SAME_ASSET")
    if key in cache.pairs:
        return cache.pairs[key]
    if not budget.admit(key):
        return BackgroundProof(reason="PAIR_BUDGET",witness_ids=key)
    a,b=cache.feature(first),cache.feature(second)
    if a is None or b is None:
        proof=BackgroundProof(reason="BACKGROUND_FEATURES_MISSING",witness_ids=key)
    elif not budget.geometry(key):
        # Transient membership limit: replacement may use reserved tokens.
        return BackgroundProof(reason="ORB_BUDGET",witness_ids=key)
    else:
        proof=_geometry(a,b)
    _check(cancel)
    cache.pairs[key]=proof
    return proof
