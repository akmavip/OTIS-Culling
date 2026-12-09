import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from v3_records import photo
from tools.eval.run_folder import row_for


def test_row_for_maps_disposition(tmp_path):
    record = photo(tmp_path, "DSC1.JPG", issues=["BLUR"])
    record.quality_evidence["policy_result"] = dict(action="reject", winning="BLUR", rules=[],
                                                    positive_signs=[], moment_action="keep",
                                                    duplicate_action="reject")
    row = row_for(record)
    assert row["file"] == "DSC1.JPG" and row["outcome"] == "REJECT"
    assert row["reason"] == "BLUR" and row["issues"] == ["BLUR"] and row["state"] == ""
