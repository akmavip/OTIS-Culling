"""Isolated headless G5 diagnostic using fresh Standard engine results, never native E2E."""
import argparse
import csv
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools import qa_v5 as qa
from tools.eval.run_folder import folder_members, row_for, json_value


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--campaign",type=Path,required=True)
    args=ap.parse_args()
    campaign=qa.assert_campaign_path(args.campaign)
    run=Path(os.environ["OTIS_QA_RUN"]).resolve()
    if (run.parent!=campaign/"runs" or Path(os.environ["OTIS_QA_CAMPAIGN"]).resolve()!=campaign
            or Path(os.environ["OTIS_QA_PROFILE"]).resolve()!=run/"profile"):
        raise ValueError("fresh QA profile required")
    data=qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    with (campaign/"labels/ai_proposals/controls.csv").open(encoding="utf-8-sig",newline="") as f:
        controls={r["file"] for r in csv.DictReader(f) if r["has_intruder"]=="false"}
    if len(controls)!=20:
        raise ValueError("exact 20 proposed control labels required")
    from otis_culling.core import CullingSettings, disposition
    from otis_culling.otis_profiles import factory_snapshot,snapshot_settings
    from otis_culling.models.health import check_model_health,blocking_problems,runtime_problems
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.models.variant_landmarks import close_variant_worker
    from otis_culling.models.edge_evidence import confirmed_intruder
    from otis_culling.face import default_model_paths
    from otis_culling.engine import analyze_folder
    opts=snapshot_settings(CullingSettings(workflow_version=3),factory_snapshot("standard"))
    health=check_model_health(opts)
    qa.atomic_json(run/"model_health.json",health)
    if blocking_problems(health):
        return 2
    results={}
    failed=[]
    analyzer=IsolatedFaceAnalyzer(*default_model_paths(),opts)
    try:
        for subset,names in (("g21_three",set(qa.EXTRA_NAMES)),("g21_controls",controls)):
            folder=campaign/"subsets"/subset/"images"
            members=folder_members(campaign,data,folder)
            if len(members)!=len(names) or {Path(n).name for n in members}!=names:
                raise ValueError("subset membership mismatch")
            records=analyze_folder(folder,opts,face_analyzer=analyzer,
                on_progress=lambda n,total:print(subset,n,total,flush=True))
            if len(records)!=len(names) or {Path(r.asset.relative_path).name for r in records}!=names:
                raise ValueError("analysis membership mismatch")
            failures=runtime_problems(records,health)
            if failures:
                failed.append({"subset":subset,"runtime_model_problems":failures})
            rows=[]
            for rec in records:
                row=row_for(rec)
                row.update(confirmed_edge=confirmed_intruder(rec,opts),
                           quota_report=rec.quality_evidence.get("quota_report"))
                rows.append(row)
                print(Path(rec.asset.relative_path).name,disposition(rec),row.get("final_reason"),
                      [(e.get("region"),e.get("status")) for e in row.get("edge_regions",[])],flush=True)
            results[subset]=rows
    finally:
        analyzer.close()
        close_variant_worker()
    names={Path(r["file"]).name:r for r in results["g21_three"]}
    for filename,region in (("DSC04616.JPG","face"),("DSC04617.JPG","body")):
        row=names[filename]
        if not (row["outcome"]=="REJECT" and row["final_reason"]=="EDGE_INTRUDER" and row["confirmed_edge"]
                and any(e["region"]==region and e["status"]=="CONFIRMED" for e in row["edge_regions"])):
            failed.append({"file":filename,"required":region+" CONFIRMED -> REJECT EDGE_INTRUDER",
                           "actual":row["outcome"],"reason":row["final_reason"]})
    for row in results["g21_controls"]:
        if row["confirmed_edge"]:
            failed.append({"file":row["file"],"reason":"control false positive candidate"})
    report={"status":"FAIL" if failed else "NOT_VERIFIED","native_e2e":False,
            "label_provenance":"AI proposed controls, owner unconfirmed","failures":failed,
            "settings":json_value(opts),"results":results}
    qa.atomic_json(run/"early-g5.json",report)
    print("G5 diagnostic",report["status"],failed,flush=True)
    return 1 if failed else 0


if __name__=="__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
