"""Image reading, deterministic pHash256 and source-oriented quality metrics.

Stage 0: safe read-only processing and diagnostics. Proprietary ML weights
are not used in this standalone distribution.
"""
from __future__ import annotations

from pathlib import Path
from hashlib import sha1
from io import BytesIO
import os
import numpy as np
import cv2
from PIL import Image, ImageOps

from .core import PhotoAsset
from .sources.exif import inspect_jpeg, upright_size


JPG_EXTENSIONS = frozenset({".jpg", ".jpeg"})
OTHER_IMAGE_EXTENSIONS = frozenset({".png", ".webp", ".bmp", ".tif", ".tiff"})
RAW_EXTENSIONS = frozenset({".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf"})
SIDECAR_EXTENSIONS = frozenset({".xmp"})
SUPPORTED = JPG_EXTENSIONS | OTHER_IMAGE_EXTENSIONS | RAW_EXTENSIONS


class UnsupportedRawPreview(ValueError):
    """RAW could not be previewed; this is not grounds for deleting a photo."""


def _scan_files(root: Path, recursive: bool, diagnostics: list[str] | None):
    """Walk without following links and retain typed directory I/O failures."""
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if recursive:
                                pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            yield Path(entry.path)
                    except OSError as exc:
                        if diagnostics is not None:
                            diagnostics.append("SOURCE_ENTRY_IO:" + type(exc).__name__)
        except OSError as exc:
            if diagnostics is not None:
                diagnostics.append("SOURCE_SCAN_IO:" + type(exc).__name__)


def scan_folder(folder: Path, mode: str = "JPG_PLUS_RAW", *, recursive: bool = True,
                diagnostics: list[str] | None = None) -> list[PhotoAsset]:
    """Group same-directory JPG/RAW/XMP companions into one logical photo.

    This conservative, root-scoped pairing is a documented reconstruction
    fallback: it never merges equal basenames from different folders and
    never mutates source files. RAW_ONLY selects RAW as primary.
    """
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    normalized = str(mode).upper()
    if normalized not in ("JPG_PLUS_RAW", "RAW_ONLY"):
        raise ValueError("SOURCE_MODE_UNSUPPORTED:" + str(mode))
    families: dict[tuple[str, str], list[Path]] = {}
    for path in _scan_files(root, recursive, diagnostics):
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() not in SUPPORTED | SIDECAR_EXTENSIONS:
            continue
        if any(parent.is_symlink() for parent in path.parents if parent != root):
            continue
        if not path.resolve(strict=True).is_relative_to(root):
            continue
        relative_parent = path.parent.relative_to(root).as_posix().casefold()
        key = (relative_parent, path.stem.casefold())
        families.setdefault(key, []).append(path)

    result: list[PhotoAsset] = []
    for family in families.values():
        files = sorted(family, key=lambda p: p.name.casefold())
        jpgs = [p for p in files if p.suffix.lower() in JPG_EXTENSIONS]
        raws = [p for p in files if p.suffix.lower() in RAW_EXTENSIONS]
        sidecars = [p for p in files if p.suffix.lower() in SIDECAR_EXTENSIONS]
        others = [p for p in files if p.suffix.lower() in OTHER_IMAGE_EXTENSIONS]
        chosen: list[tuple[Path, tuple[Path, ...]]] = []
        if normalized == "RAW_ONLY":
            if raws:
                chosen.append((raws[0], tuple(jpgs + sidecars + raws[1:])))
        else:
            if jpgs:
                chosen.append((jpgs[0], tuple(raws + sidecars)))
                chosen.extend((p, ()) for p in jpgs[1:])
            elif raws:
                chosen.append((raws[0], tuple(sidecars + raws[1:])))
            chosen.extend((p, ()) for p in others)
        for primary, companions in chosen:
            relative = primary.relative_to(root).as_posix()
            identity = sha1(
                (str(root).casefold() + "|" + relative.casefold()).encode("utf-8")
            ).hexdigest()
            captured_at = primary.stat().st_mtime
            timestamp_confidence = "FALLBACK_MTIME"
            width = height = 0
            if primary.suffix.lower() not in RAW_EXTENSIONS:
                try:
                    header = inspect_jpeg(primary, captured_at)
                    captured_at = header.captured_at_utc.timestamp()
                    timestamp_confidence = header.timestamp_confidence
                    width, height = upright_size(header.width, header.height, header.orientation)
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    # A damaged/unsupported header is diagnosed by the decoder.
                    # Missing EXIF offset keeps the explicit filesystem fallback.
                    pass
            result.append(
                PhotoAsset(
                    asset_id=identity,
                    path=primary,
                    root=root,
                    relative_path=relative,
                    width=width, height=height, source_dimensions_known=width > 0 and height > 0,
                    captured_at=captured_at, timestamp_confidence=timestamp_confidence,
                    media_type="RAW" if primary.suffix.lower() in RAW_EXTENSIONS
                               else "JPG" if primary.suffix.lower() in JPG_EXTENSIONS
                               else "OTHER",
                    companions=tuple(sorted(companions, key=lambda p: p.name.casefold())),
                )
            )
    return sorted(result, key=lambda asset: asset.relative_path.casefold())


def _decode_raw_preview(path: Path) -> Image.Image:
    """Use local rawpy if installed. Prefer embedded JPEG preview when present."""
    try:
        import rawpy
    except ImportError as exc:
        raise UnsupportedRawPreview("RAW_DECODER_NOT_INSTALLED") from exc
    try:
        with rawpy.imread(str(path)) as raw:
            try:
                thumb = raw.extract_thumb()
            except rawpy.LibRawNoThumbnailError:
                thumb = None
            if thumb is not None:
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(BytesIO(thumb.data)) as embedded:
                        # exif_transpose already returns a detached image;
                        # convert/copy only when the mode actually changes.
                        image = ImageOps.exif_transpose(embedded)
                        return image if image.mode == "RGB" else image.convert("RGB")
                if thumb.format == rawpy.ThumbFormat.BITMAP:
                    return Image.fromarray(thumb.data).convert("RGB")
            return Image.fromarray(
                raw.postprocess(use_camera_wb=True, no_auto_bright=True,
                                output_bps=8, output_color=rawpy.ColorSpace.sRGB)
            ).convert("RGB")
    except Exception as exc:
        raise UnsupportedRawPreview(f"RAW_PREVIEW_UNAVAILABLE:{type(exc).__name__}") from exc


def load_raw_sensor_rgb(path: Path) -> np.ndarray | None:
    """Upright sensor RGB using the same flags as legacy detail/hand fallback."""
    import rawpy
    with rawpy.imread(str(path)) as raw:
        if raw.sizes.width * raw.sizes.height > 80_000_000:
            return None
        return np.ascontiguousarray(raw.postprocess(use_camera_wb=True,no_auto_bright=True,
                                                    output_bps=8,output_color=rawpy.ColorSpace.sRGB))


def load_rgb(path: Path, max_side: int = 1600) -> np.ndarray:
    """Return EXIF-upright contiguous RGB uint8; never writes source."""
    source = Path(path)
    is_raw = source.suffix.lower() in RAW_EXTENSIONS
    from .diagnostics import timing as _timing
    _timing.perf_count("decode_calls", kind="raw_preview" if is_raw else "raster",
                       frame="full" if max_side == 0 else "preview")
    with (_decode_raw_preview(source) if is_raw else Image.open(source)) as image:
        if not is_raw:
            # Decode before resizing, preserving the original upright Lanczos input.
            ImageOps.exif_transpose(image, in_place=True)
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        if max_side > 0 and max(rgb.size) > max_side:
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        return np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))


def grayscale_900(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb)
    if arr.ndim == 3 and arr.shape[2] == 3:
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    elif arr.ndim == 2:
        gray = arr
    else:
        raise ValueError(f"Expected RGB HxWx3 or gray HxW, got {arr.shape}")
    height, width = gray.shape
    longest = max(height, width)
    if longest > 900:
        factor = 900.0 / longest
        gray = cv2.resize(
            gray,
            (max(1, round(width * factor)), max(1, round(height * factor))),
            interpolation=cv2.INTER_AREA,
        )
    return gray


def compute_phash256(rgb: np.ndarray, gray: np.ndarray | None = None) -> bytes:
    """Source-derived 64x64 DCT/16x16 pHash, 256 bits, little bitorder.

    ``gray`` may carry a precomputed grayscale_900(rgb) (PR-04 shared
    preprocessing); it must be exactly that array, never a different
    resize/interpolation.
    """
    if gray is None:
        gray = grayscale_900(rgb)
    small = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
    components = cv2.dct(small)[:16, :16].reshape(-1)
    median = float(np.median(components[1:]))
    bits = np.asarray(components > median, dtype=np.uint8)
    result = np.packbits(bits, bitorder="little").tobytes()
    assert len(result) == 32
    return result


def hamming_distance256(a: bytes, b: bytes) -> int:
    if len(a) != 32 or len(b) != 32:
        raise ValueError("PHASH256_LENGTH_MISMATCH")
    return sum((x ^ y).bit_count() for x, y in zip(a, b))


def global_sharpness(rgb: np.ndarray, gray: np.ndarray | None = None) -> float:
    if gray is None:
        gray = grayscale_900(rgb)
    if gray.size == 0:
        raise ValueError("EMPTY_IMAGE")
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def normalized_face_blur(net_o: float | None, sd16: float | None, face_width: int) -> float | None:
    """Source-derived chuan_mo_tu_so, applies only to reasonably sized detected faces."""
    if net_o is None or sd16 is None or face_width < 55:
        return None
    return float(net_o) / max(float(sd16) ** 2, 1e-9) * (float(face_width) / 100.0) ** 1.5


def blur_threshold(sensitivity: int) -> float | None:
    if sensitivity <= 0:
        return None
    anchors = ((33, 0.045), (67, 0.0516), (100, 0.059))
    if sensitivity <= 33:
        return anchors[0][1]
    for (lo, a), (hi, b) in zip(anchors, anchors[1:]):
        if sensitivity <= hi:
            return a + (b - a) * (sensitivity - lo) / (hi - lo)
    return anchors[-1][1]
