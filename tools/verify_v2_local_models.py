"""Check local pilot model outputs and record predictions for the public smoke fixtures."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from otis_culling.analysis import load_rgb
from otis_culling.face import default_model_paths
from otis_culling.models.embeddings import EmbeddingAdapter
from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
from otis_culling.models.pilot_assets import pilot_path


def norm(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def embeddings():
    # Constant RGB channels form an exact, resize-invariant reference input.
    data = np.full((79, 133, 3), (23, 89, 181), np.uint8)
    results = {}
    for kind, means, stds in (
        ("dino", (.485,.456,.406), (.229,.224,.225)),
        ("clip", (.48145466,.4578275,.40821073), (.26862954,.26130258,.27577711)),
    ):
        pca = pilot_path("pca") if kind == "dino" else None
        adapter = EmbeddingAdapter(pilot_path(kind), kind, pca)
        start = perf_counter()
        actual = adapter.embed(data)
        if not isinstance(actual, np.ndarray):
            raise RuntimeError(f"{kind}: {actual.code}")
        x = np.empty((1,3,224,224), np.float32)
        for ch, value in enumerate((23,89,181)):
            x[:,ch] = (np.float32(value/255) - np.float32(means[ch])) / np.float32(stds[ch])
        raw, = adapter.session.run(None, {"pixel_values": x})
        if kind == "dino":
            with np.load(pca, allow_pickle=False) as params:
                patches = norm(raw[0,1:]).reshape(16,16,384)
                rows = [((patches[i:i+8,j:j+8].mean(axis=(0,1)) - params["mu"]) @ params["w"].T)
                        for i in (0,8) for j in (0,8)]
                reference = norm(np.asarray(rows)).ravel()
        else:
            reference = norm(raw[0])
        error = float(np.max(np.abs(reference-actual)))
        if error > 1e-4:
            raise ValueError(f"{kind} reference error: {error}")
        results[kind] = dict(length=actual.size, max_error=error, providers=adapter.session.get_providers(),
                             identity=adapter.identity, seconds=round(perf_counter()-start,3))
    return results


def faces(folder):
    labels = json.loads((folder/"labels_before_inference.json").read_text(encoding="utf-8-sig"))
    paths = default_model_paths()
    analyzer = IsolatedFaceAnalyzer(*paths)
    rows = []
    try:
        for case in labels["items"]:
            photo = folder/(case["id"]+".jpg")
            details = analyzer.analyze(load_rgb(photo))
            obs = details.get("face_observations", [])
            rows.append(dict(id=case["id"], label=case["eye_label"], eye=details["eye_status"],
                             faces=details["face_count"], blink_scored=sum(x.get("blink_score") is not None for x in obs),
                             roi_status=[x.get("eye_status") for x in obs], issues=details["issues"],
                             locator_hash=details.get("locator_sha256"),
                             face_hash=details.get("model_sha256"), blink_hash=details.get("blink_model_sha256")))
    finally:
        analyzer.close()
    if not any(r["blink_hash"] and r["blink_scored"] for r in rows):
        raise RuntimeError("No real eye produced a BlinkCNN score")
    return {"annotation_method":labels["annotation_method"], "items":rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--faces", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = {"embedding":embeddings(), "faces":faces(args.faces)}
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
