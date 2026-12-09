"""Opt-in timing marks. Set OTIS_CULLING_TIMING_LOG to a file path to record them."""
import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_run_path = ContextVar("otis_timing_path", default=None)
_shoot_trace = ContextVar("otis_shoot_trace", default=None)
_fields = ContextVar("otis_timing_fields", default=None)
_capture = ContextVar("otis_timing_capture", default=None)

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
            allowed={"elapsed_ms","provider","origin","status","analysis_pass","hit","attempted","reuse",
                     "decoded","bytes","source_dimensions_known","source_width","source_height","frame_width",
                     "frame_height","clock_kind","reason"}
            captured.append((event,{k:v for k,v in values.items() if k in allowed and
                                    (v is None or type(v) in (bool,int,float,str))}))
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
