"""Read one source once for the small number of faces needing finer detail."""
from __future__ import annotations

from math import dist
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from ..analysis import RAW_EXTENSIONS
from .face_observations import classify_face_observations


def _source(path, preview):
    if Path(path).suffix.lower() in RAW_EXTENSIONS:
        import rawpy
        with rawpy.imread(str(path)) as raw:
            if raw.sizes.width * raw.sizes.height > 80_000_000:
                return None
            # Embedded preview may be too small. Decode the sensor image once.
            image = Image.fromarray(raw.postprocess(use_camera_wb=True, no_auto_bright=True,
                                                    output_bps=8, output_color=rawpy.ColorSpace.sRGB))
        return validate_raw_source(image, preview)
    with Image.open(path) as image:
        if image.width * image.height > 80_000_000 or max(image.size) <= max(preview.shape[:2]):
            return None
        return ImageOps.exif_transpose(image).convert("RGB")


def validate_raw_source(image, preview):
    # Same geometry/correlation gate as the original RAW face-detail route.
    if abs(image.width / image.height - preview.shape[1] / preview.shape[0]) > .025:
        image.close()
        return None
    a = np.asarray(image.convert("L").resize((32, 32)), dtype=float).ravel()
    b = np.asarray(Image.fromarray(preview).convert("L").resize((32, 32)), dtype=float).ravel()
    if min(a.std(), b.std()) < 4 or np.corrcoef(a, b)[0, 1] < .94:
        image.close()
        return None
    return image


def _global_box(box, crop, size):
    if not box:
        return None
    x, y, w, h = box
    left, top, right, bottom = crop
    width, height = size
    return [(left + x * (right - left)) / width, (top + y * (bottom - top)) / height,
            w * (right - left) / width, h * (bottom - top) / height]


def refine_face_detail(details, source_path, rgb, analyzer, settings, should_cancel=None, *, frame_lease=None):
    faces = details.get("face_observations", [])
    needs = [f for f in faces if f.get("face_region") and (f.get("measurement") == "DETECTION_ONLY"
             or f.get("facial_measurement_version") == 3 and
             (f.get("face_width_px", 0) < 80 or "UNCERTAIN" in f.get("visibility", {}).values()))]
    if not needs:
        return
    try:
        source,handled = frame_lease.face_source(source_path,rgb) if frame_lease is not None else (None,False)
        if not handled:
            source = _source(source_path, rgb)
    except (ImportError, OSError, ValueError, RuntimeError, Image.DecompressionBombError):
        source = None
    if source is None:
        return
    try:
        # Prefer faces closest to the readability boundary; cap extra inference per photo.
        for face in sorted(needs, key=lambda f: abs(f.get("face_width_px", 0) - 65))[:6]:
            if should_cancel and should_cancel():
                return
            x, y, w, h = face["face_region"]
            W, H = source.size
            if w * W < 42 or h * H < 42:
                continue
            box = (max(0, int((x - .40*w)*W)), max(0, int((y - .40*h)*H)),
                   min(W, int((x + 1.40*w)*W)), min(H, int((y + 1.40*h)*H)))
            tile = source.crop(box)
            tile.thumbnail((512, 512), Image.Resampling.LANCZOS)
            result = analyzer.analyze(np.ascontiguousarray(tile))
            found = [f for f in result.get("face_observations", [])
                     if f.get("validity") == "VALID" and f.get("face_region")]
            if not found:
                continue
            target = (x + .5 * w, y + .5 * h)
            boxes = [_global_box(f["face_region"], box, source.size) for f in found]
            k = min(range(len(found)), key=lambda n: dist(target, (boxes[n][0] + .5 * boxes[n][2],
                                                                  boxes[n][1] + .5 * boxes[n][3])))
            item, b = dict(found[k]), boxes[k]
            if (not .65*w <= b[2] <= 1.5*w or not .65*h <= b[3] <= 1.5*h
                    or dist((x + .5*w, y + .5*h), (b[0] + .5*b[2], b[1] + .5*b[3])) > .25 * min(w,h)):
                continue
            for key in ("region_boxes", "eye_regions"):
                item[key] = {k: _global_box(v, box, source.size) for k,v in item.get(key, {}).items()}
            item.update(face_id=face["face_id"], face_region=b, measurement="SOURCE_CROP",
                        significance=face.get("significance", "SUBJECT"))
            face.clear()
            face.update(item)
            for key in ("model_sha256", "preprocess_version", "blink_model_sha256", "blink_preprocess_version"):
                if result.get(key):
                    details[key] = result[key]
        details.update(classify_face_observations(faces, settings))
        details["face_regions"] = [f["face_region"] for f in faces if f.get("face_region")]
    finally:
        source.close()
