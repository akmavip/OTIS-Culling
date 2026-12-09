"""Verify the six v1 CC0 camera files, their native pixels and v3 RAW-only streaming."""
import argparse
from dataclasses import asdict
from hashlib import file_digest
import json
from pathlib import Path
import platform
from threading import Event

import cv2
import rawpy

from otis_culling.core import CullingSettings
from otis_culling.domain.contracts import RGBImage
from otis_culling.engine import analyze_folder
from otis_culling.sources.raw_decoder import RawDecoder
from otis_culling.sources.scanner import SourceScanner
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots


NAMES = ("Canon-EOS-R.CR3", "Canon-5D-Mark-IV.CR2", "Ricoh-GR-III.DNG",
         "Nikon-Z6.NEF", "Sony-a7III.ARW", "Fujifilm-X-T4.RAF")
RELEASE = "https://github.com/tellodaniel/revelraw-sample-raw-files/releases/tag/v1"
MANIFEST = "9f0ba538a223c1a9bfb2022ddeab489f152251006c94df72d951f0c15d4ce8e8"


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def verify(folder):
    folder = folder.resolve(strict=True)
    manifest = folder / "SHA256SUMS.txt"
    if digest(manifest) != MANIFEST:
        raise ValueError("The upstream v1 checksum manifest does not match")
    expected = {name: value for value, name in
                (line.split() for line in manifest.read_text(encoding="ascii").splitlines())}
    cameras = {}
    for name in NAMES:
        path = folder / name
        before = digest(path)
        if before != expected[name]:
            raise ValueError("Input SHA-256 mismatch for " + name)
        preview = RawDecoder().decode_preview(path, max_side=512)
        if not isinstance(preview, RGBImage) or not 32 < min(preview.width, preview.height):
            raise ValueError(f"Native RAW preview failed for {name}: {type(preview).__name__}")
        if max(preview.width, preview.height) > 512 or len(preview.rgb24_bytes) != preview.width * preview.height * 3:
            raise ValueError("Native RAW preview dimensions or byte count failed for " + name)
        cameras[name] = dict(bytes=path.stat().st_size, sha256_before=before,
                             native_preview_pixels=[preview.width, preview.height])

    # Deterministically hold the real directory iterator at the first physical
    # batch until the consumer scores it. An engine requiring EOF cannot pass.
    early = Event()
    blocked = Event()

    class GatedScanner(SourceScanner):
        def scan(self, roots, options, cancel=None, *, on_batch):
            def handoff(batch):
                on_batch(batch)
                if not blocked.is_set():
                    blocked.set()
                    if not early.wait(60):
                        raise TimeoutError("No decoded RAW while directory enumeration was paused")
            return super().scan(roots, options, cancel, on_batch=handoff)

    scored = []
    def on_photo(record, *_):
        if record.status == "OK" and record.thumbnail_png and record.phash is not None:
            scored.append(record.asset.path.name)
            early.set()

    opts = CullingSettings(workflow_version=3, source_mode="RAW_ONLY")
    roots = source_roots(None, folder, "RAW_ONLY")
    rows = analyze_stream(roots, opts, scanner=GatedScanner(), on_photo=on_photo)
    if not blocked.is_set() or not early.is_set() or set(scored) != set(NAMES):
        raise ValueError("Missing a real RAW first result or a camera")
    bulk = analyze_folder(folder, opts)
    if [asdict(r) for r in rows] != [asdict(r) for r in bulk]:
        raise ValueError("Streaming and whole-folder analysis differ")
    for row in rows:
        name = row.asset.path.name
        after = digest(row.asset.path)
        if after != cameras[name]["sha256_before"]:
            raise ValueError("Source changed for " + name)
        cameras[name].update(sha256_after=after, status=row.status, phash256=row.phash.hex())
    return dict(release=RELEASE, sha256sums_sha256=MANIFEST, os=platform.system(), machine=platform.machine(),
                python=platform.python_version(), rawpy=rawpy.__version__, libraw=list(rawpy.libraw_version),
                opencv=cv2.__version__, workflow_version=3, mode="RAW_ONLY", face_analyzer="none",
                early_raw_while_enumerator_paused=scored[0], complete_record_equality=True,
                total_source_bytes=sum(v["bytes"] for v in cameras.values()), files=cameras)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path, help="directory containing only the six RAWs and upstream SHA256SUMS.txt")
    args = cli.parse_args()
    print(json.dumps(verify(args.folder), indent=2, ensure_ascii=False))
