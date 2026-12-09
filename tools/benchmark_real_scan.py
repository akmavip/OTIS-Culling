"""CM18: real-file synthetic JPEG scan + Qt 10k model benchmark.

Produces self-contained local evidence, never reads private user photos.
Measured figures are synthetic and must not be generalized to camera RAWs.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
from time import perf_counter
import tracemalloc
from datetime import datetime, timezone

from PIL import Image
from PySide6.QtWidgets import QApplication

from otis_culling.domain.contracts import SourceRoot,SourceRoots
from otis_culling.sources.scanner import SourceScanner,ScanOptions
from otis_culling.sources.compat import to_legacy_assets
from otis_culling.core import PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoListModel,PhotoGrid


def _process_rss_bytes():
    try:
        import psutil
        return psutil.Process().memory_info().rss
    except ImportError:
        return None


def _sample_jpegs():
    result=[]
    for index in range(10):
        frame=Image.new("RGB",(256,160),
                        (30+index*17,70+index*13,130+index*9))
        output=BytesIO()
        frame.save(output,format="JPEG",quality=88)
        result.append(output.getvalue())
    return result


def _run_case(root:Path,n:int)->dict:
    root.mkdir()
    samples=_sample_jpegs()
    beginning=perf_counter()
    files=[]
    for index in range(n):
        path=root/f"IMG_{index:05d}.jpg"
        path.write_bytes(samples[index%10])
        files.append(path)
    create_seconds=perf_counter()-beginning
    hashes={file.name:sha256(file.read_bytes()).hexdigest() for file in files}
    roots=SourceRoots(jpg_root=SourceRoot(f"bench-{n}",root,"JPG"))
    start=perf_counter()
    scan=SourceScanner().scan(roots,ScanOptions())
    scan_seconds=perf_counter()-start
    if len(scan.assets)!=n:
        raise AssertionError(f"Expected {n} scan assets, observed {len(scan.assets)}")
    legacy=to_legacy_assets(scan,roots)
    model=PhotoListModel()
    start=perf_counter()
    model.replace([PhotoAnalysis(asset,PhotoDecision(asset.asset_id),status="PENDING")
                   for asset in legacy])
    model_seconds=perf_counter()-start
    app=QApplication.instance() or QApplication([])
    grid=PhotoGrid(model)
    grid.resize(1024,700)
    start=perf_counter()
    grid.show()
    app.processEvents()
    grid.scrollTo(model.index(n-1,0))
    app.processEvents()
    qt_seconds=perf_counter()-start
    grid.close()
    grid.deleteLater()
    app.processEvents()
    source_intact=all(sha256(file.read_bytes()).hexdigest()==hashes[file.name]
                      for file in files)
    if not source_intact:
        raise AssertionError("BENCHMARK_SOURCE_MUTATED")
    return {
        "asset_count":n,
        "jpeg_generation_seconds":round(create_seconds,4),
        "scan_seconds":round(scan_seconds,4),
        "model_bind_seconds":round(model_seconds,4),
        "qt_scroll_last_seconds":round(qt_seconds,4),
        "source_sha256_unchanged":source_intact,
        "peak_rss_bytes":_process_rss_bytes(),
    }


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--counts",nargs="+",type=int,default=[100,1000,10000])
    parser.add_argument("--output",type=Path,default=Path("docs/qa/PERFORMANCE_EVIDENCE.json"))
    args=parser.parse_args()
    tracemalloc.start()
    with tempfile.TemporaryDirectory(prefix="otis-culling-bench-") as base:
        rows=[]
        for n in args.counts:
            if n<1 or n>10000:
                raise ValueError("Unsafe or invalid benchmark count")
            rows.append(_run_case(Path(base)/f"photos_{n}",n))
            print(json.dumps(rows[-1]),flush=True)
    _,peak=tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report={
        "captured_at_utc":datetime.now(timezone.utc).isoformat(),
        "dataset":"Generated synthetic 256x160 JPEG images; no user photos; 10 patterns",
        "method":"real file scan, model bind, Qt scroll; SHA256 every source pre/post",
        "rows":rows,
        "python_tracemalloc_peak_bytes":peak,
        "limitations":"NOT full-size camera JPEG/RAW, face AI, p95 scroll or VRAM benchmark",
    }
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2),encoding="utf-8")
    print("EVIDENCE_WRITTEN",args.output,flush=True)


if __name__=="__main__":
    main()
