"""Opt-in timing marks. Set OTIS_CULLING_TIMING_LOG to a file path to record them."""
import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock

_run_path = ContextVar("otis_timing_path", default=None)
_shoot_trace = ContextVar("otis_shoot_trace", default=None)
_fields = ContextVar("otis_timing_fields", default=None)
_capture = ContextVar("otis_timing_capture", default=None)
_perf = ContextVar("otis_perf_counters", default=None)


class PerfCounters:
    """Run-local aggregate counters (PR-00). Counts only; never paths/content.

    Keys are ``name|dim=value,...`` with dimensions sorted, so a summary is
    one flat JSON-able mapping. Thread-safe: probe threads and the
    coordinator may count into the same run.
    """

    def __init__(self):
        self._lock = Lock()
        self._counts = {}

    def add(self, name, amount=1, **dims):
        key = name
        if dims:
            key += "|" + ",".join(f"{k}={dims[k]}" for k in sorted(dims))
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + amount

    def snapshot(self):
        with self._lock:
            return dict(sorted(self._counts.items()))


def current_perf_counters():
    return _perf.get()


@contextmanager
def perf_run():
    """Enable perf counters for this context; reentrant (nested reuses)."""
    existing = _perf.get()
    if existing is not None:
        yield existing
        return
    counters = PerfCounters()
    token = _perf.set(counters)
    try:
        yield counters
    finally:
        _perf.reset(token)


def perf_count(name, amount=1, **dims):
    """Count one perf fact. No-op when counters are off.

    Inside a worker ``capture_events()`` scope the count rides back to the
    coordinator as a PERF_COUNT event instead of being lost in the lane.
    Dimensions must be plain scalars (purpose, reason, ...), never paths.
    """
    counters = _perf.get()
    if counters is not None:
        counters.add(name, amount, **dims)
        return
    captured = _capture.get()
    if captured is not None and len(captured) < 2048:
        captured.append(("PERF_COUNT", {"name": name, "amount": amount, **dims}))

@contextmanager
def capture_events():
    events=[]
    token=_capture.set(events)
    try:yield events
    finally:_capture.reset(token)

def capture_enabled():
    return _capture.get() is not None


@contextmanager
def scoped_fields(**fields):
    token=_fields.set({**(_fields.get() or {}),**fields})
    try:
        yield
    finally:
        _fields.reset(token)


def correlation():
    fields=dict(_fields.get() or {})
    trace=_shoot_trace.get()
    if trace is not None:
        fields.update(trace_id=trace.trace_id,generation=trace.generation)
    return fields if fields.get("trace_id") else {}



@contextmanager
def run_shoot_trace(trace):
    token=_shoot_trace.set(trace)
    try:
        yield
    finally:
        _shoot_trace.reset(token)


def current_shoot_trace():
    return _shoot_trace.get()

@contextmanager
def run_log(path):
    token = _run_path.set(path)
    try:
        yield
    finally:
        _run_path.reset(token)

def current_log_path():
    return _run_path.get()

def measure_call(stage, fn, *args, **kwargs):
    if not (_run_path.get() or os.environ.get("OTIS_CULLING_TIMING_LOG") or capture_enabled()):
        return fn(*args, **kwargs)
    start=time.perf_counter()
    try:
        return fn(*args, **kwargs)
    finally:
        mark(stage, elapsed_ms=round((time.perf_counter()-start)*1000,3))

def timed(stage):
    def decorate(fn):
        @wraps(fn)
        def call(*args, **kwargs):
            return measure_call(stage, fn, *args, **kwargs)
        return call
    return decorate


def mark(event, **values):
    captured=_capture.get()
    if captured is not None:
        if len(captured)<2048 or event=="ASSET_DONE":
            # PR-00: perf summary fields join the whitelist; paths and asset
            # IDs still never cross from a lane into the coordinator log.
            allowed={"elapsed_ms","provider","origin","status","analysis_pass","hit","attempted","reuse",
                     "decoded","bytes","live_bytes","source_dimensions_known","source_width","source_height","frame_width",
                     "frame_height","clock_kind","reason","purpose","hash_calls","logical_bytes",
                     "submitted","completed","committed","stale","cancelled","max_inflight",
                     "max_reorder","reserved_bytes_peak","avoided_probe","workers_io","lanes_target",
                     "limit","queue_depth","name","amount","idle_reason","fallback_reason"}
            captured.append((event,{k:v for k,v in values.items() if k in allowed and
                                    (v is None or type(v) in (bool,int,float,str))}))
        return
    if event=="PERF_COUNT":
        # A lane's counter replayed by the coordinator: fold, do not log raw.
        name=values.pop("name",None)
        amount=values.pop("amount",1)
        values.pop("worker_pid",None)
        if name:
            perf_count(name,amount,**{k:v for k,v in values.items()
                                      if type(v) in (bool,int,float,str)})
        return
    path = _run_path.get() or os.environ.get("OTIS_CULLING_TIMING_LOG")
    if not path:
        return
    for key,value in correlation().items():
        values.setdefault(key,value)
    trace=_shoot_trace.get()
    if trace is not None:
        try:
            trace.observe_timing(event,values)
        except Exception:
            trace.errors+=1
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"t": time.time(), "event": event, **values}, ensure_ascii=False) + "\n")
    except (OSError, TypeError, ValueError):
        # Diagnostics must never reverse a successfully committed result.
        pass


def ui_checkpoint(worker, event, **values):
    """Append UI stages to the worker trace even after its context has closed."""
    started = getattr(worker, "clicked_at", None)
    if started is not None:
        values["since_click_ms"] = round((time.monotonic() - started) * 1000, 3)
    with run_log(getattr(worker, "trace_path", None)):
        mark(event, trace_id=getattr(worker, "trace_id", None),
             generation=getattr(worker, "run_generation", None), **values)


def build_identity():
    """Use adjacent verified package receipt if available; no runtime EXE rehash."""
    import sys
    from pathlib import Path
    try:
        if getattr(sys,"frozen",False):
            exe=Path(sys.executable)
            report=json.loads((exe.parent/"build-report.json").read_text(encoding="utf-8"))
            if (report.get("status")=="PACKAGE_CONTENTS_VERIFIED" and report.get("exe")==exe.name
                    and report.get("exe_size_bytes")==exe.stat().st_size):
                return {"build_commit":report["source_git_commit"],"receipt_exe_sha256":report["exe_sha256"]}
    except (OSError,ValueError,KeyError,TypeError):
        pass
    return {"build_commit":"UNKNOWN"}


def mark_committed(path, *, kind, run_id, generation, trace_id, records, settings):
    """Emit the durable catalog linkage, only from a successful commit caller."""
    if path is None or not run_id or not trace_id:
        return
    try:
        from collections import Counter
        from ..core import disposition
        counts = Counter(disposition(row) for row in records)
        policy = settings.decision_policy or {}
        with run_log(path):
            mark("RUN_COMMITTED", kind=kind, run_id=run_id, generation=generation,
                 trace_id=trace_id, counts=dict(counts), assets=len(records),
                 selector_version=policy.get("delivery_selector_version", 1),
                 workflow=settings.workflow_version, **build_identity())
            if kind == "refilter":
                # v11.16 PD-08: a refilter runs the keep budget outside any run log; replay its
                # stored summary here so the refilter trace carries it.
                summary = next((row.quality_evidence.get(key) for key in ("keep_budget_summary_v6",
                                                                          "keep_budget_summary_v5")
                                for row in records if isinstance(row.quality_evidence.get(key), dict)), None)
                if summary:
                    mark("KEEP_BUDGET_SUMMARY", trace_id=trace_id, generation=generation, **summary)
    except Exception:
        # Optional diagnostics must not affect the existing transaction/signal path.
        pass
