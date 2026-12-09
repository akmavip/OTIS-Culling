"""Capture source-native Qt UI with explicit synthetic data, never run inference.

Run with the build environment on Windows: .venv-build\Scripts\python.exe tools\capture_spec_screenshots.py --source . --output SPEC\assets All session/catalog/preferences writes are
inside TemporaryDirectory; source and user's real app state stay unchanged.
The output is illustration evidence, not evidence of model accuracy or an
end-to-end analysis. Per-row labels and source pixels say SYNTHETIC.
"""
from __future__ import annotations
import argparse
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=Path(__file__).resolve().parents[1], type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    source = args.source.resolve()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(source / "src"))

    from PIL import Image, ImageDraw, ImageFont
    from PySide6.QtCore import Qt, QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from otis_culling import __version__
    from otis_culling.app import MainWindow
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.desktop.brand import install_application_icon
    from otis_culling.desktop.detail_dialog import PhotoDetailDialog
    from otis_culling.desktop.profile_editor import ProfileEditor
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    install_application_icon(app)
    shots = []

    def pump(seconds=.4, until=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(.015)
        app.processEvents()
        if until is not None and not until():
            raise RuntimeError("Timed out waiting for source-native UI worker")

    def capture(widget, name, meaning):
        pump()
        filename = name + ".png"
        path = output / filename
        if not widget.grab().save(str(path)):
            raise RuntimeError("Screenshot save failed: " + str(path))
        extra = {}
        if isinstance(widget, MainWindow):
            active = widget.model.active_filter
            counts = widget.model.filter_index.counts[active]
            labels = {key: button.text() for key, button in widget.issue_buttons.items()}
            for key, label in labels.items():
                if label.rsplit(" ", 1)[-1] != str(counts[key]):
                    raise AssertionError(f"Stale issue count: {active}/{key}: {label} != {counts[key]}")
            extra = dict(active_filter=active, issue_labels=labels, gallery_mode=widget.grid.display_mode)
        shots.append(dict(file=filename, purpose=meaning,
                          width=widget.width(), height=widget.height(),
                          sha256=sha256(path.read_bytes()).hexdigest(), **extra))
        print("CAPTURED " + filename, flush=True)

    with TemporaryDirectory(prefix="OTIS_CULLING-Synthetic-") as temporary:
        work = Path(temporary)
        # ThumbnailService() uses LOCALAPPDATA independently of MainWindow.data_dir.
        os.environ["LOCALAPPDATA"] = str(work / "isolated-localappdata")
        pictures = work / "Synthetic reference"
        pictures.mkdir()
        (pictures / "Fixtures only").mkdir()
        # Raster art is intentionally geometric, not a human face or real album.
        # Decision evidence below is manually assigned, not model inference.
        palettes = [
            ("#6e91a4", "#244651", "#d1ba8d"),
            ("#ac8474", "#644d55", "#e8cda2"),
            ("#7e9b8c", "#3b5c5d", "#e8d5a4"),
            ("#8b88a1", "#4a4d71", "#d0b5a2"),
        ]
        font_path = Path(r"C:\Windows\Fonts\segoeui.ttf")
        font = ImageFont.truetype(str(font_path), 34) if font_path.exists() else ImageFont.load_default()
        small = ImageFont.truetype(str(font_path), 24) if font_path.exists() else ImageFont.load_default()
        specs = [
            ("01_chosen", "keep", set(), "QUALITY_PASS"),
            ("02_alternate", "keep", set(), "VARIANT"),
            ("03_detail", "keep", set(), "QUALITY_PASS"),
            ("04_wide", "keep", set(), "QUALITY_PASS"),
            ("05_manual", "keep", {"EYE_UNCERTAIN"}, "MANUAL"),
            ("06_variant", "keep", set(), "VARIANT"),
            ("07_eye_review", "review", {"EYE_UNCERTAIN"}, "EYE_UNCERTAIN"),
            ("08_pose_review", "review", {"HEAD_DOWN_EYE"}, "HEAD_DOWN_EYE"),
            ("09_same_scene", "review", {"SIMILAR_REVIEW"}, "SIMILAR_REVIEW"),
            ("10_duplicate", "reject", {"DUPLICATE"}, "CONFIRMED_DUPLICATE"),
            ("11_blur", "reject", {"BLUR"}, "BLUR"),
            ("12_closed_eyes", "reject", {"EYES_CLOSED"}, "EYES_CLOSED"),
        ]
        rows = []
        for n, (key, action, issues, winning) in enumerate(specs):
            width, height = ((1200, 800) if n % 3 == 0 else (800, 1100) if n % 3 == 1 else (1000, 1000))
            sky, dark, accent = palettes[n % len(palettes)]
            art = Image.new("RGB", (width, height), sky)
            draw = ImageDraw.Draw(art)
            draw.ellipse((width*.67, height*.11, width*.91, height*.11+width*.24), fill=accent)
            draw.polygon([(0, height*.68), (width*.32, height*.38), (width*.72, height*.78),
                          (width, height*.48), (width, height), (0, height)], fill=dark)
            draw.rectangle((width*.22, height*.36, width*.43, height*.73), fill=accent)
            draw.line([(width*.5, height), (width*.62, height*.65), (width*.72, height*.8)], fill=accent, width=8)
            draw.rectangle((0, 0, width, 108), fill="#17232f")
            draw.text((28, 13), "SYNTHETIC UI FIXTURE", fill="#f2ddaa", font=font)
            draw.text((28, 61), key, fill="#e3eaf0", font=small)
            path = pictures / (key + ".jpg")
            art.save(path, quality=95)
            thumb = art.copy()
            thumb.thumbnail((600, 600))
            stream = BytesIO()
            thumb.save(stream, format="PNG")
            decision = PhotoDecision(key, issues=set(issues), auto_keep=action == "keep")
            if key == "05_manual":
                decision.override = True
            row = PhotoAnalysis(
                PhotoAsset(key, path, pictures, path.name, width=width, height=height,
                           captured_at=1700000000 + n, source_dimensions_known=True),
                decision, thumbnail_png=stream.getvalue(),
                sharpness=82.0 if action != "reject" else 38.0,
                status="OK", workflow_version=3,
                quality_evidence={
                    "synthetic_ui_fixture": True,
                    "policy_result": {"action": action, "winning": winning, "rules": []},
                },
            )
            row.source_fingerprints = capture_source_fingerprints((path,))
            # These rectangles refer only to geometric fixture objects.
            # They illustrate projection geometry; they are not detected faces.
            if issues.intersection({"EYE_UNCERTAIN", "HEAD_DOWN_EYE", "EYES_CLOSED", "BLUR"}):
                row.face_regions = [(0.22, 0.36, 0.21, 0.37)]
            rows.append(row)
        representative, spare = rows[0], rows[9]
        for row in (representative, spare):
            row.decision.group_id = "synthetic-group"
            row.quality_evidence["burst_v3"] = {
                "state": "CONFIRMED", "scene_id": "synthetic-scene",
                "set_id": "synthetic-set", "representative_id": representative.asset.asset_id,
                "representative_name": representative.asset.path.name, "duplicate_count": 1,
                "peer_id": representative.asset.asset_id if row is spare else spare.asset.asset_id,
            }
        win = MainWindow(data_dir=work / "isolated-state", workflow_version=3)
        win.resize(1440, 900)
        win.settings = replace(win.settings, workflow_version=3)
        win.source_folder = pictures
        win.raw_folder = None
        win._selected_jpg = pictures
        win._selected_raw = None
        win.folder_model.setRootPath(str(pictures))
        win.tree.setRootIndex(win.folder_model.index(str(pictures)))
        win._refresh_raw_source_label()
        win.model.replace(rows)
        # Persist only this explicit synthetic snapshot to isolated temp state.
        # This makes normal saved-run UI gates visible without invoking analysis.
        run = win.session_catalog.record_run(pictures, None,
            source_mode="JPG_PLUS_RAW", records=rows, settings=win.settings)
        win._active_catalog_run_id = run.run_id
        win.analysis_finished = True
        win._refresh_counters(summary_note="SYNTHETIC UI FIXTURE")
        win.show()
        pump()
        # Scope only the reference image sidebar to synthetic folders after
        # normal set_sources has run. The real default is the user home tree.
        win.folder_model.setRootPath(str(pictures))
        win.tree.setRootIndex(win.folder_model.index(str(pictures)))

        win.keep_btn.click()
        win.view_grid_btn.click()
        win._refresh_counters(summary_note="SYNTHETIC UI FIXTURE")
        capture(win, "ui-fixture-grid", "Native workflow3 grid; six kept synthetic records.")

        win.rej_btn.click()
        win.view_list_btn.click()
        win._refresh_counters(summary_note="SYNTHETIC UI FIXTURE")
        capture(win, "ui-fixture-list", "Native list; three rejected synthetic records.")

        win.keep_btn.click()
        win.grid.setCurrentIndex(win.model.index(0, 0))
        win.view_large_btn.click()
        capture(win, "ui-fixture-large", "Native inline large review; fit image and details.")

        win.view_grid_btn.click()
        win.rej_btn.click()
        detail = PhotoDetailDialog(rows, start_asset_id=spare.asset.asset_id,
            on_set_decision=win.set_manual_choice, review_model=win.model,
            show_details=True, require_source_verification=True, parent=win)
        win.general_settings_dialog.apply_preview_background(detail)
        detail.show()
        pump(12, lambda: detail._verified_worker is None and not detail.peer_image.pixmap().isNull())
        capture(detail, "ui-fixture-detail", "Native detail overlay; left spare, right named representative; synthetic source fingerprint verified, evidence expanded.")
        detail.close()
        pump(.4)

        profile = ProfileEditor(win.profiles, 0)
        profile.show()
        capture(profile, "ui-fixture-profile", "Native profile editor, default synthetic session; no profile edits applied.")
        profile.reject()
        pump(.2)

        settings = win.general_settings_dialog
        settings.show_settings()
        settings.navigation.setCurrentRow(settings.tab_ids.index("appearance"))
        settings.resize(1150, 780)
        capture(settings, "ui-fixture-general", "Native general settings, appearance tab; temporary isolated INI settings.")
        settings.reject()
        pump(.2)
        win.close()
        pump(.5)
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    metadata = dict(
        created_utc=datetime.now(timezone.utc).isoformat(),
        kind="synthetic source-native UI illustrations",
        app_version=__version__, workflow_version=3,
        
        qt_platform=os.environ.get("QT_QPA_PLATFORM"), qt_style=app.style().objectName(),
        source_files_modified=False, real_user_albums_used=False, inference_executed=False,
        fixture_decisions="Assigned explicitly; not predictions or measured real-photograph evidence.",
        fixture_sidebar="Root index scoped to synthetic folder for clean references; actual application default tree is user home.",
        storage="TemporaryDirectory isolated state/catalog/preferences, LOCALAPPDATA thumbnail cache, and synthetic JPEGs, removed after capture.",
        limitations="Screenshots demonstrate these source widgets and fixture states only; no inference accuracy, live-worker analysis, transfer, or all-DPI validation.",
        screenshots=shots,
    )
    path = output / "ui-fixture-provenance.json"
    path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PROVENANCE " + str(path), flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
