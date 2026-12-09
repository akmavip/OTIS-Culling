"""Isolated photo evaluation. QA results are accepted only with a real exit receipt."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict, is_dataclass
from functools import wraps
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))
from tools import qa_v5 as qa

OUTCOMES = {"keep": "KEEP", "review": "REVIEW", "reject": "REJECT"}


def json_value(value):
    if is_dataclass(value):
        return json_value(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return [json_value(v) for v in sorted(value)]
    if hasattr(value, "tolist"):
        return json_value(value.tolist())
    return value


def row_for(record) -> dict:
    from otis_culling.core import disposition
    from otis_culling.desktop.review_filters import primary_reason

    quality = record.quality_evidence
    rel = quality.get("burst_v3", {})
    policy = quality.get("policy_result", {})
    evidence = record.face_evidence or {}
    observations = evidence.get("face_observations", [])
    return json_value(dict(
        file=record.asset.relative_path,
        outcome=OUTCOMES.get(disposition(record), "TECH"),
        reason=primary_reason(record),
        final_reason=policy.get("final_reason") or primary_reason(record),
        policy_rules=policy.get("rules", []),
        policy_result=policy,
        issues=sorted(record.decision.issues),
        set_id=rel.get("set_id"),
        representative=rel.get("representative_name") or "",
        state=rel.get("state") or "",
        captured_at=record.asset.captured_at,
        faces=len(observations),
        faces_no_eyes=sum(1 for f in observations if f.get("measurement") == "DETECTION_ONLY"),
        edge_regions=quality.get("edge_regions", []),
        quota_band=(quality.get("review_quota") or {}).get("band", policy.get("quota_band", quality.get("quota_band"))),
        pair_evidence=quality.get("pair_evidence", rel),
        status=record.status,
        override=record.decision.override,
        source_fingerprints=record.source_fingerprints,
        diagnostics=record.diagnostics,
        model_provider=evidence.get("model_provider"),
        face_evidence=evidence,
        quality_evidence=quality,
    ))


def regular_path(path):
    p = Path(path).absolute()
    if any(qa.reparse(a) for a in (p, *p.parents)):
        raise ValueError(f"reparse path forbidden: {p}")
    return p.resolve()


def safe_relative(value):
    p = Path(value)
    if p.is_absolute() or p.drive or not p.parts or any(x in (".", "..") for x in p.parts):
        raise ValueError(f"invalid relative photo path: {value}")
    return p


def exact_members(folder, records):
    expected = {}
    for record in records:
        name = safe_relative(record["relative_path"]).as_posix()
        key = os.path.normcase(name)
        if key in expected:
            raise ValueError(f"colliding photo path: {name}")
        expected[key] = (name, record)
    actual = {}
    for path in qa.regular_files(folder):
        name = path.relative_to(folder).as_posix()
        key = os.path.normcase(name)
        if key in actual or key not in expected:
            raise ValueError(f"unexpected or duplicate source file: {path}")
        actual[key] = path
    if set(actual) != set(expected) or not actual:
        raise ValueError("photo membership differs from manifest")
    result = {}
    for key, (name, record) in expected.items():
        found = qa.file_record(actual[key], folder)
        if any(found[k] != record[k] for k in ("sha256", "size", "mtime_ns")):
            raise ValueError(f"photo changed: {actual[key]}")
        result[name] = record
    return result


def make_subset(campaign, name, paths):
    root = qa.assert_campaign_path(campaign)
    data = qa.load_campaign(root)
    qa.validate_campaign_membership(data)
    base = root / "subsets" / qa.safe_name(name)
    folder = base / "images"
    if regular_path(base) != base or base.exists():
        raise ValueError("subset must be new and isolated")
    records = qa.validate_members(data, [regular_path(p) for p in paths])
    keys = [os.path.normcase(safe_relative(r["relative_path"]).as_posix()) for r in records]
    if len(set(keys)) != len(keys):
        raise ValueError("subset relative paths collide")
    folder.mkdir(parents=True, exist_ok=False)
    for record in records:
        target = folder / safe_relative(record["relative_path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(record["path"], target)
    exact_members(folder, records)
    manifest = {"schema": 1, "campaign_digest": data["manifest_digest"], "records": records,
                "digest": qa.json_digest(records)}
    qa.atomic_json(base / "SUBSET.json", manifest)
    return folder


def folder_members(campaign, data, folder):
    album = regular_path(data["album"])
    if folder == album:
        return exact_members(folder, data["album_manifest"])
    if folder.parent.parent != campaign / "subsets" or folder.name != "images":
        raise ValueError("invalid subset path")
    qa.safe_name(folder.parent.name)
    manifest = qa.read_json(folder.parent / "SUBSET.json")
    records = manifest["records"]
    if (manifest.get("schema") != 1 or manifest.get("campaign_digest") != data["manifest_digest"]
            or manifest.get("digest") != qa.json_digest(records)
            or records != qa.validate_members(data, [r["path"] for r in records])):
        raise ValueError("invalid subset manifest")
    return exact_members(folder, records)


def parse_args(argv, *, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--campaign", type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--mode", choices=("standard", "cautious"), default="standard")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--warm", action="store_true")
    group.add_argument("--reclassify-from")
    # Library callers need a uniform ValueError, CLI still exits nonzero.
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        raise ValueError("invalid photo run arguments") from exc
    args.folder, args.output = regular_path(args.folder), regular_path(args.output)
    if args.output.is_relative_to(args.folder) or args.output.exists():
        raise ValueError("output must be new and outside source")
    args.run_kind = "warm" if args.warm else "reclassify" if args.reclassify_from else "cold"
    args.parent_result = None
    if not args.campaign:
        if args.profile or args.mode != "standard" or args.run_kind != "cold" or env.get("OTIS_QA_CAMPAIGN"):
            raise ValueError("QA modes require a campaign")
        live = [Path(env[k]) / "OTIS_CULLING" for k in ("LOCALAPPDATA", "APPDATA") if env.get(k)]
        if any(args.output.is_relative_to(p.resolve()) for p in live):
            raise ValueError("output inside live profile")
        return args
    args.campaign = qa.assert_campaign_path(args.campaign)
    data = qa.load_campaign(args.campaign)
    qa.validate_campaign_membership(data)
    run = regular_path(env.get("OTIS_QA_RUN", ""))
    if (regular_path(env.get("OTIS_QA_CAMPAIGN", "")) != args.campaign or
            run.parent != args.campaign / "runs" or not run.is_dir()):
        raise ValueError("not the wrapper's current isolated run")
    qa.safe_name(run.name)
    if not args.profile:
        raise ValueError("explicit profile required")
    args.profile = qa.validate_profile_arg(args.campaign, run, regular_path(args.profile))
    if (args.profile != regular_path(env.get("OTIS_QA_PROFILE", "")) or
            args.output != run / "result.json" or not args.profile.is_dir()):
        raise ValueError("profile/output not owned by this run")
    for key, path in (("LOCALAPPDATA", args.profile / "localappdata"), ("APPDATA", args.profile / "appdata"),
                      ("TEMP", run / "temp"), ("TMP", run / "temp"),
                      ("OTIS_CULLING_MODELS", qa.REPO / "models")):
        if regular_path(env.get(key, "")) != path.resolve():
            raise ValueError(f"unsafe environment: {key}")
    args.members = folder_members(args.campaign, data, args.folder)
    args.membership_digest = qa.json_digest(sorted(args.members.items()))
    args.identity = qa.current_identity(data)
    parent_name = env.get("OTIS_QA_PARENT")
    if args.run_kind == "cold":
        if parent_name or list(qa.regular_files(args.profile)):
            raise ValueError("cold profile must be fresh and empty")
    else:
        if not parent_name or (args.warm and args.mode != "standard") or (
            args.reclassify_from and (args.mode != "cautious" or args.reclassify_from != parent_name)):
            raise ValueError("mode requires a fresh clone of standard cold")
        parent, receipt = qa.parent_profile(args.campaign, parent_name, args.identity)
        if (env.get("OTIS_QA_PARENT_RECEIPT_SHA256") != qa.digest(parent / "receipt.json")
                or qa.tree_digest(args.profile) != receipt["profile_digest"]):
            raise ValueError("parent or clone changed")
        result_path = parent / "result.json"
        result = qa.read_json(result_path)
        if (receipt.get("result_sha256") != qa.digest(result_path)
                or result.get("schema_version") != 1 or result.get("completion_status") != "COMPLETE"
                or result.get("mode") != "standard" or result.get("run_kind") != "cold"
                or result.get("identity") != args.identity
                or result.get("membership_digest") != args.membership_digest
                or Path(result["folder"]).resolve() != args.folder
                or result.get("count") != len(args.members) or not result.get("catalog_run_id")
                or terminal_status("COMPLETE", result["rows"], args.members, closed=True) != "COMPLETE"):
            raise ValueError("parent result is incompatible or incomplete")
        args.parent_result = result
    return args


def configure_mode(window, mode):
    profiles = window.profiles
    profiles.store.set_personal_enabled(mode == "cautious")
    profile_mode = "cautious" if mode == "cautious" else "automatic"
    profiles.store.set_default("otis", profile_mode)
    profiles.identifier, profiles.mode = "otis", profile_mode


def frozen_settings(settings, mode):
    """Identify the shipping policy actually selected for this QA run."""
    policy = settings.get("decision_policy") or {}
    params = policy.get("params", {})
    actual = {
        "workflow_version": settings.get("workflow_version"), "profile": policy.get("id"),
        "mode": policy.get("mode"), "policy_version": policy.get("policy_version"),
        "variant_policy_version": policy.get("variant_policy_version", 0),
        "moment_style": params.get("moment_style"), "burst_gap_s": params.get("burst_gap_s"),
        "quota_strategy": policy.get("quota_strategy"),
        "review_quota_percent": params.get("review_quota_percent"),
    }
    expected = {
        "workflow_version": 3, "profile": "otis", "mode": mode, "policy_version": 1,
        "variant_policy_version": 0, "moment_style": "balanced", "burst_gap_s": 2.0,
        "quota_strategy": "hard" if mode == "standard" else "none", "review_quota_percent": 10,
    }
    if actual != expected:
        raise ValueError(f"Effective settings differ from frozen {mode} policy: {actual}")
    return actual


def light_run_complete(kind, counts, members):
    if kind == "cold":
        return True
    if counts.get("inference_calls") != 0 or counts.get("light_failure"):
        return False
    if kind == "reclassify":
        return True
    return (kind == "warm" and counts.get("cache_misses") == 0
            and counts.get("cache_hits", 0) >= len(members)
            and set(counts.get("raw_hit_files", ())) == set(members))


def dispatch(window, args, wait):
    if args.run_kind == "reclassify":
        run_id = args.parent_result["catalog_run_id"]
        entry = next((e for e in window.session_catalog.list_runs() if e.run_id == run_id), None)
        if entry is None:
            return "NEEDS_INFERENCE"
        window.reopen_history_entry(entry)
        if not wait(lambda: not getattr(window, "_history_loading", False)
                    and not window._active_workers(include_source_card=True), "history"):
            return "NEEDS_INFERENCE"
        if window.last_error or window._active_catalog_run_id != run_id or window._history_stale_ids:
            return "NEEDS_INFERENCE"
        configure_mode(window, args.mode)
        return "COMPLETE" if window.refilter_saved_run() else "NEEDS_INFERENCE"
    configure_mode(window, args.mode)
    window.set_source_folder(args.folder)
    window.start_analysis(resume_cached=args.run_kind == "warm", force_cold=args.run_kind == "cold")
    if wait(lambda: window.analysis_finished and not window._active_workers(include_source_card=True), "analysis"):
        return "COMPLETE"
    return "FAILED" if window.last_error else "ANALYSIS_TIMEOUT"


def terminal_status(status, rows, members, *, closed):
    if not closed:
        return "EXIT_TIMEOUT"
    if status != "COMPLETE":
        return status
    actual = [r["file"] for r in rows]
    if len(actual) != len(set(actual)) or set(actual) != set(members):
        return "INCOMPLETE"
    return "COMPLETE"


def validate_result(result, campaign, identity, *, require_model_health=False):
    """Independently check the final payload before the watchdog issues PASS."""
    try:
        data = qa.load_campaign(campaign)
        qa.validate_campaign_membership(data)
        folder = regular_path(result["folder"])
        members = folder_members(Path(campaign), data, folder)
        if require_model_health:
            from otis_culling.models.health import validate_health_receipt
            if (frozen_settings(result["settings"], result["mode"]) != result.get("effective_policy")
                    or not validate_health_receipt(result.get("model_health"), data["model_manifest"])
                    or result.get("runtime_model_problems") != []):
                return False
        return (result.get("schema_version") == 1
                and result.get("identity") == identity
                and result.get("membership_digest") == qa.json_digest(sorted(members.items()))
                and result.get("completion_status") == "COMPLETE"
                and result.get("clean_close") is True
                and bool(result.get("catalog_run_id"))
                and isinstance(result.get("settings"), dict)
                and result.get("count") == len(members)
                and result.get("mode") in ("standard", "cautious")
                and result.get("run_kind") in ("cold", "warm", "reclassify")
                and (result["run_kind"] == "cold" or (
                    result.get("inference_calls") == 0
                    and light_run_complete(result["run_kind"], result.get("measurements") or {}, members)))
                and (result["run_kind"] != "warm" or result["mode"] == "standard")
                and (result["run_kind"] != "reclassify" or
                     (result["mode"] == "cautious" and result.get("inference_calls") == 0))
                and terminal_status("COMPLETE", result["rows"], members, closed=True) == "COMPLETE")
    except (OSError, ValueError, KeyError, TypeError):
        return False


class Measurements:
    """Observe actual call boundaries; don't replace decisions or model outputs."""
    def __init__(self, run_kind="cold", mode=None):
        self.run_kind = run_kind
        self.mode = mode
        self.light_failure = None
        self.raw_hit_files = set()
        self.calls = Counter()
        self.seconds = Counter()
        self.providers = set()
        self.lock = threading.Lock()
        self.local = threading.local()

    def block(self, reason):
        name = getattr(self.local, "file", None)
        message = f"NEEDS_INFERENCE: {reason}" + (f" ({name})" if name else "")
        with self.lock:
            if self.light_failure is None:
                self.light_failure = message
        raise RuntimeError(message)

    def guard_warm_cache(self, stack, store_type, stream):
        # The engine converts individual read errors into per-photo diagnostics.
        # Escape at the stream boundary before any further asset is visited.
        analyze = stream.analyze_asset
        @wraps(analyze)
        def cached_asset(asset, *args, **kwargs):
            previous = getattr(self.local, "file", None)
            self.local.file = asset.relative_path
            try:
                store = kwargs.get("checkpoint_store")
                if not getattr(store, "raw_observations_configured", False):
                    self.block("raw observation store unavailable")
                result = analyze(asset, *args, **kwargs)
                if self.light_failure:
                    raise RuntimeError(self.light_failure)
                if asset.relative_path not in self.raw_hit_files:
                    self.block("asset completed without a verified raw observation")
                return result
            finally:
                self.local.file = previous
        stack.enter_context(patch.object(stream, "analyze_asset", cached_asset))

        key_for = store_type.observation_key_for
        @wraps(key_for)
        def require_key(*args, **kwargs):
            key = key_for(*args, **kwargs)
            if key is None:
                self.block("raw observation key unavailable")
            return key
        stack.enter_context(patch.object(store_type, "observation_key_for", require_key))

        vector = store_type.get_vector
        @wraps(vector)
        def require_vector(store, digest, model):
            value = vector(store, digest, model)
            if value is None:
                self.block(f"group embedding cache miss: {digest}, {model}")
            return value
        stack.enter_context(patch.object(store_type, "get_vector", require_vector))

    def watch(self, stack, owner, name, category, *, cache=False):
        original = getattr(owner, name)
        @wraps(original)
        def measured(*args, **kwargs):
            start = time.perf_counter()
            previous = getattr(self.local, "probing", False)
            if category == "preflight":
                if self.mode is not None:
                    frozen_settings(json_value(args[0]), self.mode)
                self.local.probing = True
            if self.run_kind != "cold" and not previous and category.startswith("inference_"):
                self.block(category)
            if self.run_kind == "warm" and category == "cache_lookup":
                self.block("legacy checkpoint lookup")
            if self.run_kind == "warm" and category == "decode":
                name = getattr(self.local, "file", None)
                if name and name not in self.raw_hit_files:
                    self.block("pixel decode before verified raw cache hit")
            key = ("probe_" + category if previous and category.startswith("inference_") else category)
            try:
                result = original(*args, **kwargs)
                with self.lock:
                    if cache:
                        self.calls["cache_hit" if result is not None else "cache_miss"] += 1
                    if category == "cache_lookup_raw" and result is not None:
                        self.raw_hit_files.add(args[2].relative_path)
                    session = getattr(args[0], "session", None) if args else None
                    if category.startswith("inference_") and hasattr(session, "get_providers"):
                        self.providers.update(session.get_providers())
                if self.run_kind == "warm" and category == "cache_lookup_raw" and result is None:
                    self.block("raw observation cache miss")
                return result
            finally:
                with self.lock:
                    self.calls[key] += 1
                    self.seconds[key] += time.perf_counter() - start
                self.local.probing = previous
        stack.enter_context(patch.object(owner, name, measured))

    def install(self, stack):
        from otis_culling import engine
        from otis_culling.face import LocalFaceAnalyzer
        from otis_culling.storage.session_catalog import SessionCatalog
        from otis_culling.app import MainWindow
        from otis_culling.models import health
        from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
        from otis_culling.models.embeddings import EmbeddingAdapter
        from otis_culling.models.face_parsing import FaceParser
        from otis_culling.models import variant_landmarks
        from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore
        from otis_culling.workflows import stream_analysis
        for owner, name, category in (
            (health, "worker_health_provider", "preflight"),
            (engine, "load_rgb", "decode"), (engine, "capture_source_fingerprints", "hash"),
            (IsolatedFaceAnalyzer, "analyze", "inference_face"),
            (EmbeddingAdapter, "embed", "inference_embedding"), (FaceParser, "analyze", "inference_parser"),
            (variant_landmarks, "measure_variants", "inference_variant"),
            (stream_analysis, "finalize_groups", "group"),
            (LocalFaceAnalyzer, "analyze", "inference_local_face"),
            (SessionCatalog, "record_run", "db"),
            (MainWindow, "_render_live_updates", "render"),
        ):
            self.watch(stack, owner, name, category)
        if self.run_kind == "warm":
            self.guard_warm_cache(stack, AnalysisCheckpointStore, stream_analysis)
        self.watch(stack, AnalysisCheckpointStore, "get", "cache_lookup", cache=True)
        self.watch(stack, AnalysisCheckpointStore, "get_observation", "cache_lookup_raw", cache=True)

    def result(self, rows):
        return {"calls": dict(self.calls), "seconds": dict(self.seconds),
                "raw_hit_files": sorted(self.raw_hit_files), "light_failure": self.light_failure,
                "inference_calls": sum(n for k, n in self.calls.items() if k.startswith("inference_")),
                "cache_hits": self.calls["cache_hit"], "cache_misses": self.calls["cache_miss"],
                "providers": sorted(self.providers | {r["model_provider"] for r in rows if r.get("model_provider")}),
                "counter_scope": "observed adapter calls, not native kernel invocation count"}


def evaluate(args, profile):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from otis_culling.app import MainWindow

    started = time.perf_counter()
    os.environ["OTIS_CULLING_TIMING_LOG"] = str(args.output.with_suffix(".timing.log"))
    application = QApplication([])
    application.setQuitOnLastWindowClosed(False)
    window = MainWindow(profile, workflow_version=3)
    window.show()
    measure = Measurements(args.run_kind, args.mode if args.campaign else None)
    effective_policy = None
    rows, settings, catalog_id = [], None, None
    model_health, runtime_model_problems = [], []
    status, error, closed = "FAILED", None, False
    analysis_seconds = 0.
    # Reserve time for worker teardown, rehashing the manifest and exporting evidence.
    deadline = args.analysis_deadline if args.campaign else time.perf_counter() + 2400
    def wait(condition, phase):
        next_progress = time.perf_counter() + 10
        while not condition():
            now = time.perf_counter()
            if window.last_error or now >= deadline:
                return False
            if args.campaign and now >= next_progress:
                with measure.lock:
                    observed = {k: v for k, v in measure.calls.items() if k.startswith("inference_")}
                    cache_hits = len(measure.raw_hit_files)
                print(json.dumps(dict(phase=phase, detail=window.phase_label.text(),
                    found=window._found_count, analyzed=window.live_analyzed_count,
                    raw_hit_files=cache_hits, adapter_calls=observed)), flush=True)
                next_progress = now + 10
            application.processEvents()
            time.sleep(.012)
        return True
    with ExitStack() as stack:
        measure.install(stack)
        try:
            analysis_start = time.perf_counter()
            status = dispatch(window, args, wait)
            analysis_seconds = time.perf_counter() - analysis_start
            if status == "COMPLETE":
                catalog_id = window._active_catalog_run_id
                if not catalog_id:
                    status = "INCOMPLETE"
                else:
                    _, saved, snapshot = window.session_catalog.load_run_snapshot(catalog_id)
                    rows = [row_for(item) for item in saved]
                    settings = json_value(snapshot)
                    if args.campaign:
                        effective_policy = frozen_settings(settings, args.mode)
                    if len(rows) != len(window.model.analyses):
                        status = "INCOMPLETE"
            error = window.last_error
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            status = "FAILED"
        finally:
            worker = getattr(window, "_analysis_worker", None)
            model_health = getattr(worker, "model_health", []) if worker else []
            runtime_model_problems = getattr(worker, "runtime_model_problems", []) if worker else []
            if args.run_kind == "reclassify":
                model_health = args.parent_result.get("model_health", [])
            closing = time.perf_counter()
            window.close()
            deadline = closing + 30
            while time.perf_counter() < deadline:
                application.processEvents()
                if window._review_history_closed and not window._active_workers(include_source_card=True):
                    closed = True
                    break
                time.sleep(.012)
            if closed:
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                application.processEvents()
    counts = measure.result(rows)
    if args.campaign and args.run_kind != "cold":
        if measure.light_failure or (status == "COMPLETE" and not light_run_complete(args.run_kind, counts, args.members)):
            error = measure.light_failure or "Verified raw observation coverage or zero-inference check failed"
            status = "NEEDS_INFERENCE"
    if args.campaign:
        status = terminal_status(status, rows, args.members, closed=closed)
        if status == "COMPLETE":
            data = qa.load_campaign(args.campaign)
            if folder_members(args.campaign, data, args.folder) != args.members:
                status = "SOURCE_CHANGED"
    elif not closed:
        status = "EXIT_TIMEOUT"
    if args.campaign:
        result = dict(schema_version=1, folder=str(args.folder), mode=args.mode, run_kind=args.run_kind,
            identity=args.identity, membership_digest=args.membership_digest, count=len(rows), rows=rows,
            catalog_run_id=catalog_id, settings=settings, effective_policy=effective_policy,
            completion_status=status, error=error,
            clean_close=closed, analysis_seconds=analysis_seconds, seconds=analysis_seconds,
            exit_seconds=time.perf_counter()-closing, total_seconds=time.perf_counter()-started,
            model_providers=counts["providers"], measurements=counts,
            model_health=model_health, runtime_model_problems=runtime_model_problems,
            inference_calls=counts["inference_calls"], cache_hits=counts["cache_hits"], cache_misses=counts["cache_misses"])
    else:
        result = dict(folder=str(args.folder), seconds=analysis_seconds, rows=rows,
                      completion_status=status, error=error)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    qa.atomic_json(args.output, result)
    print(f"{status}: {len(rows)} rows in {analysis_seconds:.1f}s -> {args.output}", flush=True)
    return 0 if status == "COMPLETE" else 1


def main(argv=None):
    try:
        process_start = time.perf_counter()
        args = parse_args(sys.argv[1:] if argv is None else argv)
        if args.campaign:
            watchdog_budget = 3600 if args.run_kind == "cold" else 1800
            args.analysis_deadline = process_start + watchdog_budget - 120
            return evaluate(args, args.profile)
        with tempfile.TemporaryDirectory(prefix="otis-eval-") as temp:
            return evaluate(args, Path(temp))
    except (ValueError, OSError, KeyError) as exc:
        print(f"Photo evaluation rejected: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
