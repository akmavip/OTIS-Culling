"""Atomic, hardware/model/runtime-bound profile. Never promote calibration to decisions."""
from __future__ import annotations
from pathlib import Path
import json
import os
import tempfile

VERSION=1

def read_profile(path,fingerprint):
    try:
        obj=json.loads(Path(path).read_text(encoding="utf-8"))
        if obj.get("schema_version")==VERSION and obj.get("hardware_fingerprint")==fingerprint:
            return obj
    except (OSError,ValueError,TypeError,AttributeError):
        pass
    return None

def write_profile(path,fingerprint,models):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    payload={"schema_version":VERSION,"hardware_fingerprint":fingerprint,"models":models}
    fd,tmp=tempfile.mkstemp(prefix=".perf-",suffix=".json",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(payload,f,ensure_ascii=False,allow_nan=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        try:os.unlink(tmp)
        except FileNotFoundError:pass
    return payload
