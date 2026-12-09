"""Acquire pinned open Face Landmarker and keep its license/provenance adjacent."""
from __future__ import annotations
from hashlib import sha256
import json
from pathlib import Path
import shutil
import urllib.request

SHA="64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
URL="https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
LICENSE_URL="https://www.apache.org/licenses/LICENSE-2.0.txt"
CARDS=[
"https://storage.googleapis.com/mediapipe-assets/MediaPipe%20BlazeFace%20Model%20Card%20(Short%20Range).pdf",
"https://storage.googleapis.com/mediapipe-assets/Model%20Card%20MediaPipe%20Face%20Mesh%20V2.pdf",
"https://storage.googleapis.com/mediapipe-assets/Model%20Card%20Blendshape%20V2.pdf",
]
def acquire(destination:Path,existing:Path|None=None):
    destination.mkdir(parents=True,exist_ok=True)
    model=destination/"face_landmarker.task"
    if existing is not None:
        data=existing.read_bytes()
    elif model.is_file():
        data=model.read_bytes()
    else:
        with urllib.request.urlopen(URL,timeout=60) as response:
            data=response.read()
    if sha256(data).hexdigest()!=SHA:
        raise ValueError("OFFICIAL_MODEL_SHA_MISMATCH")
    model.write_bytes(data)
    with urllib.request.urlopen(LICENSE_URL,timeout=30) as response:
        license_text=response.read()
    if b"Apache License" not in license_text or b"Version 2.0" not in license_text:
        raise ValueError("LICENSE_DOWNLOAD_INVALID")
    (destination/"LICENSE-Apache-2.0.txt").write_bytes(license_text)
    manifest={"model_id":"mediapipe-face-landmarker-float16-v1","sha256":SHA,
              "license":"Apache-2.0","preprocess_version":"mediapipe-rgb-upright-v1"}
    (destination/"face_landmarker.task.manifest.json").write_text(
        json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
    provenance={
        "model_id":manifest["model_id"],"sha256":SHA,"size_bytes":len(data),
        "weights_url":URL,"license":"Apache-2.0","license_url":LICENSE_URL,
        "license_sha256":sha256(license_text).hexdigest(),
        "official_documentation":"https://developers.google.com/edge/mediapipe/solutions/vision/face_landmarker",
        "linked_model_repository":"https://huggingface.co/litert-community/MediaPipe-FaceLandmarker",
        "model_cards":CARDS,
        "license_verification":"All three Google model cards explicitly identify Apache-2.0; official MediaPipe docs link the Apache-2.0 model repository.",
        "quality_approval":False,"automatic_rejection_allowed":False,
        "distribution":"Open model only; no weights extracted from SS Album.",
    }
    (destination/"PROVENANCE.json").write_text(json.dumps(provenance,indent=2)+"\n",encoding="utf-8")
    (destination/"NOTICE.txt").write_text(
        "This distribution includes the Google MediaPipe Face Landmarker task bundle.\n"
        "The model is provided under the Apache License, Version 2.0.\n"
        "The bundle and algorithms are used for local review assistance.\n"
        "Model rights do not establish classification accuracy.\n"
        "Upstream URLs and the exact model SHA-256 are in PROVENANCE.json.\n",
        encoding="utf-8")
    print(json.dumps({"model":str(model),"sha256":SHA,"size_bytes":len(data)}))
if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--destination",type=Path,default=Path(__file__).resolve().parents[1]/"assets/models")
    parser.add_argument("--existing",type=Path)
    args=parser.parse_args()
    acquire(args.destination,args.existing)
