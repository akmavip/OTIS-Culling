"""Bounded per-model GPU calibration; actual node assignments, not enumeration."""
from __future__ import annotations
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
from time import perf_counter
import numpy as np

from .session_factory import make_session
from .perf_probe import dxgi_adapters

# Match actual production adapters. Dynamic dimensions are not guessed.
_SHAPES={"dino":(1,3,224,224),"clip":(1,3,224,224),
         "blink":(1,1,3,64,64),"parser":(1,256,256,3)}

def _options():
    import onnxruntime as ort
    opts=ort.SessionOptions()
    opts.intra_op_num_threads=2
    opts.inter_op_num_threads=1
    return opts

def _input(session,key,seed):
    specs=session.get_inputs()
    if len(specs)!=1 or key not in _SHAPES:
        raise ValueError("INPUT_SCHEMA_UNSUPPORTED")
    spec=specs[0]; shape=_SHAPES[key]
    if (spec.type!="tensor(float)" or len(spec.shape)!=len(shape)
            or any(type(d) is int and d>0 and d!=n for d,n in zip(spec.shape,shape))):
        raise ValueError("INPUT_SCHEMA_MISMATCH")
    rng=np.random.default_rng(seed)
    x=rng.random(shape,dtype=np.float32)
    if key in ("dino","clip"):
        x=x*4-2
    return {spec.name:x}

def _equivalent(a,b,key):
    if len(a)!=len(b):return False,False,{}
    exact=True; maxerr=0.; mincos=1.; labels=True
    for x,y in zip(a,b):
        if x.shape!=y.shape or x.dtype!=y.dtype or not np.isfinite(x).all() or not np.isfinite(y).all():
            return False,False,{}
        exact=exact and np.array_equal(x,y)
        u=x.astype(np.float64).ravel();v=y.astype(np.float64).ravel()
        maxerr=max(maxerr,float(np.max(np.abs(u-v),initial=0)))
        denom=float(np.linalg.norm(u)*np.linalg.norm(v))
        if denom>0:mincos=min(mincos,float(np.dot(u,v)/denom))
        elif not np.array_equal(u,v):mincos=0.
        if key=="parser":
            labels=labels and np.array_equal(np.argmax(x,axis=-1),np.argmax(y,axis=-1))
    ok=mincos>=.999 if key in ("dino","clip") else maxerr<=.01 and labels
    return bool(ok),bool(exact),dict(max_abs_error=maxerr,min_cosine=mincos,label_equal=bool(labels))

def _median(session,inputs):
    for _ in range(2):session.run(None,inputs)
    values=[]
    for _ in range(10):
        start=perf_counter();session.run(None,inputs);values.append((perf_counter()-start)*1000)
    return statistics.median(values)

def verify_model(path,key,provider,adapter_index=0):
    """Caller must isolate the native process and enforce a wall-clock deadline."""
    result={"model":key,"provider":provider,"adapter_index":adapter_index,"status":"UNVERIFIED",
            "decision_verified":False,"supported_batches":[1]}
    gpu=None
    try:
        with Path(path).open("rb") as f:result["model_sha256"]=hashlib.file_digest(f,"sha256").hexdigest()
        cpu=make_session(str(path),key,_options())
        with tempfile.TemporaryDirectory(prefix="otis-perf-") as td:
            gpu=make_session(str(path),key,_options(),provider=provider,adapter_index=adapter_index,
                             profile_prefix=Path(td)/"ort")
            result["session_providers"]=gpu.get_providers()
            comparisons=[];all_ok=True;all_exact=True
            for seed in (3,23,43):
                inputs=_input(cpu,key,seed)
                ok,exact,metrics=_equivalent(cpu.run(None,inputs),gpu.run(None,inputs),key)
                all_ok=all_ok and ok;all_exact=all_exact and exact
                comparisons.append(metrics)
            before=next((a["local_memory"] for a in dxgi_adapters() if a["index"]==adapter_index),None)
            result["latency_cpu_ms"]=_median(cpu,inputs)
            result["latency_gpu_ms"]=_median(gpu,inputs)
            after=next((a["local_memory"] for a in dxgi_adapters() if a["index"]==adapter_index),None)
            profile=Path(gpu.end_profiling())
            events=json.loads(profile.read_text(encoding="utf-8"))
            counts=Counter(e.get("args",{}).get("provider") for e in events if e.get("cat")=="Node")
            result.update(node_providers={str(k):v for k,v in counts.items() if k},
                          numerical_equivalence=all_ok,exact_output=all_exact,comparisons=comparisons,
                          memory_before=before,memory_after=after)
            if not counts.get(provider):result["status"]="NO_GPU_NODES"
            elif not all_ok:result["status"]="NUMERICAL_MISMATCH"
            elif result["latency_gpu_ms"]>result["latency_cpu_ms"]*.8:result["status"]="NOT_FASTER_20_PERCENT"
            else:result["status"]="NUMERIC_SPEED_PASS_DECISION_PENDING"
            del gpu
        return result
    except Exception as exc:
        result.update(status="FAILED",reason=type(exc).__name__,detail=str(exc)[:400])
        return result
