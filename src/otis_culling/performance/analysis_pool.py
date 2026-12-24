"""Spawned CPU scoring lanes; ordered coordinator owns all DB and UI state.

One in-flight source per lane; no decoded frames cross IPC. The first actual
asset is the calibration witness, never a duplicate synthetic warm-up. Unknown
resources, worker failure or memory pressure drain/fallback to the serial path.
"""
from __future__ import annotations

import multiprocessing as mp
from collections import deque
from pathlib import Path
from queue import Empty, Queue
from threading import Condition, Event, Lock, Thread, current_thread
from time import monotonic, sleep
import os
from dataclasses import dataclass

from ..sources.fingerprints import FingerprintCancelled


class _FaceInWorker:
    """Same model authorization and result provenance as isolated_face._serve_face."""
    review_only=True
    model_diagnostic="MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY"

    def __init__(self,face_path,blink_path,settings):
        from ..models.manifest import verify_model_manifest
        from ..models.pilot_assets import blink_signature
        from ..face import LocalFaceAnalyzer
        auth=verify_model_manifest(Path(face_path))
        if not auth.approved:raise RuntimeError("MODEL_MANIFEST_UNAPPROVED")
        blink=Path(blink_path) if blink_path else None
        self.identity=blink_signature(blink)
        self.auth=auth.manifest
        self.analyzer=LocalFaceAnalyzer(Path(face_path),blink if self.identity else None,settings)
        self.analyzer._ensure()
        if not self.analyzer.available:raise RuntimeError("MODEL_PROVIDER_UNAVAILABLE")

    def analyze(self,rgb):
        result=self.analyzer.analyze(rgb)
        result.update(model_provider="CPU",worker_pid=os.getpid(),model_sha256=self.auth.sha256,
                      preprocess_version=self.auth.preprocess_version)
        if self.identity and any(f.get("blink_score") is not None for f in result.get("face_observations",())):
            result["blink_model_sha256"],result["blink_preprocess_version"]=self.identity
        return result

    def close(self):
        self.analyzer.close()


def _serve(conn,stop,face,blink,settings,strategy):
    analyzer=None
    try:
        # Native libraries otherwise create a full machine-sized pool per process.
        os.environ["OMP_NUM_THREADS"]="1"
        os.environ["OPENBLAS_NUM_THREADS"]="1"
        os.environ["MKL_NUM_THREADS"]="1"
        import cv2
        cv2.setNumThreads(1)
        from .session_factory import set_worker_thread_limit
        set_worker_thread_limit(1)
        from ..engine import analyze_asset
        from ..diagnostics import timing
        from ..sources.fingerprints import set_io_gate
        set_io_gate(getattr(strategy,"io_gate",None))
        from ..models.variant_landmarks import close_variant_worker
        analyzer=_FaceInWorker(face,blink,settings)
        conn.send(("ready",os.getpid()))
        while not stop.is_set():
            if not conn.poll(.1):continue
            request=conn.recv()
            if request is None:return
            seq,asset=request
            started=monotonic()
            with timing.capture_events() as events:
                row=analyze_asset(asset,settings,face_analyzer=analyzer,
                                  force_cold=True,publish_raw=False,should_cancel=stop.is_set,
                                  strategy=strategy)
            conn.send(("ok",seq,row,events,monotonic()-started))
    except (EOFError,BrokenPipeError,FingerprintCancelled):
        pass
    except Exception as exc:
        try:conn.send(("failed",type(exc).__name__))
        except (OSError,EOFError):pass
    finally:
        try:
            if analyzer is not None:analyzer.close()
            from ..models.variant_landmarks import close_variant_worker
            close_variant_worker()
        finally:conn.close()


@dataclass
class Result:
    row: object
    events: list
    elapsed: float
    worker_pid: int


class _Lane:
    def __init__(self,ctx,face,blink,settings,strategy):
        self.stop=ctx.Event()
        self.conn,other=ctx.Pipe()
        self.process=ctx.Process(target=_serve,args=(other,self.stop,face,blink,settings,strategy),
                                 name="OTIS analysis lane",daemon=True)
        self.peak=0
        # v11.9 PD-01: per-asset peak and time-average (reset at dispatch), current RSS.
        self.asset_peak=0
        self.asset_sum=0
        self.asset_n=0
        self.rss_now=0
        self.pending=None
        self.deadline=None
        try:self.process.start()
        finally:other.close()

    def sample(self):
        try:
            import psutil
            rss=psutil.Process(self.process.pid).memory_info().rss
            self.rss_now=rss
            self.peak=max(self.peak,rss)
            self.asset_peak=max(self.asset_peak,rss)
            self.asset_sum+=rss
            self.asset_n+=1
        except Exception:pass

    def receive(self,cancel,deadline):
        while True:
            if cancel():raise FingerprintCancelled()
            self.sample()
            if self.conn.poll(.05):
                try:return self.conn.recv()
                except (OSError,EOFError):raise RuntimeError("ANALYSIS_LANE_EXITED")
            if not self.process.is_alive():raise RuntimeError("ANALYSIS_LANE_EXITED")
            if monotonic()>deadline:raise RuntimeError("ANALYSIS_LANE_TIMEOUT")

    def close(self):
        self.stop.set()
        try:
            if self.pending is None and self.process.is_alive():self.conn.send(None)
        except (OSError,EOFError):pass
        self.conn.close()
        self.process.join(2)
        if self.process.is_alive():
            self.process.terminate();self.process.join(2)
        if self.process.is_alive():
            self.process.kill();self.process.join(2)
        self.process.close()


class OrderedAnalysisPool:
    # v11.7 PD-09: cap on dispatched-but-not-yielded results (backpressure).
    REORDER_CAP=24
    # v11.7 PD-03: consecutive low-target evaluations before shrinking lanes.
    SHRINK_STREAK_K=3
    # Per-lane result deadline, same 120s the wave loop used.
    LANE_TIMEOUT_S=120

    # v11.9 PD-01/PD-05/PD-06.
    STAT_SAMPLES=128
    MIN_SAMPLES=8
    SPIKES_CONCURRENT=2
    PIXEL_BYTES=12   # unmeasured larger media, same factor as the pre-v11.9 reservation

    def __init__(self,face_analyzer,settings,strategy,cancel,profile_path=None):
        self.ctx=mp.get_context("spawn")
        self.samples=deque(maxlen=self.STAT_SAMPLES)   # (asset_peak, asset_mean, pixels)
        self.profile_path=profile_path
        self._seed=None
        self._seed_checked=False
        self._media=None
        self._profile_done=False
        self.face=str(face_analyzer.landmarker_path)
        self.blink=str(face_analyzer.blinkcnn_path) if face_analyzer.blinkcnn_path else None
        self.settings=settings
        self.strategy=strategy
        self.cancel=cancel
        self.lanes=[]
        self.peak=0
        self.disabled=False
        # Async dispatch state (v11.7 PD-01/PD-02): one dispatcher thread owns
        # lane I/O; score_batch generators only take results in seq order.
        self._feed=Queue()
        self._results={}
        self._sent={}
        self._cond=Condition()
        self._lanes_lock=Lock()
        self._dispatch_lock=Lock()
        self._dispatcher=None
        self._dispatch_stop=Event()
        self._dispatch_error=None
        self._abandoned=set()
        self._seq=0
        self._sent_total=0
        self._yielded_total=0
        self._abandoned_total=0
        self._shrink_streak=0
        self._last_target_eval=0
        self._in_backpressure=False
        self._completed_total=0
        self._serial_retries=0
        self._max_outstanding=0
        self._closed=False
        # PR-02: enforce the planner's k concurrent spikes with a real
        # token gate around full-res decode, and bound concurrent lane
        # hash reads with an I/O budget separate from the CPU lane count.
        from .perf_planner import io_workers_for, ThroughputWindows
        self._throughput = ThroughputWindows()
        self._sample_media = None
        try:
            import psutil
            cores=psutil.cpu_count(logical=False)
            available=psutil.virtual_memory().available
        except Exception:
            cores=None
            available=0
        self.io_workers=io_workers_for(cores)
        from ..media.analysis_frame_v3 import FrameBudget
        # Retained RGB is a subset of the planner's RSS envelope.
        self._frame_budget = FrameBudget(self.ctx, max(1, available // 10))
        self._full_res_gate=self.ctx.Semaphore(self.SPIKES_CONCURRENT)
        self._io_gate=self.ctx.Semaphore(self.io_workers)

    def _start(self):
        strategy=self.strategy
        try:
            from dataclasses import replace as _replace
            strategy=_replace(strategy,full_res_gate=self._full_res_gate,io_gate=self._io_gate,
                              frame_budget=self._frame_budget)
        except Exception:
            pass   # strategy without gate fields: lanes run ungated as before
        lane=_Lane(self.ctx,self.face,self.blink,self.settings,strategy)
        with self._lanes_lock:
            self.lanes.append(lane)
        if lane.receive(self.cancel,monotonic()+45)[0]!="ready":
            raise RuntimeError("ANALYSIS_LANE_START_FAILED")
        if self._dispatch_stop.is_set():
            # Pool closed while this lane was starting; do not leak it.
            try:lane.close()
            except Exception:pass
            raise RuntimeError("ANALYSIS_POOL_CLOSED")
        return lane

    @staticmethod
    def _p90(values):
        values=sorted(values)
        return values[max(0,-(-9*len(values)//10)-1)]

    def _stats(self):
        """(typical, spike, measured_pixels, samples), seeded if needed.

        typical = p90 of per-asset time-average RSS; spike = largest per-asset peak.
        Probe B1 (attempt 1): every 36 MP RAW peaked ~1 GiB briefly while a lane
        averaged ~0.6 GiB, so per-asset peaks overstated concurrent use.
        """
        peaks=[p for p,_,_ in self.samples]
        pixels=max((x for _,_,x in self.samples),default=0)
        seed=self._seed or {}
        spike=max(max(peaks,default=0),seed.get("spike",0))
        if len(peaks)>=self.MIN_SAMPLES:
            typical=self._p90([m for _,m,_ in self.samples])
        elif seed:
            typical=seed["typical"]
        else:
            typical=spike   # too few measurements: every lane may peak
        return typical,spike,max(pixels,seed.get("max_pixels",0)),len(peaks)

    def _target(self,assets):
        from .perf_planner import GIB,plan_lanes
        from ..workflows.adaptive_prefetch import media_dimensions
        from ..diagnostics import timing
        import psutil
        m=psutil.virtual_memory()
        with self._lanes_lock:
            lanes=list(self.lanes)
        # Reuse idle lanes across discovery batches; never expand merely for a short tail.
        largest=max((w*h for a in assets if (size:=media_dimensions(a)) for w,h in (size,)),default=0)
        # Unknown source dimensions do not grant a parallel admission.
        if not self.peak or not largest:return 1,"UNCALIBRATED"
        typical,spike,measured_px,count=self._stats()
        if largest>measured_px:
            spike+=self.PIXEL_BYTES*(largest-measured_px)
        cores=psutil.cpu_count(logical=False) or 1
        fields=dict(peak_worker_bytes=self.peak,typical_bytes=typical,spike_bytes=spike,
                    samples=count,seeded=self._seed is not None)
        # PD-05: real memory pressure releases a lane at once, whatever the plan says.
        if m.available<max(GIB,int(.05*m.total)):
            workers=max(1,len(lanes)-1)
            timing.mark("V11_ANALYSIS_PLAN",workers=workers,budget_bytes=0,limit="RAM",
                        reason="MEMORY_PRESSURE",**fields)
            return workers,"MEMORY_PRESSURE"
        # Include RSS the lanes hold now so repeated planning doesn't double count.
        owned=sum(getattr(l,"rss_now",0) or 0 for l in lanes)
        plan=plan_lanes(m.total,min(m.total,m.available+owned),cores,typical,spike,self.SPIKES_CONCURRENT)
        timing.mark("V11_ANALYSIS_PLAN",workers=plan.workers,budget_bytes=plan.budget_bytes,
                    limit=plan.limit,reason=plan.reason,**fields)
        target = self._throughput.limit(plan.workers) if plan.reason == "ADAPTIVE" else plan.workers
        if target < plan.workers:
            timing.mark("LANE_THROUGHPUT_LIMIT", workers=target, planner=plan.workers)
        return target,plan.reason

    def submit(self,asset):
        """PR-01: admit one asset; returns its sequence identity.

        The caller owns admission bounds (count/bytes): submit never blocks
        on lane capacity, so an unbounded caller can queue unbounded work.
        A disabled/closed pool answers poll() with None (serial fallback).
        """
        seq=self._seq
        self._seq+=1
        from ..diagnostics import timing
        timing.perf_count("submitted")
        if self.disabled or self._closed:
            with self._cond:
                self._results[seq]=None
                self._cond.notify_all()
            return seq
        self._ensure_dispatcher()
        self._feed.put((seq,asset))
        return seq

    def poll(self,seq,timeout=0.0):
        """(ready, result) for one seq; result None means score serially.

        Never blocks past ``timeout``; a slow head does not stop the
        coordinator polling later sequences or reading discovery events.
        """
        deadline=monotonic()+max(0.0,timeout)
        with self._cond:
            while seq not in self._results and self._dispatch_error is None and not self.disabled:
                remaining=deadline-monotonic()
                if remaining<=0:
                    return False,None
                self._cond.wait(timeout=min(remaining,0.05))
            if seq in self._results:
                result=self._results.pop(seq)
            else:
                result=None   # lane failure: serial reference path scores it
            self._sent.pop(seq,None)
            self._yielded_total+=1
            return True,result

    def abandon(self,seq):
        """Drop a submitted seq the coordinator will never commit (stale)."""
        with self._cond:
            if seq in self._abandoned:
                return
            self._abandoned.add(seq)
            self._abandoned_total+=1
            self._results.pop(seq,None)
            self._sent.pop(seq,None)
            self._cond.notify_all()
        from ..diagnostics import timing
        timing.perf_count("stale")

    def score_batch(self,assets):
        """Yield (asset, result or None) in input order; lanes pull from a shared queue.

        Compatibility wrapper over submit/poll (PR-01): assets are fed to
        one dispatcher thread that keeps lanes busy across batch
        boundaries. Results are taken strictly in discovery order, so the
        coordinator contract (ORDER_MISMATCH on any deviation) is unchanged.
        """
        gen=self._score_batch(list(assets))
        next(gen)   # v11.10 PD-06: feed lanes now, not at the caller's first next()
        return gen

    def _score_batch(self,assets):
        if self.disabled or not assets:
            yield None
            for asset in assets:yield asset,None
            return
        seqs=[self.submit(asset) for asset in assets]
        yielded=0
        try:
            yield None   # primed; closing here abandons every fed seq below
            while yielded<len(assets):
                if self.cancel():raise FingerprintCancelled()
                ready,result=self.poll(seqs[yielded],timeout=0.05)
                if not ready:
                    continue
                yield assets[yielded],result
                yielded+=1
        finally:
            # Abandon seqs this batch never yielded so the dispatcher drops
            # their late results instead of buffering them forever.
            for seq in seqs[yielded:]:
                self.abandon(seq)

    def close(self):
        if self._closed:
            return
        self._closed=True
        with self._lanes_lock:
            lane_count = len(self.lanes)
        self._dispatch_stop.set()
        dispatcher=self._dispatcher
        if dispatcher is not None and dispatcher is not current_thread():
            dispatcher.join(timeout=5)
        self._close_lanes()
        with self._cond:
            self._cond.notify_all()
        from ..diagnostics import timing
        timing.mark("PERF_LANE_SUMMARY",submitted=self._seq,
                    completed=self._completed_total,serial_retries=self._serial_retries,stale=self._abandoned_total,
                    max_inflight=self._max_outstanding,workers_io=self.io_workers,
                    lanes_target=lane_count,
                    fallback_reason=type(self._dispatch_error).__name__ if self._dispatch_error else None)
        self._write_profile()

    def _seed_from_profile(self,assets):
        """PD-06: one lookup per pool; a hit skips the single-lane witness phase."""
        self._seed_checked=True
        if self.profile_path is None:
            return
        from ..diagnostics import timing
        try:
            from .lane_profile import machine_key,media_class,read_lane_profile
            import psutil
            self._media=media_class(assets)
            if self._media is None:
                return
            machine=machine_key()
            entry=read_lane_profile(self.profile_path,machine,self._media)
            timing.mark("V11_LANE_PROFILE",action="seed_hit" if entry else "seed_miss",machine=machine[:12],
                        cores=psutil.cpu_count(logical=False),ram_total=psutil.virtual_memory().total,
                        media_class=self._media)
            if entry:
                self._seed=entry
                self.peak=max(self.peak,entry["spike"])
        except Exception as exc:
            timing.mark("V11_LANE_PROFILE",action="seed_error",reason=type(exc).__name__)

    def _write_profile(self):
        if self._profile_done or self.profile_path is None or self._media is None:
            return
        self._profile_done=True
        if len(self.samples)<self.MIN_SAMPLES:
            return
        from ..diagnostics import timing
        try:
            from .lane_profile import machine_key,write_lane_profile
            typical=self._p90([m for _,m,_ in self.samples])
            spike=max(p for p,_,_ in self.samples)
            machine=machine_key()
            write_lane_profile(self.profile_path,machine,self._media,typical=typical,spike=spike,
                               samples=len(self.samples),max_pixels=max(x for _,_,x in self.samples))
            timing.mark("V11_LANE_PROFILE",action="write",machine=machine[:12],media_class=self._media,
                        typical_bytes=typical,spike_bytes=spike,samples=len(self.samples))
        except Exception as exc:
            timing.mark("V11_LANE_PROFILE",action="write_error",reason=type(exc).__name__)

    def _close_lanes(self):
        with self._lanes_lock:
            lanes,self.lanes=self.lanes,[]
        for lane in lanes:
            try:lane.close()
            except Exception:pass

    def _ensure_dispatcher(self):
        with self._dispatch_lock:
            if self._dispatcher is not None and self._dispatcher.is_alive():
                return
            self._dispatch_stop.clear()
            from contextvars import copy_context
            self._dispatcher=Thread(target=copy_context().run,args=(self._dispatch_loop,),name="OTIS analysis dispatcher",daemon=True)
            self._dispatcher.start()

    def _fail(self,exc):
        first=False
        with self._cond:
            if self._dispatch_error is None:
                self._dispatch_error=exc
                first=True
            self.disabled=True
            self._cond.notify_all()
        if first:
            from ..diagnostics import timing
            timing.mark("V11_ANALYSIS_FALLBACK",reason=type(exc).__name__)
        self._close_lanes()

    def _dispatch_loop(self):
        pending=deque()
        try:
            while not self._dispatch_stop.is_set():
                if self.cancel():
                    break
                while True:
                    try:pending.append(self._feed.get_nowait())
                    except Empty:break
                if self._dispatch_error is not None:
                    return
                collected=self._collect()
                if self._dispatch_error is not None:
                    return
                sent=0
                if not self.peak and not self._seed_checked and pending:
                    self._seed_from_profile([asset for _,asset in pending])
                if not self.peak:
                    # Calibration witness (PD-04): the first asset goes out
                    # alone on one lane; no admission before its peak exists.
                    if not self.lanes:
                        try:self._start()
                        except Exception as exc:self._fail(exc);return
                    if pending and self._sent_total==0:
                        sent=self._send_one(pending)
                else:
                    if pending:
                        now=monotonic()
                        if collected or now-self._last_target_eval>=5:
                            self._last_target_eval=now
                            try:target,reason=self._target([asset for _,asset in pending])
                            except Exception:target,reason=len(self.lanes),"TARGET_UNAVAILABLE"
                            try:self._update_lanes(target,reason)
                            except Exception as exc:self._fail(exc);return
                    sent=self._send_ready(pending)
                # Only compare homogeneous runs under sustained demand. Discard
                # partial windows at starvation, reordering or a media transition.
                if sent or collected:
                    media = {getattr(a, "media_type", None) for a in self._sent.copy().values()}
                    current = next(iter(media)) if len(media) == 1 else None
                    if current != self._sample_media:
                        self._throughput.rates.clear()
                        self._throughput.start = None
                        self._sample_media = current
                    self._throughput.observe(len(self.lanes), self._completed_total - self._serial_retries,
                                             monotonic(), busy=bool(pending) and not self._in_backpressure
                                             and current is not None)
                if not pending and not sent and not collected:
                    try:pending.append(self._feed.get(timeout=0.02))
                    except Empty:pass
                elif not sent and not collected:
                    sleep(0.005)
        except FingerprintCancelled:
            pass
        except Exception as exc:
            self._fail(exc)
        finally:
            self._close_lanes()

    def _idle_lane(self):
        with self._lanes_lock:
            lanes=list(self.lanes)
        for lane in lanes:
            if lane.pending is None:
                return lane
        return None

    def _dispatch_to_lane(self,lane,seq,asset):
        lane.asset_peak=0
        lane.asset_sum=0
        lane.asset_n=0
        lane.pending=seq
        lane.deadline=monotonic()+self.LANE_TIMEOUT_S
        lane.conn.send((seq,asset))
        self._sent[seq]=asset
        self._sent_total+=1
        self._max_outstanding=max(self._max_outstanding,self._outstanding())

    def _send_one(self,pending):
        # Caller guarantees this is the calibration witness.
        lane=self._idle_lane()
        if lane is None or not pending:
            return 0
        seq,asset=pending[0]
        if seq in self._abandoned:
            pending.popleft()
            return 0
        pending.popleft()
        self._dispatch_to_lane(lane,seq,asset)
        return 1

    def _outstanding(self):
        return self._sent_total-self._yielded_total-self._abandoned_total

    def _send_ready(self,pending):
        sent=0
        while pending:
            if self._outstanding()>=self.REORDER_CAP:
                if not self._in_backpressure:
                    self._in_backpressure=True
                    from ..diagnostics import timing
                    timing.mark("V11_REORDER_BACKPRESSURE",outstanding=self._outstanding(),lanes=len(self.lanes))
                return sent
            self._in_backpressure=False
            seq,asset=pending[0]
            if seq in self._abandoned:
                pending.popleft()
                continue
            lane=self._idle_lane()
            if lane is None:
                from ..diagnostics import timing
                timing.perf_count("idle_reason",reason="no_idle_lane")
                return sent
            pending.popleft()
            self._dispatch_to_lane(lane,seq,asset)
            sent+=1
        return sent

    def _collect(self):
        """Poll busy lanes once; store completed results in the reorder buffer."""
        handled=False
        with self._lanes_lock:
            lanes=list(self.lanes)
        for lane in lanes:
            if lane.pending is None:
                continue
            lane.sample()
            try:
                if lane.conn.poll(0):
                    message=lane.conn.recv()
                    handled=True
                    seq=lane.pending
                    lane.pending=None
                    if seq in self._abandoned:
                        continue
                    if message[0]!="ok" or message[1]!=seq:
                        self._fail(RuntimeError("ANALYSIS_LANE_RESULT_FAILED"))
                        return handled
                    _,_,row,events,elapsed=message
                    asset=self._sent.get(seq)
                    if asset is None or row.asset.asset_id!=asset.asset_id:
                        self._fail(RuntimeError("ANALYSIS_ORDER_MISMATCH"))
                        return handled
                    self.peak=max(self.peak,lane.peak)
                    self._record_sample(lane,asset)
                    result=Result(row,events,elapsed,lane.process.pid)
                    # Let the serial reference path handle source/native failures.
                    if row.status!="OK" or any(x.startswith(("FACE_MODEL_ERROR","VARIANT_EVIDENCE_FAILED","MODEL_WORKER_")) for x in row.diagnostics):
                        self._serial_retries += 1
                        result=None
                    self._completed_total+=1
                    with self._cond:
                        self._results[seq]=result
                        self._cond.notify_all()
                elif not lane.process.is_alive():
                    self._fail(RuntimeError("ANALYSIS_LANE_EXITED"))
                    return handled
                elif lane.deadline is not None and monotonic()>lane.deadline:
                    self._fail(RuntimeError("ANALYSIS_LANE_TIMEOUT"))
                    return handled
            except (OSError,EOFError):
                self._fail(RuntimeError("ANALYSIS_LANE_EXITED"))
                return handled
        return handled

    def _record_sample(self,lane,asset):
        peak=getattr(lane,"asset_peak",0) or 0
        if peak<=0:
            return
        n=getattr(lane,"asset_n",0) or 0
        mean=(lane.asset_sum//n) if n else peak
        try:
            from ..workflows.adaptive_prefetch import media_dimensions
            size=media_dimensions(asset)
            pixels=size[0]*size[1] if size else 0
        except Exception:
            pixels=0
        self.samples.append((peak,mean,pixels))

    def _update_lanes(self,target,reason):
        with self._lanes_lock:
            count=len(self.lanes)
        if target>count:
            self._shrink_streak=0
            self._spawn_many(target-count)
        elif target<count:
            if reason in ("SERIAL_MEMORY","MEMORY_PRESSURE"):
                # Real memory pressure: release lanes at once (PD-03).
                self._shrink_streak=0
                self._pop_lanes(count-target)
            else:
                self._shrink_streak+=1
                if self._shrink_streak>=self.SHRINK_STREAK_K:
                    self._shrink_streak=0
                    self._pop_lanes(count-target)
        else:
            self._shrink_streak=0

    def _spawn_many(self,count):
        if count<=0:
            return
        errors=[]
        def run():
            try:self._start()
            except Exception as exc:errors.append(exc)
        threads=[Thread(target=run,name="OTIS lane spawn",daemon=True) for _ in range(count)]
        for thread in threads:thread.start()
        for thread in threads:thread.join()
        if errors:
            raise errors[0]

    def _pop_lanes(self,count):
        # Only idle lanes may be released: popping a busy lane would lose
        # its in-flight asset. Busy lanes are retried on a later evaluation.
        with self._lanes_lock:
            idle=[lane for lane in reversed(self.lanes) if lane.pending is None][:count]
            for lane in idle:
                self.lanes.remove(lane)
        for lane in idle:
            try:lane.close()
            except Exception:pass
