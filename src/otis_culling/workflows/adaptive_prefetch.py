"""R3 cold streaming: ordered, byte-accounted read-only CPU preparation.

Coordinator alone consumes, classifies, and writes. Unknown resources or source
dimensions select serial fallback, never a RAM/CPU startup rejection.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextvars import copy_context
from dataclasses import dataclass
from threading import Event
from time import monotonic

from ..sources.fingerprints import FingerprintCancelled, capture_source_fingerprints

MIB=1024*1024
GIB=1024*MIB


@dataclass(frozen=True)
class HardwareBudget:
    total_bytes: int
    available_bytes: int
    physical_cores: int | None
    logical_cores: int | None


@dataclass(frozen=True)
class WorkerPlan:
    workers: int
    bytes_budget: int
    reservation_per_item: int
    reason: str


@dataclass(frozen=True)
class PreparedInput:
    asset_id: str
    family_fingerprints: dict
    preview_RGB: object
    dimensions: tuple
    reservation: int


@dataclass(frozen=True)
class RunStrategy:
    auto: bool = False
    compatible_media: bool = False
    parallel_analysis: bool = False
    # PR-02: cross-process token gates created by the pool for its lanes.
    # full_res_gate enforces the planner's k concurrent spike assumption
    # around full-resolution decode; io_gate bounds concurrent full-file
    # hash reads. None on serial/prefetch paths (already bounded there).
    full_res_gate: object = None
    frame_budget: object = None
    io_gate: object = None


def hardware_budget():
    try:
        import psutil
        try:
            m=psutil.virtual_memory()
            return HardwareBudget(m.total,m.available,psutil.cpu_count(logical=False),
                                  psutil.cpu_count(logical=True))
        except psutil.Error:
            return None
    except (ImportError,OSError,RuntimeError,ValueError):
        return None


def choose_worker_plan(hw,width,height,source_mode=None):
    if (hw is None or type(width) is not int or type(height) is not int
            or min(width,height)<=0 or not 0<hw.available_bytes<=hw.total_bytes):
        return WorkerPlan(1,0,0,"UNKNOWN_RESOURCES_OR_DIMENSIONS")
    c=max(1,hw.physical_cores or (hw.logical_cores or 2)//2 or 1)
    reserve=max(2*GIB,hw.total_bytes//5)
    budget=max(0,min(hw.total_bytes//4,hw.available_bytes-reserve))
    weight=128*MIB+12*width*height
    workers=max(1,min(8,max(1,c//2),budget//weight))
    return WorkerPlan(workers,budget,weight,"AUTO" if budget>=weight else "SERIAL_MEMORY")


def jpeg_dimensions(asset):
    from PIL import Image
    if asset.media_type!="JPG" or asset.path.suffix.lower() not in {".jpg",".jpeg"}:
        return None
    try:
        with Image.open(asset.path) as image:
            if image.format!="JPEG" or image.width*image.height>80_000_000:
                return None
            return image.size
    except (OSError,ValueError,Image.DecompressionBombError):
        return None


_dimension_memo = {}
_DIMENSION_MEMO_MAX = 4096


def clear_dimension_memo():
    _dimension_memo.clear()


def media_dimensions(asset):
    """Header dimensions, memoized by file identity (PR-02).

    Lane admission re-evaluates pending assets repeatedly; re-opening every
    header each time is pure overhead. The memo key carries size+mtime_ns
    from stat, so a changed file is re-read. Scheduling only: dimensions
    never substitute for SHA/measurement.
    """
    from pathlib import Path
    path = Path(asset.path)
    try:
        info = path.stat()
        key = (str(path), info.st_size, info.st_mtime_ns, asset.media_type)
    except OSError:
        key = None
    if key is not None and key in _dimension_memo:
        return _dimension_memo[key]
    from ..media.analysis_frame_v3 import raster_dimensions
    if asset.media_type == "RAW":
        from ..sources.raw_header import raw_dimensions
        size = raw_dimensions(path)
    else:
        size = raster_dimensions(path)
    if key is not None:
        if len(_dimension_memo) >= _DIMENSION_MEMO_MAX:
            _dimension_memo.clear()
        _dimension_memo[key] = size
    return size


def prepare_input(asset,dimensions,reservation,cancel,*,compatible=False):
    from ..analysis import load_rgb
    family=(asset.path,*asset.companions)
    try:
        before=capture_source_fingerprints(family,cancel,purpose="prefetch_before")
        if (media_dimensions(asset) if compatible else jpeg_dimensions(asset))!=dimensions:
            return None
        rgb=load_rgb(asset.path)
        after=capture_source_fingerprints(family,cancel,purpose="prefetch_after")
        if before!=after:
            return None
        rgb.setflags(write=False)
        return PreparedInput(asset.asset_id,before,rgb,dimensions,reservation)
    except (OSError,ValueError,RuntimeError,MemoryError):
        return None


class OrderedPrefetch:
    """Caller submits in canonical order; byte reservations span ready/consume."""
    def __init__(self,plan,cancel=None,*,loader=prepare_input,resources=hardware_budget):
        self.plan=plan
        self.cancel=cancel or (lambda:False)
        self.loader=loader
        self.resources=resources
        self.stop=Event()
        self.executor=ThreadPoolExecutor(max_workers=plan.workers,thread_name_prefix="OTIS-prep")
        self.pending={}
        self.reserved=0
        self.peak_reserved=0
        self.limit=plan.workers
        self.safe_samples=0
        self.last_sample=monotonic()
        self.current_budget=plan.bytes_budget
        self.processed=0
        self.waiting=False
        self.closed=False

    def _cancelled(self):
        return self.stop.is_set() or self.cancel()

    def _check(self):
        if self._cancelled():
            raise FingerprintCancelled()

    def _sample(self,dimensions):
        now=monotonic()
        if self.processed<32 or now-self.last_sample<2:
            return self.current_budget
        self.processed=0
        self.last_sample=now
        hw=self.resources()
        p=choose_worker_plan(hw,*dimensions)
        if p.workers<self.limit or p.bytes_budget<self.reserved:
            self.limit=min(self.limit,p.workers)
            self.safe_samples=0
        else:
            try:
                import psutil
                try:
                    headroom=psutil.cpu_percent(interval=None)<75
                except psutil.Error:
                    headroom=False
            except (ImportError,OSError,RuntimeError,ValueError):
                headroom=False
            self.safe_samples=self.safe_samples+1 if self.waiting and headroom else 0
            if self.safe_samples>=3:
                self.limit=min(self.plan.workers,self.limit+1)
                self.safe_samples=0
        self.waiting=False
        self.current_budget=min(self.plan.bytes_budget,p.bytes_budget)
        from ..diagnostics import timing
        timing.mark("RESOURCE_SAMPLE",total_bytes=hw.total_bytes if hw else None,
                    available_bytes=hw.available_bytes if hw else None,workers=self.limit,
                    queue_depth=len(self.pending),reserved_bytes=self.reserved,
                    budget_bytes=self.current_budget)
        return self.current_budget

    def submit(self,seq,asset,dimensions):
        self._check()
        if self.closed or seq in self.pending or not dimensions:
            return False
        weight=128*MIB+12*dimensions[0]*dimensions[1]
        budget=self._sample(dimensions)
        if len(self.pending)>=2*self.limit or self.reserved+weight>budget:
            return False
        # Check pressure before each admission too; existing jobs are never killed.
        live=self.resources()
        current=choose_worker_plan(live,*dimensions)
        if current.workers<self.limit:
            self.limit=current.workers
            self.safe_samples=0
        if (self.reserved+weight>current.bytes_budget
                or (self.limit<self.plan.workers and len(self.pending)>=self.limit)):
            return False
        self.reserved+=weight
        self.peak_reserved=max(self.peak_reserved,self.reserved)
        try:
            future=self.executor.submit(copy_context().run,self.loader,asset,dimensions,weight,self._cancelled)
        except RuntimeError:
            self.reserved-=weight
            return False
        self.pending[seq]=(future,weight)
        return True

    def take(self,seq):
        item=self.pending.get(seq)
        if item is None:
            return None
        future,_=item
        while True:
            self._check()
            try:
                return future.result(timeout=.05)
            except TimeoutError:
                self.waiting=True
            except FingerprintCancelled:
                raise
            except Exception:
                return None

    def release(self,seq):
        item=self.pending.pop(seq,None)
        if item is not None:
            self.reserved-=item[1]
        self.processed+=1

    def close(self):
        if self.closed:
            return
        self.closed=True
        self.stop.set()
        for future,_ in self.pending.values():
            future.cancel()
        self.executor.shutdown(wait=True,cancel_futures=True)
        self.pending.clear()
        self.reserved=0


def ordered_prepared(assets,eligible,cancel,*,strategy=None,resources=hardware_budget):
    """No reorder on fallback; queue only original initial stable JPEG primaries."""
    assets=list(assets)
    compatible=bool(strategy and strategy.compatible_media)
    dimensions_for=media_dimensions if compatible else jpeg_dimensions
    first=next((size for a in assets if eligible(a) and (size:=dimensions_for(a))),None) if strategy and strategy.auto else None
    plan=choose_worker_plan(resources(),*(first or (0,0))) if strategy and strategy.auto else None
    from ..diagnostics import timing
    if plan is not None:
        timing.mark("PREFETCH_PLAN",workers=plan.workers,budget_bytes=plan.bytes_budget,
                    reservation_per_item=plan.reservation_per_item,dimensions=first,reason=plan.reason)
    if not plan or plan.bytes_budget<plan.reservation_per_item or not plan.reservation_per_item:
        for asset in assets:
            yield asset,None
        return
    from functools import partial
    loader=partial(prepare_input,compatible=True) if compatible else prepare_input
    pool=OrderedPrefetch(plan,cancel,loader=loader,resources=resources)
    cursor=0
    try:
        for i,asset in enumerate(assets):
            # Queue lookahead, but never bypass the original coordinator order.
            while cursor<len(assets) and cursor<i+2*pool.limit:
                candidate=assets[cursor]
                dimensions=dimensions_for(candidate) if eligible(candidate) else None
                if dimensions is not None and not pool.submit(cursor,candidate,dimensions):
                    if cursor==i:
                        cursor+=1
                    break
                cursor+=1
            prepared=pool.take(i)
            try:
                yield asset,prepared
            finally:
                prepared=None
                pool.release(i)
            cursor=max(cursor,i+1)
    finally:
        pool.close()
        timing.mark("PREFETCH_END",peak_reserved_bytes=pool.peak_reserved,
                    workers=pool.limit,queue_depth=len(pool.pending),reserved_bytes=pool.reserved)
