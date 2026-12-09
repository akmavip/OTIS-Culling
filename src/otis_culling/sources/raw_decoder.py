"""Optional local RAW decoding; unsupported/corrupt camera files stay as assets."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from PIL import Image, ImageOps
import numpy as np

from ..domain.contracts import Diagnostic, RGBImage

RAW_EXTENSIONS = frozenset({".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf"})


class RawDecoder:
    def supports(self, path: Path) -> bool:
        return Path(path).suffix.casefold() in RAW_EXTENSIONS

    def decode_preview(
        self, path: Path, max_side: int = 512
    ) -> RGBImage | Diagnostic:
        source = Path(path)
        if not self.supports(source):
            return Diagnostic("RAW_UNSUPPORTED", "Định dạng RAW chưa được hỗ trợ.")
        if max_side < 8:
            return Diagnostic("RAW_DECODE_FAILED", "Kích thước ảnh xem trước không hợp lệ.")
        try:
            import rawpy
        except ImportError:
            return Diagnostic(
                "RAW_UNSUPPORTED",
                "Chưa cài bộ giải mã RAW tương thích trên máy.",
            )
        try:
            with rawpy.imread(str(source)) as raw:
                try:
                    thumb = raw.extract_thumb()
                except rawpy.LibRawNoThumbnailError:
                    thumb = None
                if thumb is not None and thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(BytesIO(thumb.data)) as embedded:
                        image = ImageOps.exif_transpose(embedded).convert("RGB").copy()
                elif thumb is not None and thumb.format == rawpy.ThumbFormat.BITMAP:
                    image = Image.fromarray(thumb.data).convert("RGB")
                else:
                    array = raw.postprocess(
                        use_camera_wb=True, no_auto_bright=True,
                        output_bps=8, output_color=rawpy.ColorSpace.sRGB,
                    )
                    image = Image.fromarray(array).convert("RGB")
            if max(image.size) > max_side:
                image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            rgb = np.ascontiguousarray(np.asarray(image, dtype=np.uint8))
            return RGBImage(
                asset_id=str(source),
                width=int(rgb.shape[1]), height=int(rgb.shape[0]),
                rgb24_bytes=rgb.tobytes(),
            )
        except (OSError, ValueError, RuntimeError, Exception):
            # The file remains tracked and untouched; never synthesize a
            # "successful" RAW preview from random bytes.
            return Diagnostic("RAW_DECODE_FAILED", "Không thể giải mã tệp RAW này.")
