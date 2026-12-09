"""Non-Qt tests for v11.13 V10 preview store (plan 2026-12-08-otis-v11-13-refilter-v10-previews)."""
import hashlib
import sqlite3
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

from otis_culling.storage import v10_preview_store as vps


def png(seed, size=(64, 48)):
    rgb = np.random.default_rng(seed).integers(0, 256, (size[1], size[0], 3), dtype=np.uint8)
    out = BytesIO()
    Image.fromarray(rgb).save(out, format="PNG")
    return out.getvalue()


def row(name, sha="a" * 64, companions=()):
    path = Path(f"C:/x/{name}.JPG")
    comps = tuple(Path(f"C:/x/{name}{suffix}") for suffix, _ in companions)
    fps = {str(path): {"sha256": sha}}
    fps.update({str(p): {"sha256": s} for p, (_, s) in zip(comps, companions)})
    asset = SimpleNamespace(path=path, companions=comps, asset_id=name)
    return SimpleNamespace(asset=asset, source_fingerprints=fps)


def test_put_get_roundtrip_verifies_sha():
    db = sqlite3.connect(":memory:")
    store = vps.V10PreviewStore(db, create=True)
    data = {"k1": png(1), "k2": png(2)}
    stats = store.put_many(data)
    assert stats["stored"] == 2 and stats["bytes"] == sum(map(len, data.values())) and stats["evicted"] == 0
    assert store.get("k1") == data["k1"] and store.get("k2") == data["k2"]
    assert store.get("missing") is None and store.get(None) is None
    stored = db.execute("SELECT png_sha256, bytes FROM v10_preview_v1 WHERE source_key='k1'").fetchone()
    assert stored == (hashlib.sha256(data["k1"]).hexdigest(), len(data["k1"]))


def test_readonly_missing_table_returns_none(tmp_path):
    path = tmp_path / "run.db"
    sqlite3.connect(path).close()
    ro = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    store = vps.V10PreviewStore(ro, create=False)
    assert store.get("k1") is None
    assert ro.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0   # nothing created
    assert vps.V10PreviewStore(None, create=False).get("k1") is None


def test_corrupt_row_is_missing():
    db = sqlite3.connect(":memory:")
    store = vps.V10PreviewStore(db, create=True)
    good = png(3)
    store.put_many({"k": good, "big": good})
    db.execute("UPDATE v10_preview_v1 SET png=? WHERE source_key='k'", (good[:-5] + b"xxxxx",))
    db.execute("UPDATE v10_preview_v1 SET bytes=? WHERE source_key='big'", (vps.MAX_PNG_BYTES + 1,))
    assert store.get("k") is None and store.get("big") is None


def test_cap_evicts_oldest():
    db = sqlite3.connect(":memory:")
    first, second, third = png(4), png(5), png(6)
    store = vps.V10PreviewStore(db, create=True, max_bytes=len(first) + len(second) + 10)
    assert store.put_many({"a": first})["evicted"] == 0
    assert store.put_many({"b": second})["evicted"] == 0
    stats = store.put_many({"c": third})
    assert stats["evicted"] == 1
    assert store.get("a") is None and store.get("b") == second and store.get("c") == third


def test_key_requires_full_family_digest():
    jpg = row("DSC1")
    pair = row("DSC1", companions=((".ARW", "b" * 64),))
    other = row("DSC1", companions=((".ARW", "c" * 64),))
    keys = {vps.preview_key(r) for r in (jpg, pair, other)}
    assert len(keys) == 3 and all(isinstance(k, str) and len(k) == 64 for k in keys)
    assert vps.preview_key(row("DSC1")) == vps.preview_key(jpg)
    missing = row("DSC2")
    missing.source_fingerprints = {}
    assert vps.preview_key(missing) is None
