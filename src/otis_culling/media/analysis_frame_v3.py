"""One asset's lazy, compatible upright full JPEG. Never persisted."""
from __future__ import annotations

from PIL import Image

from ..sources.fingerprints import FingerprintCancelled, capture_source_fingerprints
from ..diagnostics import timing


def raster_dimensions(path):
    """Bounded primary frame of a compatible Pillow raster; never full RAW."""
    from ..analysis import RAW_EXTENSIONS
    if path.suffix.lower() in RAW_EXTENSIONS:
        return None
    try:
        with Image.open(path) as im:
            if im.format not in {"JPEG","MPO","PNG","WEBP","BMP","TIFF"}:
                return None
            if im.format!="MPO" and getattr(im,"n_frames",1)!=1:
                return None
            if im.width*im.height>80_000_000:
                return None
            return im.size
    except (OSError,ValueError,RuntimeError,MemoryError,Image.DecompressionBombError):
        return None


class FrameBudget:
    """Shared RGB bytes held by pool workers, independent of decoder slots.

    A single larger frame may proceed alone under the existing dimension
    checks. No worker holds a decoder token while waiting for capacity.
    """
    def __init__(self, ctx, limit):
        self.limit = limit
        self.used = ctx.Value("q", 0)
        self.changed = ctx.Condition()

    def reserve(self, size, cancel):
        with self.changed:
            while self.used.value and self.used.value + size > self.limit:
                if cancel and cancel():
                    raise FingerprintCancelled()
                self.changed.wait(.05)
            self.used.value += size
            timing.mark("FRAME_RESERVED", bytes=size, live_bytes=self.used.value)

    def release(self, size):
        with self.changed:
            self.used.value -= size
            self.changed.notify_all()


class FrameLease:
    def __init__(self,source_key,preview,full_loader,*,should_cancel=None,compatible=False,raw=False,gate=None,budget=None):
        self.path,self.fingerprint=source_key
        self.preview=preview
        self.loader=full_loader
        self.cancel=should_cancel
        self.compatible=compatible
        self.raw=raw
        self.full=None
        self.attempted=False
        self.closed=False
        self.reused=0
        self.budget = budget
        self.reserved = 0
        self.gate=gate  # PR-02 full-res decode token (spike bound)

    def get(self,path):
        if self.closed or path!=self.path or (not self.raw and not self.compatible and path.suffix.lower() not in {".jpg",".jpeg"}):
            return None
        if self.cancel and self.cancel():
            raise FingerprintCancelled()
        if self.attempted:
            if self.full is not None:
                self.reused+=1
            return self.full
        self.attempted=True
        try:
            if self.raw:
                from ..sources.raw_header import raw_dimensions
                size = raw_dimensions(path)
                if size is None:
                    return None
            elif self.compatible:
                size = raster_dimensions(path)
                if size is None:return None
            else:
                with Image.open(path) as im:
                    size = im.size
                    if im.format!="JPEG" or im.width*im.height>80_000_000:
                        return None
            before=capture_source_fingerprints((path,),self.cancel,purpose="full_lease_before").get(str(path))
            if before!=self.fingerprint:
                return None
            if self.budget is not None:
                amount = size[0] * size[1] * 3
                self.budget.reserve(amount, self.cancel)
                self.reserved = amount
            if self.gate is not None:
                while not self.gate.acquire(timeout=0.05):
                    if self.cancel and self.cancel():
                        raise FingerprintCancelled()
            try:
                if self.raw:
                    full=timing.measure_call("V11_RAW_SENSOR_DECODE",self.loader,path)
                else:
                    full=self.loader(path,max_side=0)
            finally:
                if self.gate is not None:
                    self.gate.release()
            if full is None:
                return None
            after=capture_source_fingerprints((path,),self.cancel,purpose="full_lease_after").get(str(path))
            if before!=after:
                return None
            full.setflags(write=False)
            self.full=full
            return self.full
        except (OSError,ValueError,RuntimeError,MemoryError,ImportError,Image.DecompressionBombError):
            return None
        finally:
            if self.full is None:
                self._release()

    def _release(self):
        if self.reserved:
            self.budget.release(self.reserved)
            self.reserved = 0

    def face_source(self,path,preview):
        try:
            if self.raw:
                from ..models.face_detail import validate_raw_source
                full=self.get(path)
                return (validate_raw_source(Image.fromarray(full),preview),True) if full is not None else (None,True)
            if self.compatible:
                size=raster_dimensions(path)
                if size is None:return None,False
                if max(size)<=max(preview.shape[:2]):return None,True
            else:
                with Image.open(path) as im:
                    if im.format!="JPEG":
                        return None,False
                    if im.width*im.height>80_000_000 or max(im.size)<=max(preview.shape[:2]):
                        return None,True
            full=self.get(path)
            # PR-04: an attempted lease that failed must not trigger a
            # second unguarded decode in the caller.
            return (Image.fromarray(full),True) if full is not None else (None,self.attempted)
        except (OSError,ValueError,RuntimeError,MemoryError,Image.DecompressionBombError):
            return None,False

    def close(self):
        if not self.closed:
            timing.mark("R3_FULL_DECODE",attempted=self.attempted,reuse=self.reused,
                        bytes=self.full.nbytes if self.full is not None else 0)
            if self.raw:
                timing.mark("V11_RAW_FRAME_LEASE",attempted=self.attempted,reuse=self.reused,
                            decoded=self.full is not None,bytes=self.full.nbytes if self.full is not None else 0)
            self.full=None
            self._release()
            self.preview=None
            self.closed=True
