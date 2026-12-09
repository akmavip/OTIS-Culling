"""Isolated Windows QA campaign and actual-exit receipts for OTIS V5."""
from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import hashlib
import importlib.metadata as metadata
import json
import multiprocessing
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import psutil

REPO = Path(__file__).resolve().parents[1]
QA_ROOT = REPO.parent / "OTIS_QA_V5"
IMAGE_ROOT = REPO.parent / "OTIS_Culling_HANDOFF_RC4" / "Image"
ALBUM = IMAGE_ROOT / "1-20261118T151137Z-1-002"
EXTRA = IMAGE_ROOT / "2-20261118T151140Z-1-002" / "2"
EXTRA_NAMES = ("DSC04607.JPG", "DSC04616.JPG", "DSC04617.JPG")
NAME = re.compile(r"[A-Za-z0-9_-]+\Z")
CAMPAIGN_NAME = re.compile(r"[0-9a-f]{32}\Z")
CRASH_CODES = {0xc0000005, 0xc000001d, 0xc0000409, 0xc00000fd, 0x80000003}


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def atomic_json(path, data):
    path = Path(path)
    temp = path.with_name(path.name + ".partial")
    with temp.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    # A Windows reader that opened the previous snapshot without delete
    # sharing can briefly prevent an atomic replacement.
    for attempt in range(20):
        try:
            temp.replace(path)
            return
        except PermissionError as exc:
            if attempt == 19 or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(.05)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def reparse(path):
    return Path(path).is_symlink() or Path(path).is_junction()


def file_record(path, root):
    path = Path(path)
    if reparse(path) or not path.is_file():
        raise ValueError(f"not a regular file: {path}")
    path = path.resolve(strict=True)
    root = Path(root).resolve(strict=True)
    relative = path.relative_to(root).as_posix()
    before = path.stat()
    sha = digest(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"file changed while hashing: {path}")
    return {"path": str(path), "relative_path": relative, "sha256": sha,
            "size": after.st_size, "mtime_ns": after.st_mtime_ns}


def regular_files(root):
    root = Path(root)
    if reparse(root) or not root.is_dir():
        raise ValueError(f"not a regular directory: {root}")
    for parent, dirs, files in os.walk(root, followlinks=False):
        parent = Path(parent)
        for name in dirs + files:
            if reparse(parent / name):
                raise ValueError(f"reparse point in QA tree: {parent / name}")
        for name in sorted(files):
            yield parent / name


def tree_digest(root):
    root = Path(root)
    return json_digest(sorted(
        (p.relative_to(root).as_posix(), digest(p)) for p in regular_files(root)))


def model_manifest():
    return [file_record(p, REPO) for root in (REPO / "models", REPO / "assets/models")
            for p in sorted(regular_files(root))]


def manifest_digest(data):
    return json_digest({k: data[k] for k in (
        "album_manifest", "extra_three_manifest", "model_manifest")})


def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args],
                                   encoding="utf-8", errors="strict").strip()


def source_digest():
    # Include uncommitted implementation during TDD, without hashing the live EXE each run.
    paths = list(regular_files(REPO / "src"))
    paths += [p for p in regular_files(REPO / "tools") if p.suffix in (".py", ".ps1")]
    paths += [REPO / "pyproject.toml", REPO / "requirements-windows-build.txt",
              REPO / "OTIS_CULLING.spec"]
    return json_digest(sorted((p.relative_to(REPO).as_posix(), digest(p))
                              for p in paths if p.suffix != ".pyc"))


def current_identity(data):
    return {"git_head": git("rev-parse", "HEAD"), "source_digest": source_digest(),
            "manifest_digest": data["manifest_digest"],
            "model_digest": json_digest(model_manifest())}


def assert_campaign_path(path):
    raw = Path(path)
    root = raw.resolve()
    if (root.parent != QA_ROOT.resolve() or not CAMPAIGN_NAME.fullmatch(root.name)
            or reparse(raw) or reparse(QA_ROOT)):
        raise ValueError("campaign must be an isolated UUID directory under OTIS_QA_V5")
    return root


def init_campaign(output_dir, album):
    root = assert_campaign_path(output_dir)
    if root.exists() or Path(album).resolve() != ALBUM.resolve():
        raise ValueError("new campaign and exact approved album required")
    album = ALBUM.resolve(strict=True)
    images = sorted(p for p in regular_files(album) if p.suffix.lower() in (".jpg", ".jpeg"))
    if len(images) != 844:
        raise ValueError(f"expected 844 JPG, found {len(images)}")
    if any(p.resolve().is_relative_to(root) for p in images):
        raise ValueError("source inside QA root")
    lock = {}
    for line in (REPO / "requirements-windows-build.txt").read_text().splitlines():
        if "==" in line and not line.startswith("#"):
            name, version = line.split("==")
            actual = metadata.version(name)
            if actual != version:
                raise ValueError(f"dependency mismatch: {name} {actual} != {version}")
            lock[name] = actual
    models = model_manifest()
    if len([p for p in models if Path(p["path"]).parent == REPO / "models"]) != 8:
        raise ValueError("expected eight sidecar model files")
    data = {"schema": 1, "root": str(root), "repo": str(REPO), "created_utc": now(),
            "git_head": git("rev-parse", "HEAD"), "branch": git("branch", "--show-current"),
            "git_status": git("status", "--short"), "git_diff_sha256": json_digest(git("diff", "HEAD")),
            "album": str(album), "album_manifest": [file_record(p, album) for p in images],
            "extra_three_manifest": [file_record(EXTRA / name, EXTRA) for name in EXTRA_NAMES],
            "model_manifest": models, "profile_root": str(root / "runs"),
            "exe": file_record(REPO / "OTIS_CULLING.exe", REPO),
            "platform": platform.platform(), "machine": platform.machine(),
            "python": platform.python_version(), "versions": lock,
            "cpu_count": psutil.cpu_count(), "ram_bytes": psutil.virtual_memory().total,
            "disk_free_bytes": shutil.disk_usage(REPO).free}
    data["manifest_digest"] = manifest_digest(data)
    data["identity"] = current_identity(data)
    root.mkdir(parents=True, exist_ok=False)
    (root / "runs").mkdir()
    atomic_json(root / "CAMPAIGN.json", data)
    (root / "RUNS.md").write_text(f"# V5 QA campaign\n\n{root}\n\nCreated {now()}\n",
                                  encoding="utf-8")
    return data


def validate_campaign_membership(data):
    if Path(data["album"]).resolve() != ALBUM.resolve():
        raise ValueError("campaign does not use the approved album")
    photos = data["album_manifest"]
    extras = data["extra_three_manifest"]
    paths = [Path(r["path"]).resolve() for r in photos]
    if (len(paths) != 844 or len(set(paths)) != 844 or
            any(not p.is_relative_to(ALBUM.resolve()) or p.suffix.lower() not in (".jpg", ".jpeg")
                for p in paths)):
        raise ValueError("campaign album membership invalid")
    if len(extras) != 3 or {Path(r["path"]).resolve() for r in extras} != {
            (EXTRA / n).resolve() for n in EXTRA_NAMES}:
        raise ValueError("campaign exception membership invalid")
    if len(data["model_manifest"]) < 9:
        raise ValueError("campaign model manifest is incomplete")


def load_campaign(path):
    root = assert_campaign_path(path)
    data = read_json(root / "CAMPAIGN.json")
    if (data.get("schema") != 1 or Path(data["root"]).resolve() != root
            or Path(data["repo"]).resolve() != REPO
            or Path(data["profile_root"]).resolve() != root / "runs"
            or data.get("manifest_digest") != manifest_digest(data)):
        raise ValueError("invalid campaign identity")
    if reparse(root / "runs") or not (root / "runs").is_dir():
        raise ValueError("invalid campaign runs directory")
    return data


def validate_members(data, paths):
    allowed = {os.path.normcase(str(Path(r["path"]).resolve())): r
               for r in data["album_manifest"] + data["extra_three_manifest"]}
    result, seen = [], set()
    for path in paths:
        path = Path(path)
        key = os.path.normcase(str(path.resolve()))
        if reparse(path) or key not in allowed or key in seen:
            raise ValueError(f"outside allowlist or duplicate: {path}")
        original = allowed[key]
        actual = file_record(path, Path(original["path"]).parent)
        if any(actual[k] != original[k] for k in ("sha256", "size", "mtime_ns")):
            raise ValueError(f"source changed: {path}")
        result.append(original)
        seen.add(key)
    if not result:
        raise ValueError("empty source membership")
    return result


def validate_profile_arg(campaign, run, profile):
    root = assert_campaign_path(campaign)
    run, profile = Path(run).resolve(), Path(profile).resolve()
    if run.parent != root / "runs" or profile != run / "profile":
        raise ValueError("profile must be this run's isolated profile")
    return profile


def safe_name(value):
    if not NAME.fullmatch(value):
        raise ValueError(f"invalid run name: {value}")
    return value


def parent_profile(root, name, identity):
    parent = root / "runs" / safe_name(name)
    if reparse(parent) or reparse(parent / "profile"):
        raise ValueError("reparse parent")
    receipt = read_json(parent / "receipt.json")
    if (receipt.get("name") != name or receipt.get("status") != "PASS"
            or receipt.get("pass") is not True or receipt.get("exit_code") != 0
            or receipt.get("remaining_owned_pids") != []
            or receipt.get("identity") != identity
            or receipt.get("profile_digest") != tree_digest(parent / "profile")):
        raise ValueError("parent is stale, changed, incomplete or not PASS")
    return parent, receipt


def prepare_run(campaign, name, *, reuse=None, unit=False, native=False):
    data = load_campaign(campaign)
    root = Path(data["root"])
    run = root / "runs" / safe_name(name)
    if run.exists() or reparse(run):
        raise ValueError(f"run already exists: {run}")
    identity = current_identity(data)
    # Model bytes are pinned for the campaign, not merely for one run.
    if identity["model_digest"] != json_digest(data["model_manifest"]):
        # Synthetic tests can construct an empty manifest, but CLI init always pins actual files.
        if data["model_manifest"]:
            raise ValueError("campaign model identity changed")
    source = {}
    parent = None
    if reuse:
        if unit or name == reuse:
            raise ValueError("invalid profile reuse")
        parent, receipt = parent_profile(root, reuse, identity)
        source = {"parent": reuse, "parent_receipt_sha256": digest(parent / "receipt.json"),
                  "parent_profile_digest": receipt["profile_digest"]}
    run.mkdir(exist_ok=False)
    profile = run / "profile"
    if parent:
        shutil.copytree(parent / "profile", profile)
        if tree_digest(profile) != source["parent_profile_digest"]:
            raise ValueError("profile clone not identical")
    else:
        profile.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OTIS_", "PYTEST_")) and k != "PYTHONHOME"}
    env.update(PYTHONPATH=os.pathsep.join((str(REPO / "src"), str(REPO))),
               PYTHONUTF8="1", PYTHONFAULTHANDLER="1",
               OTIS_QA_CAMPAIGN=str(root), OTIS_QA_RUN=str(run), OTIS_QA_PROFILE=str(profile))
    if parent:
        env.update(OTIS_QA_PARENT=reuse, OTIS_QA_PARENT_RECEIPT_SHA256=source["parent_receipt_sha256"])
    for key, path in {"LOCALAPPDATA": profile / "localappdata", "APPDATA": profile / "appdata",
                      "TEMP": run / "temp", "TMP": run / "temp"}.items():
        path.mkdir(exist_ok=True)
        if reparse(path) or not path.resolve().is_relative_to(run):
            raise ValueError("unsafe child storage root")
        env[key] = str(path)
    model_dir = REPO / "models"
    if unit:
        model_dir = run / "empty-models"
        model_dir.mkdir()
    env["OTIS_CULLING_MODELS"] = str(model_dir)
    if not unit:
        env["OTIS_CULLING_GROUP_MODE"] = "dino"
    if native:
        env.pop("QT_QPA_PLATFORM", None)
    else:
        env["QT_QPA_PLATFORM"] = "offscreen"
    return run, env, source


def _alive(proc, created):
    try:
        return proc.create_time() == created and proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _capture_tree(root, owned):
    for process, created in list(owned.values()):
        if not _alive(process, created):
            continue
        try:
            for child in process.children(recursive=True):
                owned.setdefault(child.pid, (child, child.create_time()))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def _remaining(owned):
    return sorted(pid for pid, (p, t) in owned.items() if _alive(p, t))


def _stop_owned(owned):
    # psutil's Windows process handles and create-time checks constrain termination
    # to the observed QA tree. Never search by executable name.
    for signal in ("terminate", "kill"):
        _capture_tree(None, owned)
        processes = []
        for pid, (p, created) in reversed(list(owned.items())):
            if _alive(p, created):
                try:
                    getattr(p, signal)()
                    processes.append(p)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        psutil.wait_procs(processes, timeout=3)
        if not _remaining(owned):
            break


def run_child(argv, env, output_dir, timeout_s, heartbeat_s=10, *, receipt_name="receipt.json"):
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    if timeout_s <= 0 or heartbeat_s <= 0:
        raise ValueError("positive timeout/heartbeat required")
    if receipt_name not in ("receipt.json", "child_receipt.json"):
        raise ValueError("invalid receipt name")
    for name in ("stdout.log", "stderr.log", "receipt.json", "child_receipt.json", "heartbeat.json"):
        if (out / name).exists():
            raise ValueError("refusing to overwrite previous run evidence")
    start, started_utc = time.monotonic(), now()
    owned = {}
    timed_out = False
    status, code, pid, created = "INCOMPLETE", None, None, None
    diagnostic = ""
    peak_rss = 0
    with (out / "stdout.log").open("xb") as stdout, (out / "stderr.log").open("xb") as stderr:
        try:
            child = subprocess.Popen(list(map(str, argv)), env=env, cwd=REPO,
                                     stdout=stdout, stderr=stderr)
            pid = child.pid
            try:
                proc = psutil.Process(pid)
                created = proc.create_time()
                owned[pid] = (proc, created)
            except psutil.NoSuchProcess:
                pass
            next_beat = 0
            while True:
                _capture_tree(None, owned)
                elapsed = time.monotonic() - start
                rss = 0
                for p, t in owned.values():
                    if _alive(p, t):
                        try:
                            rss += p.memory_info().rss
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            pass
                peak_rss = max(peak_rss, rss)
                if elapsed >= next_beat:
                    atomic_json(out / "heartbeat.json", {"pid": pid, "create_time": created,
                        "elapsed_s": elapsed, "stdout_bytes": (out / "stdout.log").stat().st_size,
                        "stderr_bytes": (out / "stderr.log").stat().st_size,
                        "owned_pids": _remaining(owned), "tree_rss": rss})
                    next_beat = elapsed + heartbeat_s
                code = child.poll()
                elapsed = time.monotonic() - start
                if elapsed >= timeout_s:
                    timed_out = True
                    _stop_owned(owned)
                    try:
                        code = child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        diagnostic = "root still alive after bounded cleanup"
                    break
                if code is not None:
                    break
                time.sleep(min(.25, heartbeat_s, timeout_s - elapsed))
            remaining = _remaining(owned)
            if remaining:
                diagnostic = "owned descendants remained after root exit"
                if not timed_out:
                    _stop_owned(owned)
            status = ("TIMEOUT" if timed_out else "INCOMPLETE" if remaining else
                      "PASS" if code == 0 else "CRASH" if code is not None and
                      (code & 0xffffffff) in CRASH_CODES else "FAIL")
        except (OSError, psutil.Error) as exc:
            diagnostic = repr(exc)
            _stop_owned(owned)
    receipt = {"name": out.name, "pid": pid, "create_time": created,
               "argv": list(map(str, argv)), "started_utc": started_utc, "ended_utc": now(),
               "duration_s": time.monotonic() - start, "exit_code": code,
               "status": status, "pass": status == "PASS", "diagnostic": diagnostic,
               "owned_processes": [{"pid": p, "create_time": t} for p, (_, t) in owned.items()],
               "remaining_owned_pids": _remaining(owned), "peak_tree_rss": peak_rss,
               "stdout": str(out / "stdout.log"), "stderr": str(out / "stderr.log"),
               "env_paths": {k: env.get(k) for k in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
                   "OTIS_QA_PROFILE", "OTIS_CULLING_MODELS", "QT_QPA_PLATFORM")}}
    if receipt["remaining_owned_pids"]:
        receipt.update(status="TIMEOUT" if timed_out else "INCOMPLETE", **{"pass": False})
    atomic_json(out / receipt_name, receipt)
    return receipt


class Collection:
    def __init__(self, out):
        self.out = Path(out)
        self.nodeids, self.deselected = [], []

    def pytest_deselected(self, items):
        self.deselected.extend(item.nodeid for item in items)

    def pytest_collection_finish(self, session):
        self.nodeids = [item.nodeid for item in session.items]
        for item in session.items:
            item.user_properties.append(("nodeid", item.nodeid))
        atomic_json(self.out / "inventory.json", {"nodeids": self.nodeids,
                                                 "deselected": self.deselected})


def read_junit(path):
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return {}
    results = {}
    for item in root.iter("testcase"):
        node = next((p.get("value") for p in item.findall("properties/property")
                     if p.get("name") == "nodeid"), None)
        if not node or node in results:
            return {}
        results[node] = ("FAIL" if item.find("failure") is not None or item.find("error") is not None
                         else "SKIP" if item.find("skipped") is not None else "PASS")
    return results


def report_suite(receipts, expected_nodeids):
    expected = set(expected_nodeids)
    counts = Counter(n for r in receipts for n in r.get("nodeids", []))
    results = {}
    for r in receipts:
        for node, status in r.get("results", {}).items():
            if results.get(node) != "FAIL":
                results[node] = status
    missing = sorted(expected - set(results))
    duplicate = sorted(n for n, count in counts.items() if count > 1)
    unexpected = sorted(set(results) - expected)
    skipped = sorted(n for n, s in results.items() if s == "SKIP")
    failed = sorted(n for n, s in results.items() if s != "PASS" and s != "SKIP")
    bad = [r.get("name") for r in receipts if r.get("status") != "PASS" or r.get("pass") is not True]
    return {"missing": missing, "duplicate": duplicate, "unexpected": unexpected,
            "skipped": skipped, "failed": failed, "bad_receipts": bad,
            "passed": sorted(n for n, s in results.items() if s == "PASS"),
            "pass": bool(expected) and not any((missing, duplicate, unexpected, skipped, failed, bad))}


def pytest_child(out, timeout, args):
    import faulthandler
    import pytest
    out = Path(out)
    faulthandler.enable()
    faulthandler.dump_traceback_later(max(1, timeout - 2))
    try:
        return int(pytest.main(["-q", "-p", "no:cacheprovider", "-o", "addopts=",
            "--junitxml=" + str(out / "junit.xml"), "--basetemp=" + str(out / "pytest-temp"),
            *args], plugins=[Collection(out)]))
    finally:
        faulthandler.cancel_dump_traceback_later()


def validate_pytest_args(args):
    forbidden = ("--basetemp", "--junit", "--rootdir", "--confcutdir", "--override-ini",
                 "--config-file", "-c", "-o", "--cache-clear", "--pyargs")
    if any(a == flag or a.startswith(flag + "=") for a in args for flag in forbidden) or any(
            a.startswith(("-o", "-c")) and not a.startswith("--") for a in args):
        raise ValueError("pytest arguments may not override QA isolation or receipt paths")
    expanded = []
    for arg in args:
        if "*" in arg and not arg.startswith("-"):
            matches = sorted(REPO.glob(arg))
            if not matches:
                raise ValueError(f"no test paths match {arg}")
            expanded.extend(str(p.relative_to(REPO)) for p in matches)
        else:
            expanded.append(arg)
    return expanded


def validate_run_args(args, campaign, run):
    for flag, expected in (("--campaign", Path(campaign)), ("--profile", run / "profile")):
        for i, token in enumerate(args):
            if token == flag or token.startswith(flag + "="):
                value = args[i + 1] if token == flag and i + 1 < len(args) else token.partition("=")[2]
                if Path(value).resolve() != expected.resolve():
                    raise ValueError(f"{flag} outside current QA run")
    if args and Path(args[0]).name == "run_folder.py":
        if len(args) < 3 or Path(args[2]).resolve() != run / "result.json":
            raise ValueError("photo result must stay in current QA run")
        for flag in ("--campaign", "--profile"):
            if sum(a == flag or a.startswith(flag + "=") for a in args) != 1:
                raise ValueError(f"real photo runs require exactly one {flag}")


def finalize_receipt(receipt, run, campaign, data, identity, provenance, *, pytest_args=None,
                     require_photo_result=False):
    receipt.update(identity=identity, profile_provenance=provenance,
                   campaign=str(campaign), profile=str(run / "profile"))
    if pytest_args is not None:
        try:
            inventory = read_json(run / "inventory.json")
        except (OSError, ValueError):
            inventory = {}
        nodes = inventory.get("nodeids", [])
        results = read_junit(run / "junit.xml")
        receipt.update(nodeids=nodes, deselected=inventory.get("deselected", []), results=results,
                       junit=str(run / "junit.xml"), collection_only="--collect-only" in pytest_args)
        if receipt["pass"] and (not nodes or len(nodes) != len(set(nodes)) or
                ("--collect-only" not in pytest_args and
                 (set(nodes) != set(results) or any(v != "PASS" for v in results.values())))):
            receipt.update(status="INCOMPLETE", **{"pass": False})
    if current_identity(data) != identity:
        receipt.update(status="INCOMPLETE", **{"pass": False})
        receipt["diagnostic"] += "; source/model identity changed during run"
    # A real photo result must be validated separately by the run_folder contract.
    result_path = run / "result.json"
    if require_photo_result and not result_path.is_file() and receipt["pass"]:
        receipt.update(status="INCOMPLETE", **{"pass": False})
        receipt["diagnostic"] += "; photo result missing"
    if result_path.exists():
        try:
            result = read_json(result_path)
            receipt.update(catalog_run_id=result.get("catalog_run_id"),
                           result_sha256=digest(result_path), settings=result.get("settings"),
                           result_status=result.get("completion_status"),
                           model_health=result.get("model_health"),
                           runtime_model_problems=result.get("runtime_model_problems"))
            valid = result.get("completion_status") == "COMPLETE"
            if valid and require_photo_result:
                sys.path.insert(0, str(REPO))
                from tools.eval.run_folder import validate_result
                valid = validate_result(result, Path(campaign), identity, require_model_health=True)
            if receipt["pass"] and not valid:
                receipt.update(status="INCOMPLETE", **{"pass": False})
                receipt["diagnostic"] += "; invalid photo result contract"
        except (OSError, ValueError):
            receipt.update(status="INCOMPLETE", **{"pass": False})
    probe_path = run / "model_health.json"
    if probe_path.is_file():
        try:
            entries = read_json(probe_path)
            receipt.update(model_health=entries, model_health_sha256=digest(probe_path))
            sys.path.insert(0, str(REPO / "src"))
            from otis_culling.models.health import validate_health_receipt
            if receipt["pass"] and not validate_health_receipt(entries, data["model_manifest"]):
                receipt.update(status="INCOMPLETE", **{"pass": False})
                receipt["diagnostic"] += "; invalid model probe payload"
        except (OSError, ValueError, TypeError, ImportError):
            receipt.update(status="INCOMPLETE", **{"pass": False})
    receipt["profile_digest"] = tree_digest(run / "profile") if receipt["pass"] else None
    atomic_json(run / "receipt.json", receipt)
    with (Path(campaign) / "RUNS.md").open("a", encoding="utf-8") as stream:
        stream.write(f"\n- {now()} {run.name}: {receipt['status']} exit={receipt['exit_code']} "
                     f"receipt=runs/{run.name}/receipt.json\n")
    return receipt


def interactive_desktop():
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.OpenInputDesktop.restype = wintypes.HANDLE
    user.CloseDesktop.argtypes = [wintypes.HANDLE]
    desk = user.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not desk:
        return False
    user.CloseDesktop(desk)
    return True


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "_pytest_child":
        return pytest_child(raw[1], float(raw[2]), raw[3:])
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--output-dir", required=True, type=Path)
    init.add_argument("--album", required=True, type=Path)
    for action in ("pytest", "run"):
        p = commands.add_parser(action)
        p.add_argument("--campaign", required=True, type=Path)
        p.add_argument("--name", required=True)
        p.add_argument("--timeout", required=True, type=float)
        if action == "run":
            p.add_argument("--reuse-profile")
            p.add_argument("--native", action="store_true")
            p.add_argument("--powershell", action="store_true")
        p.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(raw)
    try:
        if args.command == "init":
            data = init_campaign(args.output_dir, args.album)
            print(data["root"], len(data["album_manifest"]), data["manifest_digest"])
            return 0
        campaign = assert_campaign_path(args.campaign)
        data = load_campaign(campaign)
        validate_campaign_membership(data)
        unit = args.command == "pytest"
        native = getattr(args, "native", False)
        if native and not interactive_desktop():
            raise ValueError("NATIVE_E2E_BLOCKED: interactive desktop unavailable")
        identity = current_identity(data)
        child_args = args.args[1:] if args.args[:1] == ["--"] else args.args
        if not child_args or args.timeout <= 0:
            raise ValueError("child arguments and positive timeout required")
        run = campaign / "runs" / safe_name(args.name)
        if unit:
            child_args = validate_pytest_args(child_args)
        else:
            validate_run_args(child_args, campaign, run)
        run, env, provenance = prepare_run(campaign, args.name, reuse=getattr(args, "reuse_profile", None),
                                          unit=unit, native=native)
        if unit:
            cmd = [sys.executable, str(Path(__file__).resolve()), "_pytest_child",
                   str(run), str(args.timeout), *child_args]
        elif args.powershell:
            cmd = ["powershell.exe", "-NoProfile", "-File", *child_args]
        else:
            cmd = [sys.executable, *child_args]
        receipt = run_child(cmd, env, run, args.timeout, receipt_name="child_receipt.json")
        receipt = finalize_receipt(receipt, run, campaign, data, identity, provenance,
                                   pytest_args=child_args if unit else None,
                                   require_photo_result=not unit and Path(child_args[0]).name == "run_folder.py")
        print(f"{run.name}: {receipt['status']} exit={receipt['exit_code']} receipt={run / 'receipt.json'}")
        return 0 if receipt["pass"] else 1
    except (ValueError, OSError, KeyError) as exc:
        print(f"QA rejected: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
