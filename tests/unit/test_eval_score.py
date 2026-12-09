import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.eval.score import score


def test_score_metrics():
    rows = [dict(file="a", outcome="KEEP"), dict(file="b", outcome="REJECT"),
            dict(file="c", outcome="KEEP"), dict(file="d", outcome="REVIEW")]
    labels = [dict(file="a", verdict="KEEP", reason="", group="g1", best="1"),
              dict(file="b", verdict="REJECT", reason="DUPLICATE", group="g1", best=""),
              dict(file="c", verdict="REJECT", reason="EYES_CLOSED", group="", best=""),
              dict(file="d", verdict="KEEP", reason="", group="", best="")]
    result = score(rows, labels, seconds=130.0, baseline_seconds=100.0)
    assert result["keep_correct"] == .5 and result["dup_caught"] == 1.0
    assert result["closed_leak"] == 1.0 and result["rep_agree"] == 1.0
    assert result["review_rate"] == .25 and abs(result["time_ratio"] - 1.3) < 1e-9
