"""C29 merge/split planning preserves history and every physical photo member."""
from dataclasses import FrozenInstanceError
from hashlib import sha256
import os

import pytest

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.sources.multi_root import MultiRootService, OrganizationMode, OrganizationSession
from otis_culling.storage.session_catalog import SessionEntry


def make_session(run_id, jpg, name, *, contents=b"jpg", raw=None):
    jpg.mkdir(parents=True)
    photo = jpg / name
    photo.parent.mkdir(parents=True, exist_ok=True)
    photo.write_bytes(contents)
    companions = ()
    if raw is not None:
        raw.mkdir(parents=True)
        raw_file = raw / photo.with_suffix(".CR3").name
        xmp = raw_file.with_suffix(".xmp")
        raw_file.write_bytes(b"raw-" + contents)
        xmp.write_bytes(b"sidecar-" + contents)
        companions = (raw_file, xmp)
    entry = SessionEntry(run_id, jpg, raw, "JPG_PLUS_RAW", 1, 1, 0, "2026-11-20T01:00:00")
    asset = PhotoAsset(run_id + "-asset", photo, jpg, name, companions=companions)
    decision = PhotoDecision(asset.asset_id, revision=3, override=True)
    record = PhotoAnalysis(asset, decision, source_fingerprints=capture_source_fingerprints((photo, *companions)))
    return entry, record


def snapshot(directory):
    return {p.relative_to(directory).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file()}


def test_reordered_merge_keeps_original_run_root_asset_family_and_hashes(tmp_path):
    a = make_session("a", tmp_path / "a-jpg", "one.jpg", raw=tmp_path / "a-raw")
    b = make_session("b", tmp_path / "b-jpg", "two.jpg", contents=b"second")
    before = snapshot(tmp_path)
    inputs = [OrganizationSession.from_saved_run(entry, [record]) for entry, record in (a, b)]
    service = MultiRootService()
    plan = service.prepare_merge_split(inputs)
    assert plan == service.prepare_merge_split(reversed(inputs))
    assert not plan.blocked
    assert plan.run_ids == ("a", "b")
    first = tuple(member for member in plan.members if member.run_id == "a")
    assert {member.root_id for member in first} == {"a:JPG", "a:RAW"}
    assert {member.asset_id for member in first} == {"a-asset"}
    assert len({member.family_id for member in first}) == 1
    assert {member.destination_relative for member in first} == {
        "Gom chung/one.jpg", "Gom chung/one.CR3", "Gom chung/one.xmp"
    }
    assert first[0].sha256 == before["a-jpg/one.jpg"]
    assert snapshot(tmp_path) == before
    with pytest.raises(FrozenInstanceError):
        first[0].asset_id = "changed"


def test_split_by_session_and_media_retains_xmp_family(tmp_path):
    a = make_session("a", tmp_path / "one", "same.jpg", raw=tmp_path / "raw")
    b = make_session("b", tmp_path / "two", "same.jpg", contents=b"second")
    inputs = [OrganizationSession.from_saved_run(entry, [record]) for entry, record in (a, b)]
    service = MultiRootService()
    split = service.prepare_merge_split(inputs, mode=OrganizationMode.SPLIT_SESSIONS)
    assert not split.blocked
    assert {m.destination_relative for m in split.members} == {
        "Phiên-01/same.jpg", "Phiên-01/same.CR3", "Phiên-01/same.xmp", "Phiên-02/same.jpg",
    }

    media = service.prepare_merge_split(inputs[:1], mode=OrganizationMode.SPLIT_MEDIA)
    assert not media.blocked
    assert {m.destination_relative for m in media.members} == {
        "JPG/same.jpg", "RAW/same.CR3", "RAW/same.xmp",
    }
    assert len({m.family_id for m in media.members}) == 1


def test_merge_preflight_flags_case_collisions_content_duplicates_and_folder_conflicts(tmp_path):
    a = make_session("a", tmp_path / "a", "one.jpg")
    b = make_session("b", tmp_path / "b", "ONE.JPG")
    c = make_session("c", tmp_path / "c", "One.jpg/child.jpg", contents=b"different")
    inputs = [OrganizationSession.from_saved_run(entry, [record]) for entry, record in (a, b, c)]
    before = snapshot(tmp_path)
    plan = MultiRootService().prepare_merge_split(inputs)
    assert plan.blocked
    assert {"DESTINATION_COLLISION", "DESTINATION_FILE_FOLDER_COLLISION", "DUPLICATE_CONTENT"} <= {
        issue.code for issue in plan.issues
    }
    assert len(plan.members) == 3
    assert snapshot(tmp_path) == before


def test_changed_asset_same_size_and_mtime_blocks_organization_without_writes(tmp_path):
    entry, record = make_session("a", tmp_path / "one", "same.jpg")
    input_session = OrganizationSession.from_saved_run(entry, [record])
    photo = record.asset.path
    old = photo.stat()
    photo.write_bytes(b"new")
    os.utime(photo, ns=(old.st_atime_ns, old.st_mtime_ns))
    before = snapshot(tmp_path)
    plan = MultiRootService().prepare_merge_split([input_session], mode=OrganizationMode.SPLIT_MEDIA)
    assert plan.blocked
    assert [issue.code for issue in plan.issues] == ["SOURCE_CHANGED"]
    assert snapshot(tmp_path) == before


def test_merge_needs_distinct_saved_sessions(tmp_path):
    entry, record = make_session("a", tmp_path / "one", "same.jpg")
    session = OrganizationSession.from_saved_run(entry, [record])
    service = MultiRootService()
    with pytest.raises(ValueError, match="MERGE_REQUIRES_TWO_SESSIONS"):
        service.prepare_merge_split([session])
    with pytest.raises(ValueError, match="DUPLICATE_SESSION"):
        service.prepare_merge_split([session, session])
