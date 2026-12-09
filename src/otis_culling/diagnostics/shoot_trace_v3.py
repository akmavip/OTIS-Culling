"""Bounded R3 pair and decision trace. No pixel data, paths or embeddings."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import time, monotonic
from threading import RLock
from math import isfinite

DETAIL_CAP=32*1024*1024
SUMMARY_RESERVE=64*1024
EVENT_FIELDS={
    "V10_RETRIEVAL": {"source","state","reason","pair_id"},
    "EPISODE_SUMMARY": {"episode_id","member_ids","excluded","singleton","size","span_s","max_gap_s"},
    "BACKGROUND_PAIR_EVIDENCE": {"episode_id","pair_id","state","reason","route","measurements","elapsed_ms"},
    "ROSTER_PAIR_EVIDENCE": {"episode_id","pair_id","state","reason","matched_count","observed_count","intended_count","unresolved_count","physical_route","count_state","elapsed_ms"},
    "CONTEXT_TRANSITION": {"episode_id","context_id","group_id","anchor_ids","candidate_id","lookahead_ids","stage","state","reason"},
    "CONTEXT_SUMMARY": {"episode_id","context_id","group_id","member_ids","confirmed_ids","pending_ids","anchor_ids","reason"},
    "CONTENT_EVIDENCE": {"episode_id","pair_id","state","reason","route","measurements","elapsed_ms"},
    "SELECTION_DECISION": {"episode_id","context_id","group_id","content_unit_id","base_action","final_action","reason","target_id","witness_ids","spare_ids","cap","status","selected","rank","rank_reason","hold_reason"},
    "ASSET_STAGE_TIMING": {"origin","status","elapsed_ms","stage_counts","stage_elapsed_ms","ordinal","analysis_pass"},
    "ROLE_EVIDENCE": {"episode_id","observed_count","intended_count","support_ids","unresolved_ids","physical_types","count_state","reason"},
    "RESOURCE_SAMPLE": {"processed","phase","total_bytes","available_bytes","cpu_percent","process_cpu_percent","tree_rss_bytes","child_count","workers","queue_depth","reserved_bytes","elapsed_s","status"},
    "MODEL_STAGE_SUMMARY": {"stage_counts","stage_elapsed_ms","cache_hits","cache_misses","providers","models","status"},
}
# Only scalar geometry values or fixed nested structures are emitted.
_METRICS={"matches","inliers","ratio","scale","angle","rms","directions","overlap",
          "point_spread","agreement","dense_agreement","median","p12","color","tiles","spread","conflict","unexplained",
          "action","hand","crop","focus","unsupported_tiles","frame_support","dino_support","legacy_scene_hint","phash_distance","color_distance"}


def _safe_metric(value):
    if isinstance(value,dict):
        return {k:_safe_metric(v) for k,v in value.items() if k in _METRICS}
    if isinstance(value,(list,tuple)):
        return [_safe_metric(v) for v in value[:16]]
    if type(value) is float and not isfinite(value):
        return None
    if type(value) in (bool,int,float) or value is None:
        return value
    return None


class RunTraceV3:
    """Coordinator-owned append-only run trace; never commits catalog state."""
    def __init__(self,trace_id,generation,log_path,*,cap=DETAIL_CAP,selector_version=3):
        self.trace_id=trace_id
        self.selector_version=selector_version
        self.generation=generation
        self.path=Path(log_path) if log_path else None
        self.cap=max(0,cap)
        self.used=0
        self.seen={}
        self.counts=Counter()
        self.omitted=Counter()
        self.errors=0
        self.closed=False
        self._lock=RLock()
        self._start=monotonic()
        self._last_sample=self._start
        self._processed=0
        self._sampled=0
        self._stage_counts=Counter()
        self._stage_elapsed=Counter()
        self._cache_hits=Counter()
        self._cache_misses=Counter()
        self._providers=Counter()
        self._models=[]
        self._asset_stages={}
        self._ordinal=0
        self._resource_process=None

    def model_health(self,entries):
        self._models=[{k:e.get(k) for k in ("name","sha256","provider","status","required")}
                      for e in entries if isinstance(e,dict)][:32]

    def observe_timing(self,event,values):
        """Aggregate existing timing marks; never copy payloads or vectors."""
        with self._lock:
            if self.closed:
                return
            # Fixed vocabulary bound prevents accidental high-cardinality telemetry.
            if event in {"FACE_STACK","FACE_DETAIL","FACE_PARENT_REQUEST","POSE_HAND_STACK",
                         "POSE_LANDMARKER","HAND_LANDMARKER","DINO_INFERENCE","GROUP_EMBEDDING",
                         "GROUP_VECTOR_LOOKUP","SFACE_COLLECT","SFACE_CACHE_LOOKUP","SFACE_VECTOR",
                         "SHOOT_BACKGROUND_ORB","R3_BACKGROUND_FEATURES","SHOOT_SOURCE_VERIFY",
                         "SHOOT_SFACE_SOURCE_VERIFY","SHOOT_SFACE_PREVIEW_DECODE","SHOOT_SFACE_FULL_JPEG",
                         "SHOOT_PUBLISH_SOURCE_VERIFY","ASSET_SOURCE_HASH","ASSET_DECODE",
                         "ASSET_THUMBNAIL","ASSET_QUALITY","ASSET_SUBJECT_QUALITY","ASSET_CHECKPOINT_PUT","RAW_OBSERVATION_LOOKUP",
                         "RAW_OBSERVATION_STORE","ASSET_RAW_STORE","R3_PREFETCH_CONSUME","R3_FULL_DECODE","ASSET_DONE",
                         "V11_RAW_SENSOR_DECODE","V11_RAW_FRAME_LEASE","RAW_METADATA_OK",
                         "V11_POSE_PREPROCESS","V11_POSE_POSTPROCESS","V11_HAND_PREPROCESS"}:
                self._stage_counts[event]+=1
                elapsed=values.get("elapsed_ms")
                if type(elapsed) in (int,float) and isfinite(elapsed):
                    self._stage_elapsed[event]+=elapsed
                aid=values.get("asset_id")
                if isinstance(aid,str) and event!="ASSET_DONE":
                    # Only asset-scoped stage samples, bounded even after finalize.
                    if aid not in self._asset_stages and len(self._asset_stages)>=128:
                        self._asset_stages.pop(next(iter(self._asset_stages)))
                    counts,times=self._asset_stages.setdefault(aid,(Counter(),Counter()))
                    counts[event]+=1
                    if type(elapsed) in (int,float) and isfinite(elapsed):
                        times[event]+=elapsed
                if event=="ASSET_DONE" and isinstance(aid,str):
                    counts,times=self._asset_stages.pop(aid,(Counter(),Counter()))
                    self._ordinal+=1
                    self.emit("ASSET_STAGE_TIMING",(aid,),origin=values.get("origin"),
                              status=values.get("status"),elapsed_ms=elapsed,ordinal=self._ordinal,
                              stage_counts=dict(counts),stage_elapsed_ms={k:round(v,3) for k,v in times.items()},
                              **({"analysis_pass":values.get("analysis_pass")} if self.selector_version==4 else {}))
                if type(values.get("hit")) is bool:
                    (self._cache_hits if values["hit"] else self._cache_misses)[event]+=1
                provider=values.get("provider")
                if provider in {"CPU","GPU","UNKNOWN","CPUExecutionProvider","CUDAExecutionProvider","DmlExecutionProvider"}:
                    self._providers[provider]+=1
            if event=="ASSET_DONE" and values.get("origin")=="INFERENCE":
                self._processed+=1
                if self._processed-self._sampled>=32 and monotonic()-self._last_sample>=2:
                    self.resource_sample("ANALYSIS")

    def resource_sample(self,phase):
        """Optional live machine telemetry; no benchmark, no effect on decisions."""
        with self._lock:
            values=dict(processed=self._processed,phase=phase,elapsed_s=round(monotonic()-self._start,3),
                        status="UNKNOWN")
            try:
                import psutil
                if self._resource_process is None:
                    self._resource_process=psutil.Process()
                proc=self._resource_process
                mem=psutil.virtual_memory()
                children=proc.children(recursive=True)
                rss=proc.memory_info().rss
                for child in children:
                    try:
                        rss+=child.memory_info().rss
                    except psutil.Error:
                        pass
                values.update(total_bytes=mem.total,available_bytes=mem.available,
                              cpu_percent=psutil.cpu_percent(interval=None),
                              process_cpu_percent=proc.cpu_percent(interval=None),
                              tree_rss_bytes=rss,child_count=len(children),status="OBSERVED")
            except Exception:
                # Resource telemetry unavailable must not fail an analysis.
                pass
            self._sampled=self._processed
            self._last_sample=monotonic()
            return self.emit("RESOURCE_SAMPLE",(),**values)

    def _append(self,event,fields,*,summary=False):
        if self.path is None:
            self.omitted[event]+=1
            return False
        try:
            line=json.dumps(dict(t=time(),event=event,trace_version=self.selector_version,
                                 trace_id=self.trace_id,generation=self.generation,**fields),
                            ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n"
            data=line.encode("utf-8")
            limit=self.cap if summary else max(0,self.cap-min(SUMMARY_RESERVE,self.cap//4))
            if self.used+len(data)>limit:
                self.omitted[event]+=1
                return False
            with self.path.open("ab") as handle:
                handle.write(data)
            self.used+=len(data)
            self.counts[event]+=1
            return True
        except (OSError,ValueError,TypeError,OverflowError):
            self.errors+=1
            self.omitted[event]+=1
            return False

    def emit(self,event,asset_ids=(),**fields):
        if self.closed or event not in EVENT_FIELDS:
            return False
        allowed={k:v for k,v in fields.items() if k in EVENT_FIELDS[event]}
        if "measurements" in allowed:
            allowed["measurements"]=_safe_metric(allowed["measurements"])
        with self._lock:
            return self._append(event,dict(asset_ids=list(asset_ids),**allowed))

    def pair_once(self,stage,asset_ids,*,directional=False,**fields):
        ids=tuple(asset_ids) if directional else tuple(sorted(asset_ids))
        episode=fields.get("episode_id","")
        pair_id=sha256("\0".join((episode,*ids)).encode()).hexdigest()[:24]
        key=(stage,pair_id)
        outcome=(fields.get("state"),fields.get("reason"))
        previous=self.seen.get(key)
        if previous is not None:
            if previous==outcome or previous[1] not in {"ORB_BUDGET","PAIR_BUDGET"}:
                self.counts["PAIR_TRACE_CACHE_HIT"]+=1
                return False
            self.counts["PAIR_TRACE_RESOLVED_UPDATE"]+=1
        self.seen[key]=outcome
        return self.emit(stage,ids,pair_id=pair_id,**fields)

    def summary(self):
        if self.closed:
            return
        self.emit("MODEL_STAGE_SUMMARY",(),stage_counts=dict(self._stage_counts),
                  stage_elapsed_ms={k:round(v,3) for k,v in self._stage_elapsed.items()},
                  cache_hits=dict(self._cache_hits),cache_misses=dict(self._cache_misses),
                  providers=dict(self._providers),models=self._models,
                  status="PARENT_STAGE_AGGREGATE")
        self.closed=True
        self._append("V10_TRACE_SUMMARY" if self.selector_version==4 else "R3_TRACE_SUMMARY",dict(counts=dict(self.counts),omitted=dict(self.omitted),
                    errors=self.errors,detail_bytes=self.used,
                    status="TRACE_NOT_VERIFIED" if self.omitted or self.errors or self.path is None
                    else "TRACE_WRITTEN"),summary=True)
