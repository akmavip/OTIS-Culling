"""Run-scoped GPU calibration. Native failures never alter production decisions."""
from __future__ import annotations
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
from time import monotonic

from .perf_profile import read_profile,write_profile
from .perf_verify import verify_model


def _calibrate(connection, models, adapter):
    try:
        rows={}
        for key,path,sha in models:
            with Path(path).open("rb") as f:
                valid=hashlib.file_digest(f,"sha256").hexdigest()==sha
            rows[key]=(verify_model(path,key,"DmlExecutionProvider",adapter)
                       if valid else {"status":"MODEL_DIGEST_MISMATCH","decision_verified":False})
        connection.send(rows)
    except (OSError,ValueError,RuntimeError):
        pass
    finally:connection.close()


def calibrate_once(hardware, profile_path, cancel=lambda:False, timeout_s=90):
    from ..models.pilot_assets import pilot_path,REFERENCE_FILES
    from ..models.face_parsing import model_path,MODEL_SHA256
    adapters=[x for x in hardware.get("adapters",[]) if not x.get("software")]
    if not adapters or "DmlExecutionProvider" not in hardware.get("providers",[]):
        return {"status":"CPU_ONLY","models":{}}
    # DXGI order and DML device_id share EnumAdapters1. Rank the non-software adapters
    # by dedicated video memory; selection is provisional, not a production claim.
    adapter=max(adapters,key=lambda x:x.get("dedicated_video_bytes",0))
    models=[(k,str(pilot_path(k)),REFERENCE_FILES[k][1]) for k in ("dino","blink","clip")]
    models.append(("parser",str(model_path()),MODEL_SHA256))
    for key,path,sha in models:
        try:
            with Path(path).open("rb") as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=sha:
                    return {"status":"MODEL_DIGEST_MISMATCH","models":{}}
        except OSError:
            return {"status":"MODEL_UNAVAILABLE","models":{}}
    identity={"hardware":hardware["fingerprint"],"adapter":adapter["index"],
              "models":[(k,sha) for k,_,sha in models],"calibration_revision":1}
    fingerprint=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    cached=read_profile(profile_path,fingerprint)
    if cached is not None:
        return {"status":"CACHED","models":cached["models"]}
    ctx=mp.get_context("spawn")
    parent,child=ctx.Pipe(duplex=False)
    process=ctx.Process(target=_calibrate,args=(child,models,adapter["index"]),daemon=True)
    try:
        process.start();child.close()
        deadline=monotonic()+timeout_s
        while not cancel() and monotonic()<deadline:
            if parent.poll(.1):
                rows=parent.recv()
                if isinstance(rows,dict) and set(rows)=={k for k,_,_ in models}:
                    # Failed/OOM/transient results must not suppress a future calibration.
                    if all(v.get("status") not in ("FAILED","UNVERIFIED") for v in rows.values()):
                        write_profile(profile_path,fingerprint,rows)
                    return {"status":"MEASURED","models":rows}
                break
            if not process.is_alive():break
        return {"status":"CANCELLED" if cancel() else "UNVERIFIED","models":{}}
    except (OSError,ValueError,RuntimeError,EOFError):
        return {"status":"UNVERIFIED","models":{}}
    finally:
        child.close();parent.close()
        if process.pid is not None:
            process.join(2)
            if process.is_alive():process.terminate();process.join(2)
            if process.is_alive():process.kill();process.join(2)
            process.close()
