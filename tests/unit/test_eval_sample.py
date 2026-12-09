import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.eval.sample_for_labels import pick_sample


def test_pick_sample_takes_whole_bursts_then_strata():
    rows = [dict(file=f"{i:04}.JPG", captured_at=float(i * 10), outcome="KEEP") for i in range(200)]
    rows += [dict(file="b1.JPG", captured_at=5000.0, outcome="KEEP"),
             dict(file="b2.JPG", captured_at=5001.5, outcome="REJECT")]
    picked = pick_sample(rows)
    assert {"b1.JPG", "b2.JPG"} <= set(picked)
    assert len(picked) == 52  # 2 burst + 50 KEEP (no REVIEW/REJECT left)
    assert picked == sorted(picked, key=lambda f: next(r["captured_at"] for r in rows if r["file"] == f))
