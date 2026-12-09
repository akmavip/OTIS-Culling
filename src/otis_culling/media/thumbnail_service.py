"""Source-aware display thumbnails shared by RAW, JPG and analysis."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter

from PIL import Image, ImageCms, ImageOps

from ..analysis import RAW_EXTENSIONS, UnsupportedRawPreview
from ..sources.fingerprints import (
    FingerprintCancelled, capture_source_fingerprints, preview_metadata_matches,
)
from .thumbnail_cache import CacheKey, ThumbnailCache, legacy_thumbnail_root

_PREVIEW_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError, UnsupportedRawPreview)


@lru_cache(maxsize=2)
def _shared_cache(legacy_root: Path) -> ThumbnailCache:
    return ThumbnailCache(legacy_root / "v11.2", legacy_root=legacy_root)


@dataclass(frozen=True)
class ThumbnailResult:
    key: CacheKey | None
    png: bytes | None
    cache_hit: bool
    diagnostic: str | None = None


def _source_key(asset, fingerprint, size, version):
    return CacheKey(
        str(asset.asset_id), str(Path(asset.path).absolute()),
        fingerprint["size_bytes"], fingerprint["mtime_ns"], size,
        decoder_version=version,
    )


def _verified_key(asset, fingerprint, size, version):
    return _source_key(asset, fingerprint, size, f"{version}:{fingerprint['sha256']}")


def _encode(image, size):
    output = BytesIO()
    if size == 1600:
        image.save(output, format="PNG", compress_level=3)
    else:
        image.save(output, format="PNG")
    return output.getvalue()


def _decode_raster(image, size, scaled_decode, icc):
    if scaled_decode:
        scale = size / max(image.size)
        image.draft(image.mode, tuple(max(1, round(v * scale)) for v in image.size))
    decoded_pixels = image.width * image.height
    image = ImageOps.exif_transpose(image)
    if icc:
        try:
            origin = ImageCms.ImageCmsProfile(BytesIO(icc))
            target = ImageCms.createProfile("sRGB")
            image = ImageCms.profileToProfile(image, origin, target, outputMode="RGB")
        except (OSError, ValueError):
            image = image.convert("RGB")
    else:
        image = image.convert("RGB")
    image.thumbnail((size, size), Image.Resampling.LANCZOS)
    return _encode(image, size), decoded_pixels


def _decode_display(source, size):
    if source.suffix.lower() in RAW_EXTENSIONS:
        from ..analysis import load_rgb

        frame = load_rgb(source, max_side=size)
        with Image.fromarray(frame, "RGB") as image:
            return _encode(image, size), image.width * image.height
    with Image.open(source) as image:
        scaled = image.format in ("JPEG", "MPO") and max(image.size) > size
        return _decode_raster(image, size, scaled, image.info.get("icc_profile") or b"")


def _unavailable(key, exc):
    detail = (str(exc) if isinstance(exc, UnsupportedRawPreview)
              else "THUMBNAIL_UNAVAILABLE:" + type(exc).__name__)
    return ThumbnailResult(key, None, False, detail)


def _cancelled(cancel):
    return cancel is not None and cancel.is_cancelled()


def _mark_decode(started, pixels, png):
    from ..diagnostics import timing

    timing.mark("THUMBNAIL_DECODE", elapsed_ms=(perf_counter() - started) * 1000,
                decoded_pixels=pixels, output_bytes=len(png))


class ThumbnailService:
    SIZES = (256, 400, 512, 1600)

    def __init__(self, cache: ThumbnailCache | None = None):
        self.cache = cache if cache is not None else _shared_cache(legacy_thumbnail_root())

    @staticmethod
    def _analysis_key(asset, fingerprint, direct):
        version = "analysis-direct-450-v1" if direct else "analysis-from-1600-v1"
        return _verified_key(asset, fingerprint, 450, version)

    def get_analysis(self, asset, fingerprint, *, direct=False):
        return self.cache.get(self._analysis_key(asset, fingerprint, direct))

    def save_analysis(self, asset, fingerprint, png, *, direct=False):
        # Only call with exact pixels from the matching analysis pipeline
        # and after the engine has verified their primary SHA-256.
        self.cache.put(self._analysis_key(asset, fingerprint, direct), png)

    def get_verified(self, record, size=256, *, cancel=None) -> ThumbnailResult:
        """Verify bytes for the saved family. Run entirely on a worker."""
        if size not in self.SIZES:
            return ThumbnailResult(None, None, False, "INVALID_THUMBNAIL_SIZE")
        asset = record.asset
        paths = (asset.path, *asset.companions)
        saved = record.source_fingerprints
        stale = ThumbnailResult(None, None, False, "SOURCE_STALE")
        if _cancelled(cancel):
            raise FingerprintCancelled()
        if not preview_metadata_matches(paths, saved):
            return stale
        fingerprint = saved[str(asset.path)]
        key = _verified_key(asset, fingerprint, size, "verified-display-v11.2")
        # Read immutable cached bytes first. With no source decode between
        # authentication and publication, a hit needs only one full family hash.
        png = None
        if size <= 450:
            analysis_key = self._analysis_key(asset, fingerprint, direct=False)
            png = self.cache.get(analysis_key)
            if png is not None:
                key = analysis_key
        if png is None:
            png = self.cache.get(key)
        should_cancel = cancel.is_cancelled if cancel is not None else None
        try:
            if capture_source_fingerprints(paths, should_cancel) != saved:
                return stale
        except OSError:
            return stale
        if _cancelled(cancel):
            raise FingerprintCancelled()
        if png is not None:
            return ThumbnailResult(key, png, True)
        started = perf_counter()
        try:
            png, pixels = _decode_display(Path(asset.path), size)
        except _PREVIEW_ERRORS as exc:
            failure = _unavailable(key, exc)
        else:
            failure = None
        try:
            if capture_source_fingerprints(paths, should_cancel) != saved:
                return stale
        except OSError:
            return stale
        if _cancelled(cancel):
            raise FingerprintCancelled()
        if failure is not None:
            return failure
        if not self.cache.put(key, png, cancel=cancel):
            raise FingerprintCancelled()
        _mark_decode(started, pixels, png)
        return ThumbnailResult(key, png, False)

    def get(self, asset, size: int = 256, decoder_version: str = "cm04-v1",
            cancel=None) -> ThumbnailResult:
        if size not in self.SIZES:
            return ThumbnailResult(None, None, False, "INVALID_THUMBNAIL_SIZE")
        if _cancelled(cancel):
            return ThumbnailResult(None, None, False, "CANCELLED")
        source = Path(getattr(asset, "source_path", getattr(asset, "path", "")))
        key = None
        started = perf_counter()
        try:
            stat = source.stat()
            if source.suffix.lower() in RAW_EXTENSIONS:
                key = _source_key(asset, {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns},
                                  size, f"{decoder_version}:raw-display-v11.2")
                cached = self.cache.get(key)
                if cached is not None:
                    return ThumbnailResult(key, cached, True)
                png, pixels = _decode_display(source, size)
            else:
                with Image.open(source) as image:
                    orientation = int(image.getexif().get(274, 1))
                    icc = image.info.get("icc_profile") or b""
                    scaled = image.format in ("JPEG", "MPO") and max(image.size) > size
                    version = "preview-decode-v3" if scaled and image.format == "MPO" else "preview-decode-v2"
                    key = CacheKey(
                        str(asset.asset_id), str(source.resolve()), stat.st_size, stat.st_mtime_ns,
                        size, orientation, sha256(icc).hexdigest() if icc else "",
                        f"{decoder_version}:{version}",
                    )
                    cached = self.cache.get(key, legacy=True)
                    if cached is not None:
                        return ThumbnailResult(key, cached, True)
                    if _cancelled(cancel):
                        return ThumbnailResult(key, None, False, "CANCELLED")
                    png, pixels = _decode_raster(image, size, scaled, icc)
            after = source.stat()
            if (after.st_size, after.st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
                return ThumbnailResult(key, None, False, "SOURCE_CHANGED_DURING_DECODE")
            if not self.cache.put(key, png, cancel=cancel):
                return ThumbnailResult(key, None, False, "CANCELLED")
            _mark_decode(started, pixels, png)
            return ThumbnailResult(key, png, False)
        except _PREVIEW_ERRORS as exc:
            return _unavailable(key, exc)
