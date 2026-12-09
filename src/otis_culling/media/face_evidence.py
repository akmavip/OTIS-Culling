"""CM08: measured upright normalized face bounding box to displayed image ROI."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Sequence


@dataclass(frozen=True)
class FaceRegion:
    asset_id: str
    face_id: str
    upright_rect: tuple[float,float,float,float]


def measure_upright_roi(
    points: Sequence[tuple[float, float]], *, image_size: tuple[int, int]
) -> tuple[float, float, float, float] | None:
    """Bound observed landmarks inside the upright image without extrapolation."""
    width, height = image_size
    if width <= 0 or height <= 0 or len(points) < 2:
        return None
    if any(not isfinite(x) or not isfinite(y) for x, y in points):
        return None
    xs, ys = zip(*points)
    left, right = min(xs) / width, max(xs) / width
    top, bottom = min(ys) / height, max(ys) / height
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        return None
    return left, top, right - left, bottom - top


def project_roi(region:FaceRegion|None,*,display_size:tuple[int,int],
                offset:tuple[float,float]=(0,0))->tuple[float,float,float,float]|None:
    if region is None:
        return None
    rect=region.upright_rect
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    if not all(type(value) in (int, float) and isfinite(value) for value in rect):
        return None
    x,y,w,h=rect
    if x<0 or y<0 or w<=0 or h<=0 or x+w>1 or y+h>1:
        return None
    width,height=display_size
    if width<=0 or height<=0:
        return None
    return (offset[0]+x*width,offset[1]+y*height,w*width,h*height)
