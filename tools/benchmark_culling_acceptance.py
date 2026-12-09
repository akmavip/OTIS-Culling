"""Measure an on-disk JPEG corpus, CPU scoring and virtual Qt raster interaction."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time
import gc

import numpy as np
import psutil
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import Qt, QEvent

from measurement_provenance import capture_provenance
from otis_culling.analysis import scan_folder
from otis_culling.core import CullingSettings
from otis_culling.app import AnalysisWorker, MainWindow
from otis_culling.engine import analyze_folder
from otis_culling.photo_grid import PhotoGrid, PhotoListModel

clock = time.perf_counter
process = psutil.Process()
def timing_samples(values):
    return {"samples":len(values),"p50_ms":round(float(np.percentile(values,50)),3),
            "p95_ms":round(float(np.percentile(values,95)),3),"max_ms":round(max(values),3)}

def sample_images():
    samples=[]
    for i in range(10):
        image=Image.new("RGB",(256,160),(20+17*i,52+13*i,88+11*i))
        canvas=ImageDraw.Draw(image)
        for x in range(5+i,256,19+i):
            canvas.line((x,0,256-x,159),fill=(225,218,176),width=2)
        stream=BytesIO();image.save(stream,"JPEG",quality=88,subsampling=0)
        samples.append(stream.getvalue())
    return samples

def assert_intact(root, identities):
    assert {p.name for p in root.iterdir()}==set(identities)
    for name, fingerprint in identities.items():
        assert sha256((root/name).read_bytes()).hexdigest()==fingerprint

def run_case(base, count, qt):
    folder=base/str(count)
    folder.mkdir()
    patterns=sample_images()
    if shutil.disk_usage(base).free < count*(max(map(len,patterns))+4096)+256*1024**2:
        raise RuntimeError("Insufficient disk space for disposable fixture")
    hashes=[sha256(p).hexdigest() for p in patterns]
    identities={}
    begin=clock()
    for index in range(count):
        path=folder/f"IMG_{index:05d}.jpg"
        pattern=(index//2)%len(patterns)
        path.write_bytes(patterns[pattern])
        stamp=1700000000+(index//2)*14+(index%2)
        os.utime(path,(stamp,stamp))
        identities[path.name]=hashes[pattern]
    elapsed_create=clock()-begin
    t=clock()
    assets=scan_folder(folder)
    scan_seconds=clock()-t
    assert len(assets)==count
    t=clock()
    records=analyze_folder(folder,CullingSettings(),assets_override=assets)
    score_seconds=clock()-t
    assert len(records)==count and all(r.status=="OK" for r in records)
    t=clock()
    model=PhotoListModel()
    model.replace(records)
    grid=PhotoGrid(model)
    grid.resize(1024,700)
    grid.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    grid.show()
    qt.processEvents()
    bind_seconds=clock()-t
    scroll=[]; interaction=[];cache_peak=0
    for position in np.linspace(0,count-1,51,dtype=int):
        t=clock()
        grid.scrollTo(model.index(int(position),0))
        qt.processEvents()
        grid.viewport().repaint()
        scroll.append(1000*(clock()-t))
        t=clock()
        grid.setCurrentIndex(model.index(int(position),0))
        qt.processEvents()
        grid.viewport().repaint()
        interaction.append(1000*(clock()-t))
        cache_peak=max(cache_peak,grid.card_delegate._cache_bytes)
    widgets=len(grid.findChildren(QWidget))
    assert cache_peak<=grid.card_delegate.max_cache_bytes and widgets<40
    assert_intact(folder,identities)
    cancel_times=[]
    for _ in range(5):
        worker=AnalysisWorker(folder,CullingSettings(),assets_override=assets)
        asked=[];emitted=[]
        def first(record):
            emitted.append(record.asset.asset_id)
            if not asked:
                asked.append(clock());worker.requestInterruption()
        worker.photo.connect(first,Qt.ConnectionType.DirectConnection)
        worker.start()
        if not worker.wait(30000) or not asked or len(emitted)>=count:
            raise RuntimeError("Analysis worker did not stop cooperatively")
        cancel_times.append(1000*(clock()-asked[0]))
    mem=process.memory_info()
    result={"files":count,"unique_contents":len(set(identities.values())),"source_bytes":sum((folder/p).stat().st_size for p in identities),"creation_s":round(elapsed_create,3),"scan_s":round(scan_seconds,3),"analysis_s":round(score_seconds,3),"combined_scan_analysis_files_per_s":round(count/(scan_seconds+score_seconds),2),"model_bind_view_s":round(bind_seconds,3),"scroll_and_paint":timing_samples(scroll),"selection_and_paint":timing_samples(interaction),"cancel_after_first_result_to_join":timing_samples(cancel_times),"rss_after_scoring_and_grid_bytes":mem.rss,"process_lifetime_peak_working_set_bytes":getattr(mem,"peak_wset",None),"grid_child_widgets":widgets,"decoded_cache_peak_sampled_bytes":cache_peak,"decoded_cache_budget_bytes":grid.card_delegate.max_cache_bytes,"all_input_hashes_verified":True,"group_count":len({r.decision.group_id for r in records if r.decision.group_id})}
    grid.close();grid.deleteLater();qt.sendPostedEvents(None,QEvent.Type.DeferredDelete)
    return result

def reopen(base,qt):
    result=[]
    for i in range(8):
        begin=clock()
        win=MainWindow(data_dir=base/"reopen")
        win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        win.show();qt.processEvents()
        win.close();win.deleteLater();qt.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        del win;gc.collect()
        result.append({"elapsed_ms":round((clock()-begin)*1000,3),"rss_bytes":process.memory_info().rss,"thread_count":process.num_threads()})
    return result

def gpu_snapshot():
    try:
        use=subprocess.run(["nvidia-smi","--query-compute-apps=pid,used_memory","--format=csv,noheader,nounits"],capture_output=True,text=True,timeout=8)
        if use.returncode==0:
            rows=[x.split(",") for x in use.stdout.splitlines()]
            for row in rows:
                if row[0].strip()==str(os.getpid()) and len(row)>1 and row[1].strip().isdigit():
                    return {"observed_process_MiB":int(row[1]),"method":"nvidia-smi compute-process snapshot"}
    except (OSError,subprocess.TimeoutExpired):
        pass
    return {"observed_process_MiB":None,"method":"No process-attributed VRAM counter was exposed; CPU inference and raster Qt used."}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--counts",nargs="+",type=int,default=[100,1000,10000])
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if any(n<3 or n>10000 for n in args.counts):parser.error("Choose 3 through 10000 on-disk inputs")
    args.output.parent.mkdir(parents=True,exist_ok=True)
    provenance = capture_provenance(__file__)
    if not provenance["imported_source_is_checkout"]:
        parser.error("Set PYTHONPATH to the checkout's src directory")
    qt=QApplication([])
    with tempfile.TemporaryDirectory(prefix="cm18-replicas-") as temporary:
        base=Path(temporary)
        os.environ["LOCALAPPDATA"]=str(base/"app-state")
        for key in ("OTIS_CULLING_FACE_LANDMARKER","OTIS_CULLING_BLINKCNN","OTIS_CULLING_ENABLE_FACE_RESEARCH"):
            os.environ.pop(key,None)
        report={"provenance":provenance,"os":platform.platform(),"qt_platform":qt.platformName(),"corpus":"Ten generated 256x160 striped JPEG byte patterns; separate disk files in capture-time pairs one second apart and 14 seconds between pairs.","source_pattern_hashes":[sha256(x).hexdigest() for x in sample_images()],"provider":"Main scan/scoring cases use CPU image metrics with face_analyzer=None. Cancellation probes use AnalysisWorker default provider selection.","before_free_bytes":shutil.disk_usage(base).free,"rows":[]}
        for n in args.counts:
            row=run_case(base,n,qt);report["rows"].append(row)
            args.output.write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
            print(json.dumps(row),flush=True)
        report["repeated_open_close"]=reopen(base,qt)
        report["vram"]=gpu_snapshot()
        report["limitations"]="JPEG replicas on local NTFS. End-to-end timing includes source scan and scoring/grouping; UI latency measures synchronously painted raster grid, not OS input-to-display latency. The decoded delegate cache budget excludes thumbnails retained as compressed bytes in photo records. Removable-drive throughput, real camera images, face-inference throughput and peak VRAM are outside this run. Cancellation latency starts at the first published photo and excludes provider startup."
        args.output.write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")

if __name__=="__main__":
    main()
