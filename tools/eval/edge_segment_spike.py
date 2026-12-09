"""QA-only human parsing spike, not an instance detector or production rule."""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools import qa_v5 as qa
from tools.eval.run_folder import folder_members
from otis_culling.models.face_parsing import FaceParser, LABELS, MIN_BIOLOGICAL_FRACTION, MODEL_SHA256, _frame_labels


def _labels(rgb, parser):
    if parser.status!="READY" or parser.session is None:
        raise ValueError("verified parser unavailable")
    return _frame_labels(rgb, parser.session)


def probe_edge_segments(rgb, parser, subject_boxes, *, overlay=None):
    """One full-frame 256x256 diagnostic pass, mapped back to normalized upright ROI.

    Mask area is actual classified pixels / total pixels, not bounding-box area.
    An associated or unlinked semantic component is never sufficient to confirm
    an intruder. Caller must supply independent role and obstruction evidence.
    """
    started=time.perf_counter()
    labels=_labels(rgb,parser)
    h,w=labels.shape
    human=np.isin(labels,[1,2,3,4]).astype(np.uint8)
    n,components,stats,_=cv2.connectedComponentsWithStats(human,connectivity=8)
    anchors=np.zeros((h,w),dtype=bool)
    for box in subject_boxes:
        if len(box)!=4 or not all(np.isfinite(box)) or min(box[2:])<=0:
            raise ValueError("invalid subject box")
        x,y,bw,bh=box
        x1,y1=max(0,int(x*w)),max(0,int(y*h))
        x2,y2=min(w,int(np.ceil((x+bw)*w))),min(h,int(np.ceil((y+bh)*h)))
        if x1<x2 and y1<y2:
            anchors[y1:y2,x1:x2]=True
    entries=[]
    for component in range(1,n):
        x,y,bw,bh,area=map(int,stats[component])
        if area<16:
            continue
        distance=min(x,y,w-x-bw,h-y-bh)/w
        if distance>.08:
            continue
        mask=components==component
        counts=np.bincount(labels[mask],minlength=6)
        overlap=float(np.count_nonzero(mask&anchors)/area)
        association=("UNKNOWN" if not anchors.any() else "ASSOCIATED" if overlap>=.10
                     else "AMBIGUOUS" if overlap>0 else "SEPARATE")
        biological=float(sum(counts[1:4])/area)
        quality=("INSUFFICIENT_HUMAN_EVIDENCE" if biological<MIN_BIOLOGICAL_FRACTION
                 else "NEEDS_CORROBORATION")
        entries.append(dict(component_id=component,mask_area=area/(h*w),
                            bbox=[x/w,y/h,bw/w,bh/h],edge_distance=distance,
                            class_coverage={k:float(counts[i]/area) for i,k in enumerate(LABELS)},
                            subject_association=association,subject_overlap=overlap,
                            evidence_quality=quality,independent_role_obstruction="NOT_MEASURED"))
    elapsed=1000*(time.perf_counter()-started)
    for entry in entries:
        entry["elapsed_ms"]=round(elapsed,2)
    if overlay is not None:
        colors=np.asarray([[0,0,0],[255,190,0],[0,210,100],[0,230,255],[190,80,255],[230,100,40]],np.uint8)
        original=Image.fromarray(rgb)
        original.thumbnail((1000,1000))
        mask=Image.fromarray(colors[labels]).resize(original.size,Image.Resampling.NEAREST)
        blend=Image.blend(original,mask,.35)
        draw=ImageDraw.Draw(blend)
        for entry in entries:
            x,y,bw,bh=entry["bbox"]
            W,H=blend.size
            draw.rectangle((x*W,y*H,(x+bw)*W,(y+bh)*H),outline="yellow",width=3)
            draw.text((x*W,y*H),f'{entry["component_id"]}: {entry["mask_area"]:.1%}',fill="white",stroke_width=2,stroke_fill="black")
        blend.save(overlay)
    return entries


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--campaign",type=Path,required=True)
    args=ap.parse_args(argv)
    campaign=args.campaign.resolve()
    run=Path(os.environ["OTIS_QA_RUN"]).resolve()
    if (run.parent!=campaign/"runs" or Path(os.environ["OTIS_QA_CAMPAIGN"]).resolve()!=campaign
            or Path(os.environ["OTIS_QA_PROFILE"]).resolve()!=run/"profile"):
        raise ValueError("requires fresh isolated QA run")
    data=qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    controls={}
    with (campaign/"labels/ai_proposals/controls.csv").open(encoding="utf-8-sig",newline="") as f:
        for row in csv.DictReader(f):
            controls[row["file"]]=row["has_intruder"]
    if len(controls)!=20 or set(controls.values())!={"false"}:
        raise ValueError("requires exact prelabelled control set")
    from otis_culling.analysis import load_rgb
    from otis_culling.core import CullingSettings, PhotoAsset
    from otis_culling.engine import analyze_asset
    from otis_culling.face import default_model_paths
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.models.variant_landmarks import close_variant_worker
    from otis_culling.models.scene_subjects import analyze_scene_subjects
    from otis_culling.otis_profiles import factory_snapshot,snapshot_settings
    opts=snapshot_settings(CullingSettings(workflow_version=3),factory_snapshot("automatic"))
    parser=FaceParser()
    face_path,blink_path=default_model_paths()
    face=IsolatedFaceAnalyzer(face_path,blink_path,opts)
    report=[]
    try:
        for subset,expected in [("g21_three",set(qa.EXTRA_NAMES)),("g21_controls",set(controls))]:
            folder=campaign/"subsets"/subset/"images"
            members=folder_members(campaign,data,folder)
            if len(members)!=len(expected) or {Path(p).name for p in members}!=expected:
                raise ValueError("subset membership mismatch")
            for relative in sorted(members):
                file=folder/relative
                asset=PhotoAsset(relative,file,folder,relative,timestamp_confidence="UNVERIFIED")
                record=analyze_asset(asset,opts,face_analyzer=face)
                if record.status!="OK":
                    raise RuntimeError(f"failed analysis: {relative}: {record.diagnostics}")
                analyze_scene_subjects([record],opts)
                q=record.quality_evidence
                observations=record.face_evidence.get("face_observations",[])
                people=q.get("variant_observation",{}).get("people",[])
                context=q.get("subject_context",{})
                boxes=[f["face_region"] for f in observations if f["face_id"] in context.get("face_ids",[]) and f.get("face_region")]
                boxes.extend(p["region"] for i,p in enumerate(people) if "body-"+str(i) in context.get("body_ids",[]) and p.get("region"))
                entries=probe_edge_segments(load_rgb(file),parser,boxes,overlay=run/(file.stem+"-mask.jpg"))
                report.append(dict(file=file.name,control=subset=="g21_controls",
                                   segmentation=entries,subject_boxes=boxes,edge_regions=q.get("edge_regions",[]),
                                   face_observations=observations,body_observations=people,
                                   raw_evidence_v5=q.get("raw_evidence_v5"),diagnostics=record.diagnostics))
                print(file.name,[(round(e["mask_area"],4),e["subject_association"],e["evidence_quality"]) for e in entries],flush=True)
    finally:
        face.close()
        close_variant_worker()
    payload=dict(status="NOT_VERIFIED",model_sha256=MODEL_SHA256,entries=report,
                 label_provenance="AI visual proposals, not owner confirmed",
                 reason="Semantic parsing cannot independently establish instance identity, outside role or obstruction; QA-only evidence.")
    qa.atomic_json(run/"edge-segment-spike.json",payload)
    print("NOT_VERIFIED",len(report),"images; no production verdicts",flush=True)
    return 0


if __name__=="__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
