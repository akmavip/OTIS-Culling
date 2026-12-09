"""G3 diagnostic on the exact campaign controls. Not native-app acceptance."""
import argparse
import csv
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import qa_v5 as qa
from tools.eval.run_folder import folder_members


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--campaign", type=Path, required=True)
    args=ap.parse_args()
    campaign=args.campaign.resolve()
    run=Path(os.environ["OTIS_QA_RUN"]).resolve()
    if (run.parent!=campaign/"runs" or Path(os.environ["OTIS_QA_CAMPAIGN"]).resolve()!=campaign
            or Path(os.environ["OTIS_QA_PROFILE"]).resolve()!=run/"profile"):
        raise ValueError("requires isolated QA")
    data=qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    with (campaign/"labels/ai_proposals/controls.csv").open(encoding="utf-8-sig",newline="") as f:
        names={r["file"] for r in csv.DictReader(f)}
    folder=campaign/"subsets/g21_controls/images"
    members=folder_members(campaign,data,folder)
    if len(members)!=20 or {Path(x).name for x in members}!=names:
        raise ValueError("unexpected controls")
    from otis_culling.core import CullingSettings, PhotoAsset, disposition
    from otis_culling.engine import analyze_asset
    from otis_culling.face import default_model_paths
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.models.variant_landmarks import close_variant_worker
    from otis_culling.models.scene_subjects import analyze_scene_subjects
    from otis_culling.otis_profiles import factory_snapshot,snapshot_settings
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.media.subject_quality import subject_quality_summary
    opts=snapshot_settings(CullingSettings(workflow_version=3),factory_snapshot("automatic"))
    face=IsolatedFaceAnalyzer(*default_model_paths(),opts)
    rows=[]
    try:
        for relative in sorted(members):
            file=folder/relative
            asset=PhotoAsset(relative,file,folder,relative,timestamp_confidence="UNVERIFIED")
            rec=analyze_asset(asset,opts,face_analyzer=face)
            if rec.status!="OK":
                raise RuntimeError(f"{relative}: {rec.diagnostics}")
            analyze_scene_subjects([rec],opts)
            evaluate(rec,opts)
            q=subject_quality_summary(rec,opts)
            context=rec.quality_evidence.get("subject_context",{})
            actual={f["face_id"]:f for f in rec.face_evidence.get("face_observations",[])}
            regions=rec.quality_evidence.get("policy_result",{}).get("subject_regions",[])
            for roi in regions:
                if roi["face_id"] not in actual or roi["box"]!=actual[roi["face_id"]]["face_region"]:
                    raise AssertionError(f"{relative}: incorrect face ROI")
            for key,entry in q["subjects"].items():
                if entry["kind"]=="face" and entry["box"]!=actual[key]["face_region"]:
                    raise AssertionError(f"{relative}: incorrect subject ROI")
            rows.append({"file":file.name,"disposition":disposition(rec),"context":context,
                         "roles":rec.quality_evidence.get("subject_roles_v5"),
                         "quality":q,"regions":regions,"issues":sorted(rec.decision.issues)})
            print(file.name,len(q["subjects"]),disposition(rec),sorted(rec.decision.issues),flush=True)
    finally:
        face.close()
        close_variant_worker()
    qa.atomic_json(run/"subject-quality-probe.json",{"status":"DIAGNOSTIC_ONLY","rows":rows,
                   "limitations":"AI proposed controls, singleton scene, no native app, no quota"})
    return 0


if __name__=="__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
