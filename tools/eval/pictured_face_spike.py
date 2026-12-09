"""Diagnostic-only picture cues on the exact reviewed G2 subset.

No classifier, no additional neural inference, no production role mutation.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
# When staged in the campaign during an active run, use repo cwd.
sys.path.insert(0, str(Path.cwd()))
from tools import qa_v5 as qa
from tools.eval.run_folder import folder_members


def cues(rgb, box):
    height, width = rgb.shape[:2]
    scale = min(1.0, 1280/max(height,width))
    frame = cv2.resize(rgb,(round(width*scale),round(height*scale)),interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(frame,cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray,60,160)
    h,w = gray.shape
    x,y,bw,bh = box
    corners = [(x*w,y*h),((x+bw)*w,y*h),((x+bw)*w,(y+bh)*h),(x*w,(y+bh)*h)]
    face_area = bw*bh*w*h
    lines = cv2.HoughLinesP(edges,1,np.pi/180,40,minLineLength=max(20,round(bw*w)),maxLineGap=8)
    candidates = []
    contours,_ = cv2.findContours(edges,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        perimeter = cv2.arcLength(contour,True)
        if not perimeter:
            continue
        q = cv2.approxPolyDP(contour,.025*perimeter,True)
        if len(q)!=4 or not cv2.isContourConvex(q):
            continue
        area = abs(cv2.contourArea(q))
        if not 1.8*face_area <= area <= 35*face_area:
            continue
        if all(cv2.pointPolygonTest(q,corner,False)>=0 for corner in corners):
            candidates.append(dict(area_ratio=area/face_area,quad=[[float(a)/w,float(b)/h] for a,b in q[:,0,:]]))
    candidates.sort(key=lambda c:c["area_ratio"])
    return {"hough_line_count":0 if lines is None else len(lines),"enclosing_quad_candidates":candidates[:5]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign",type=Path,required=True)
    parser.add_argument("--run-name",required=True)
    args=parser.parse_args(argv)
    campaign=args.campaign.resolve()
    data=qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    run=campaign/"runs"/args.run_name
    if run.parent != campaign/"runs" or not run.is_dir():
        raise ValueError("invalid run")
    result=json.loads((run/"result.json").read_text(encoding="utf-8"))
    folder=(campaign/"subsets/g2_picture/images").resolve()
    if Path(result["folder"]).resolve()!=folder:
        raise ValueError("requires exact G2 picture subset")
    members=folder_members(campaign,data,folder)
    labels={}
    for file,role in [("pictured.csv","PICTURED"),("real_faces.csv","REAL_FACE_CONTROL")]:
        with (campaign/"labels/ai_proposals"/file).open(encoding="utf-8-sig",newline="") as f:
            for row in csv.DictReader(f):
                labels[row["file"]]=dict(role=role,description=row.get("region",""))
    if len(labels)>24 or set(labels)!={Path(p).name for p in members}:
        raise ValueError("label membership mismatch")
    entries=[]
    for row in result["rows"]:
        start=time.perf_counter()
        file=Path(row["file"])
        if row["file"] not in members:
            raise ValueError("unexpected file")
        with Image.open(folder/file) as im:
            rgb=np.array(ImageOps.exif_transpose(im).convert("RGB"))
        obs=row["face_evidence"].get("face_observations",[])
        people=row["quality_evidence"].get("variant_observation",{}).get("people",[])
        face_results=[]
        for i,f in enumerate(obs):
            face_results.append(dict(face_id=f["face_id"],box=f["face_region"],
                validity=f.get("validity"),body_link=any(b.get("face_index")==i for b in people),
                attendance=f.get("attendance"),track_center_spread=f.get("track_center_spread"),
                independent_print_evidence="NOT_AVAILABLE",**cues(rgb,f["face_region"])))
        entries.append(dict(file=row["file"],label=labels[file.name],faces=face_results,
                            people=len(people),elapsed_ms=round((time.perf_counter()-start)*1000,2)))
    receipt_path=run/"receipt.json"
    report=dict(status="NOT_VERIFIED",label_provenance="AI visual proposals, not owner-confirmed",
        source_run_receipt=json.loads(receipt_path.read_text(encoding="utf-8"))["status"] if receipt_path.exists() else "PENDING",
        full_body_print_labels=0,stationary_real_controls_confirmed=0,
        reason="No independently verified full-body print/planar-track evidence. Frame lines and absence of pose cannot confirm a print.",
        entries=entries)
    path=campaign/"g02-picture-spike.json"
    if path.exists(): raise ValueError("do not overwrite a prior spike")
    qa.atomic_json(path,report)
    print("NOT_VERIFIED",len(entries),"images",sum(len(r["faces"]) for r in entries),"face observations",path)
    for r in entries:
        print(Path(r["file"]).name,r["label"]["role"],[(f["face_id"],f["body_link"],len(f["enclosing_quad_candidates"])) for f in r["faces"]])
    return 0


if __name__=="__main__":
    raise SystemExit(main())
