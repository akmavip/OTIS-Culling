"""Central ONNX runtime session construction; CPU is the safe production baseline.

A GPU candidate is explicitly scoped by verification. No process-global GPU flag,
no mixed provider cache or silent session fallback. All current critical model
callers use CPU until model/decision equivalence is established.
"""
from __future__ import annotations

_worker_threads=None

def set_worker_thread_limit(threads):
    global _worker_threads
    _worker_threads=int(threads)

def make_session(path, model_key, options=None, *, provider="CPUExecutionProvider",
                 adapter_index=0, profile_prefix=None):
    import onnxruntime as ort
    options=options if options is not None else ort.SessionOptions()
    if _worker_threads is not None:
        options.intra_op_num_threads=_worker_threads
        options.inter_op_num_threads=_worker_threads
    if provider=="DmlExecutionProvider":
        options.enable_mem_pattern=False
        options.execution_mode=ort.ExecutionMode.ORT_SEQUENTIAL
    if profile_prefix is not None:
        options.enable_profiling=True
        options.profile_file_prefix=str(profile_prefix)
    if provider not in ort.get_available_providers():
        raise RuntimeError("PROVIDER_UNAVAILABLE:"+provider)
    providers=["CPUExecutionProvider"]
    if provider!="CPUExecutionProvider":
        providers.insert(0,(provider,{"device_id":int(adapter_index)}))
    session=ort.InferenceSession(path,options,providers=providers)
    if provider!="CPUExecutionProvider" and provider not in session.get_providers():
        raise RuntimeError("PROVIDER_SESSION_FALLBACK:"+provider)
    return session
