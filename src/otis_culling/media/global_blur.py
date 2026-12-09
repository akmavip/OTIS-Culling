"""Abstaining global blur warning with threshold-independent cached metrics."""
from __future__ import annotations

from dataclasses import dataclass, replace
import cv2
import numpy as np

@dataclass(frozen=True)
class GlobalBlurObservation:
    status: str
    laplacian_variance: float | None
    gray_std: float | None
    planar_residual_std: float | None
    local_structure_std: float | None
    issue_code: str | None = None
    auto_reject: bool = False
    algorithm_version: str = "global-blur-review-heuristic-v2-unvalidated"

def classify_global_blur(
    measured: GlobalBlurObservation, blur_sensitivity: int
) -> GlobalBlurObservation:
    if not 0 <= int(blur_sensitivity) <= 100:
        raise ValueError("GLOBAL_BLUR_SENSITIVITY_OUT_OF_RANGE")
    clean=replace(measured,status="UNKNOWN",issue_code=None,auto_reject=False)
    if blur_sensitivity==0:
        return replace(clean,status="DISABLED")
    values=(measured.laplacian_variance,measured.gray_std)
    if any(v is None or not np.isfinite(v) for v in values):
        return clean
    if measured.gray_std < 10.0:
        return clean
    if measured.laplacian_variance >= 2.0+0.18*blur_sensitivity:
        return replace(clean,status="OK")
    structure=(measured.planar_residual_std,measured.local_structure_std)
    if any(v is None or not np.isfinite(v) for v in structure):
        return clean
    if measured.planar_residual_std < 4.0 or measured.local_structure_std < 2.0:
        return clean
    return replace(clean,status="SUSPECTED",issue_code="BLUR_SUSPECTED_GLOBAL")

def measure_global_blur(
    rgb: np.ndarray, blur_sensitivity: int = 67
) -> GlobalBlurObservation:
    image=np.asarray(rgb)
    if not (image.ndim==3 and image.shape[2]==3
            and image.dtype==np.uint8 and image.size):
        raise ValueError("INVALID_RGB_FRAME")
    if not 0 <= int(blur_sensitivity) <= 100:
        raise ValueError("GLOBAL_BLUR_SENSITIVITY_OUT_OF_RANGE")
    height,width=image.shape[:2]
    measured=GlobalBlurObservation("UNKNOWN",None,None,None,None)
    if min(height,width)<128:
        return classify_global_blur(measured,blur_sensitivity)
    gray=cv2.cvtColor(image,cv2.COLOR_RGB2GRAY)
    if max(height,width)>900:
        ratio=900/max(height,width)
        gray=cv2.resize(gray,(max(1,round(width*ratio)),max(1,round(height*ratio))),
                        interpolation=cv2.INTER_AREA)
    gray=gray.astype(np.float32)
    std=float(gray.std())
    lap_var=float(cv2.Laplacian(gray,cv2.CV_32F).var())
    planar_residual=local_structure=None
    # Measure everything needed by any supported threshold even when disabled.
    # Values above the maximum threshold never need the more costly texture fit.
    if std>=10.0 and lap_var<20.0:
        xs=np.linspace(-1.0,1.0,gray.shape[1],dtype=np.float32)
        ys=np.linspace(-1.0,1.0,gray.shape[0],dtype=np.float32)
        demean=gray-float(gray.mean())
        ax=float((demean.mean(axis=0)*xs).sum()/max((xs*xs).sum(),1e-12))
        ay=float((demean.mean(axis=1)*ys).sum()/max((ys*ys).sum(),1e-12))
        fitted=gray.mean()+ax*xs[None,:]+ay*ys[:,None]
        planar_residual=float(np.std(gray-fitted))
        local_blur=cv2.GaussianBlur(gray,(0,0),sigmaX=16)
        local_structure=float(np.std(gray-local_blur))
    measured=GlobalBlurObservation("MEASURED",lap_var,std,planar_residual,local_structure)
    return classify_global_blur(measured,blur_sensitivity)
