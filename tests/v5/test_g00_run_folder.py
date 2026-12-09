"""G0.4: isolated photo-run contract, no real album/model inference."""
from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import qa_v5 as qa
from tools.eval import run_folder as rf


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    root = tmp_path / "qa" / ("b" * 32)
    (root / "runs").mkdir(parents=True)
    monkeypatch.setattr(qa, "QA_ROOT", root.parent)
    album = tmp_path / "album"
    (album / "1").mkdir(parents=True)
    originals = [album / "1" / f"p{i}.jpg" for i in (1, 2)]
    for i, path in enumerate(originals):
        path.write_bytes(f"synthetic {i}".encode())
    extras = tmp_path / "extras"
    extras.mkdir()
    extra = extras / "extra.jpg"
    extra.write_bytes(b"extra")
    data = {"schema": 1, "root": str(root), "repo": str(qa.REPO),
            "album": str(album), "album_manifest": [qa.file_record(p, album) for p in originals],
            "extra_three_manifest": [qa.file_record(extra, extras)], "model_manifest": [],
            "profile_root": str(root / "runs")}
    data["manifest_digest"] = qa.manifest_digest(data)
    qa.atomic_json(root / "CAMPAIGN.json", data)
    # Only the production count and live model manifest are substituted in this fixture.
    monkeypatch.setattr(qa, "validate_campaign_membership", lambda d: None)
    ident = {"git_head": "test-revision", "source_digest": "test-source",
             "manifest_digest": data["manifest_digest"], "model_digest": qa.json_digest([])}
    monkeypatch.setattr(qa, "current_identity", lambda d: dict(ident))
    return root, album, originals, extra, data


def args_for(campaign, name, *, reuse=None, mode="standard", extra=(), folder=None):
    root, album, *_ = campaign
    run, env, _ = qa.prepare_run(root, name, reuse=reuse)
    argv = [str(folder or album), str(run / "result.json"), "--campaign", str(root),
            "--mode", mode, "--profile", str(run / "profile"), *extra]
    return argv, run, env


def test_parse_isolated_cold_and_paths(campaign):
    argv, run, env = args_for(campaign, "cold")
    parsed = rf.parse_args(argv, env=env)
    assert parsed.profile == run / "profile"
    assert parsed.output == run / "result.json"
    assert sorted(parsed.members) == ["1/p1.jpg", "1/p2.jpg"]
    for output in (campaign[1]/"result.json", run.parent/"outside.json"):
        bad = argv.copy()
        bad[1] = str(output)
        with pytest.raises(ValueError):
            rf.parse_args(bad, env=env)
    bad = argv.copy()
    bad[-1] = str(run.parent/"outside-profile")
    with pytest.raises(ValueError):
        rf.parse_args(bad, env=env)
    (run/"profile"/"old-cache").write_bytes(b"stale")
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)


def test_wrong_source_and_membership(campaign):
    argv, run, env = args_for(campaign, "wrong")
    bad = argv.copy()
    bad[0] = str(campaign[3].parent)
    with pytest.raises(ValueError):
        rf.parse_args(bad, env=env)
    (campaign[1]/"unknown.jpg").write_bytes(b"outside")
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)
    (campaign[1]/"unknown.jpg").unlink()
    campaign[2][0].write_bytes(b"changed")
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)


def test_explicit_subset_copy_and_tamper(campaign):
    root, album, photos, extra, data = campaign
    with pytest.raises(ValueError):
        rf.make_subset(root, "../bad", photos)
    with pytest.raises(ValueError):
        rf.make_subset(root, "wrong", [extra.parent/"fourth.jpg"])
    folder = rf.make_subset(root, "allowed", [photos[0], extra])
    assert (folder/"1/p1.jpg").read_bytes() == photos[0].read_bytes()
    assert (folder/"extra.jpg").read_bytes() == extra.read_bytes()
    argv, run, env = args_for(campaign, "subset", folder=folder)
    parsed = rf.parse_args(argv, env=env)
    assert sorted(parsed.members) == ["1/p1.jpg", "extra.jpg"]
    (folder/"extra.jpg").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)


def seed_parent(campaign, name="std-cold", mode="standard", kind="cold"):
    root, album, _, _, data = campaign
    argv, run, env = args_for(campaign, name)
    parsed = rf.parse_args(argv, env=env)
    (run/"profile"/"cache.db").write_bytes(b"fresh")
    result = {"schema_version": 1, "completion_status": "COMPLETE",
              "mode": mode, "run_kind": kind, "catalog_run_id": "catalog-123",
              "folder": str(album.resolve()), "identity": parsed.identity,
              "membership_digest": parsed.membership_digest, "count": len(parsed.members),
              "rows": [{"file": n} for n in parsed.members]}
    qa.atomic_json(run/"result.json", result)
    receipt = {"name": name, "status": "PASS", "pass": True, "exit_code": 0,
               "remaining_owned_pids": [], "identity": parsed.identity,
               "profile_digest": qa.tree_digest(run/"profile"),
               "result_sha256": qa.digest(run/"result.json")}
    qa.atomic_json(run/"receipt.json", receipt)
    return run, receipt


def test_warm_requires_fresh_standard_clone(campaign):
    argv, _, env = args_for(campaign, "no-parent", extra=("--warm",))
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)
    parent, receipt = seed_parent(campaign)
    argv, run, env = args_for(campaign, "warm", reuse=parent.name, extra=("--warm",))
    parsed = rf.parse_args(argv, env=env)
    assert parsed.parent_result["catalog_run_id"] == "catalog-123"
    (run/"profile/cache.db").write_bytes(b"changed")
    assert qa.tree_digest(parent/"profile") == receipt["profile_digest"]
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)
    parent2, _ = seed_parent(campaign, "cautious-parent", mode="cautious", kind="reclassify")
    argv, _, env = args_for(campaign, "badwarm", reuse=parent2.name, extra=("--warm",))
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)


def test_reclassify_parent_identity_and_corrupt_json(campaign):
    parent, receipt = seed_parent(campaign)
    argv, _, env = args_for(campaign, "reclassify", reuse=parent.name, mode="cautious",
                            extra=("--reclassify-from", parent.name))
    assert rf.parse_args(argv, env=env).parent_result["catalog_run_id"] == "catalog-123"
    with pytest.raises(ValueError):
        rf.parse_args(argv + ["--warm"], env=env)
    with pytest.raises(ValueError):
        rf.parse_args(argv[:-1] + ["../escape"], env=env)
    (parent/"result.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(ValueError):
        rf.parse_args(argv, env=env)
    receipt["identity"] = dict(receipt["identity"], git_head="wrong")
    qa.atomic_json(parent/"receipt.json", receipt)
    with pytest.raises(ValueError):
        qa.prepare_run(campaign[0], "stale", reuse=parent.name)


class FakeWindow:
    def __init__(self, refilter=True):
        self.calls = []
        self.analysis_finished = True
        self.last_error = None
        self.profiles = SimpleNamespace(store=SimpleNamespace(
            set_personal_enabled=lambda enabled:self.calls.append(("personal",enabled)),
            set_default=lambda i,m:self.calls.append(("default",i,m))))
        self.entry = SimpleNamespace(run_id="catalog-123")
        self.session_catalog = SimpleNamespace(list_runs=lambda:[self.entry])
        self._active_catalog_run_id = self.entry.run_id
        self._history_stale_ids = set()
        self.refilter = refilter

    def _active_workers(self, **kw): return []
    def set_source_folder(self, folder): self.calls.append(("folder",folder))
    def start_analysis(self, **kw): self.calls.append(("start",kw))
    def reopen_history_entry(self, entry): self.calls.append(("open",entry.run_id))
    def refilter_saved_run(self):
        self.calls.append(("refilter",))
        return self.refilter


@pytest.mark.parametrize("kind", ["cold", "warm", "reclassify"])
def test_dispatch_modes_without_inference(kind):
    w = FakeWindow()
    a = SimpleNamespace(folder=Path("test"), mode="cautious" if kind=="reclassify" else "standard",
                        run_kind=kind, parent_result={"catalog_run_id":"catalog-123"})
    result = rf.dispatch(w, a, lambda condition, phase: condition())
    assert result == "COMPLETE"
    starts = [c for c in w.calls if c[0]=="start"]
    if kind == "reclassify":
        assert not starts and ("open","catalog-123") in w.calls and ("refilter",) in w.calls
        assert ("personal",True) in w.calls and ("default","otis","cautious") in w.calls
        w = FakeWindow(refilter=False)
        assert rf.dispatch(w,a,lambda condition,phase:condition()) == "NEEDS_INFERENCE"
        assert not any(c[0]=="start" for c in w.calls)
    else:
        assert starts == [("start", {"resume_cached": kind == "warm", "force_cold": kind == "cold"})]
        assert ("personal",False) in w.calls


def test_terminal_count_and_exit_not_faked():
    members = {"1/p1.jpg": {}, "1/p2.jpg": {}}
    rows = [{"file":"1/p1.jpg"},{"file":"1/p2.jpg"}]
    assert rf.terminal_status("COMPLETE", rows, members, closed=True) == "COMPLETE"
    assert rf.terminal_status("COMPLETE", rows[:1], members, closed=True) == "INCOMPLETE"
    assert rf.terminal_status("COMPLETE", [rows[0],rows[0]], members, closed=True) == "INCOMPLETE"
    assert rf.terminal_status("COMPLETE", rows, members, closed=False) == "EXIT_TIMEOUT"
    assert rf.terminal_status("NEEDS_INFERENCE", rows, members, closed=True) == "NEEDS_INFERENCE"


def test_reject_incomplete_photo_result(campaign):
    argv, run, env = args_for(campaign, "actual")
    parsed = rf.parse_args(argv, env=env)
    result = {"schema_version": 1, "completion_status": "COMPLETE", "clean_close": True,
              "mode": "standard", "run_kind": "cold", "catalog_run_id": "catalog-123",
              "folder": str(parsed.folder), "identity": parsed.identity,
              "membership_digest": parsed.membership_digest, "count": len(parsed.members),
              "rows": [{"file": n} for n in parsed.members],
              "settings": {"workflow_version": 3}, "inference_calls": 1}
    assert rf.validate_result(result, campaign[0], parsed.identity)
    for mutation in ({"clean_close": False}, {"count": 999}, {"rows": [{"file": "outside.jpg"}]},
                     {"identity": {}}, {"catalog_run_id": None},
                     {"mode": "cautious", "run_kind": "reclassify"}):
        assert not rf.validate_result(dict(result, **mutation), campaign[0], parsed.identity)


def test_measurements_observe_cache_and_calls():
    from contextlib import ExitStack
    class Adapter:
        def get(self, hit):
            return object() if hit else None
        def infer(self):
            return "real output"
    measure = rf.Measurements()
    with ExitStack() as stack:
        measure.watch(stack, Adapter, "get", "cache_lookup", cache=True)
        measure.watch(stack, Adapter, "infer", "inference_test")
        a = Adapter()
        assert a.get(True) is not None and a.get(False) is None
        assert a.infer() == "real output"
    r = measure.result([])
    assert (r["cache_hits"], r["cache_misses"], r["inference_calls"]) == (1, 1, 1)
    assert r["seconds"]["inference_test"] >= 0
