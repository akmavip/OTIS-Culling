"""Drive OTIS v3 on a visible Windows desktop and record each observed UI outcome.

Run with the working tree's Windows Python and PYTHONPATH=src. The fixture and
session store are created in a new temporary directory. Use --report FILE.json.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from PIL import Image, ImageDraw
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QScrollArea

from otis_culling.app import MainWindow
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.desktop.history_dialog import HistoryDialog


def make_album(root):
    root.mkdir()
    for i in range(32):
        # Three interchangeable files plus distinctive tall frames. A portrait
        # preview also leaves a clickable letterbox on small workstation screens.
        k = max(0, i - 2)
        image = Image.new("RGB", (320, 560), ((31 * k + 55) % 230, 108, 142))
        draw = ImageDraw.Draw(image)
        for j in range(16):
            x = (7 * k + 19 * j) % 280
            y = (17 * k + 37 * j) % 525
            draw.rectangle((x, y, x + 29, y + 25), fill="#e4da76")
        draw.text((14, 20), f"OTIS {k}", fill="black")
        image.save(root / f"Frame-{i:02d}.jpg", quality=92)


class NativeMouse:
    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.user.WindowFromPoint.argtypes = [wintypes.POINT]
        self.user.WindowFromPoint.restype = wintypes.HWND
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        self.user.mouse_event.argtypes = [wintypes.DWORD] * 4 + [ctypes.c_size_t]
        self.initial = QCursor.pos()

    def click(self, point, window):
        QCursor.setPos(point)
        QTest.qWait(35)
        physical = wintypes.POINT()
        if not self.user.GetCursorPos(ctypes.byref(physical)):
            raise OSError("Windows did not report the pointer position")
        # A Qt modal can be active one event turn before the compositor
        # presents its translucent backdrop. Never click a foreign window.
        expected = int(window.winId())
        end = monotonic() + 2.
        while True:
            handle = self.user.WindowFromPoint(physical)
            pid = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
            actual = self.user.GetAncestor(handle, 2)
            if pid.value == os.getpid() and actual == expected:
                break
            if monotonic() >= end:
                raise RuntimeError(f"Point {point.toTuple()} did not reach window {expected}, "
                                   f"hit {actual} (PID {pid.value})")
            QTest.qWait(25)
        self.user.mouse_event(2, 0, 0, 0, 0)
        self.user.mouse_event(4, 0, 0, 0, 0)

    def widget(self, widget):
        assert widget.isVisible() and widget.isEnabled(), widget.accessibleName() or widget.text()
        # At 125% the detail action sits below the fold in its scroll area.
        owner = widget.parentWidget()
        while owner is not None:
            if isinstance(owner, QScrollArea):
                owner.ensureWidgetVisible(widget)
            owner = owner.parentWidget()
        QTest.qWait(30)
        visible = widget.visibleRegion().boundingRect()
        assert not visible.isEmpty(), widget.accessibleName() or widget.text()
        point = widget.mapToGlobal(visible.center())
        hit = QApplication.widgetAt(point)
        assert hit is widget or (hit and widget.isAncestorOf(hit)), widget.accessibleName() or widget.text()
        self.click(point, widget.window())


class Smoke:
    def __init__(self, app, window, album, report):
        self.app, self.window, self.album, self.report = app, window, album, report
        self.mouse = NativeMouse()
        self.started = monotonic()
        self.results = []
        self.action = "show v3 workspace"
        self.steps = self.journey()
        self.failed = False
        self.completed = False

    def record(self, status, detail=None):
        row = {"action": self.action, "status": status, "seconds": round(monotonic() - self.started, 2)}
        if detail is not None:
            row["detail"] = detail
        self.results.append(row)
        print(json.dumps(row, ensure_ascii=True), flush=True)
        self.report.write_text(json.dumps(self.results, indent=2, ensure_ascii=False), encoding="utf-8")

    def check(self, caption, predicate, timeout=10):
        self.action = caption
        end = monotonic() + timeout
        while not predicate():
            if monotonic() >= end:
                raise AssertionError("Timed out. " + self.window.status_label.text())
            yield 20
        self.record("PASS")

    def tick(self):
        try:
            delay = next(self.steps)
        except StopIteration:
            self.completed = True
            self.finish()
        except Exception as exc:
            self.failed = True
            self.record("FAIL", f"{type(exc).__name__}: {exc}")
            self.finish()
        else:
            QTimer.singleShot(delay, self.tick)

    def finish(self):
        QCursor.setPos(self.mouse.initial)
        modal = self.app.activeModalWidget()
        if modal is not None:
            modal.reject()
        self.window.close()
        # Qt may need to process a worker's final signal before close is accepted.
        if self.window.isVisible():
            QTimer.singleShot(100, self.finish)
        else:
            self.app.quit()

    def click_widget(self, widget):
        self.action = "click " + (widget.accessibleName() or widget.text() or widget.objectName())
        self.mouse.widget(widget)

    def modal(self):
        dialog = self.app.activeModalWidget()
        return dialog if isinstance(dialog, PhotoDetailDialog) else None

    def outside(self):
        dialog = self.modal()
        # Click the middle of the visible margin, clear of Windows resize borders.
        x = max(1, dialog.panel.geometry().left() // 2)
        point = QPoint(x, dialog.height() // 2)
        assert dialog.childAt(point) is None
        self.mouse.click(dialog.mapToGlobal(point), dialog)

    def grid_target(self, role, dialog=None, exclude=None):
        grid = self.window.grid
        for i in range(grid.model().rowCount()):
            index = grid.model().index(i, 0)
            record = grid.model().get(index)
            if record.asset.asset_id == exclude:
                continue
            rect = grid.visualRect(index)
            controls = grid.card_delegate.card_action_rects(rect)
            box = controls.get(role, grid.card_delegate.image_rect(rect)).intersected(grid.viewport().rect())
            if box.isEmpty():
                continue
            points = [box.center()]
            if role == "photo":
                for fx in (0.2, 0.5, 0.8):
                    for fy in (0.3, 0.65, 0.85):
                        points.append(QPoint(box.left() + int(fx * box.width()),
                                             box.top() + int(fy * box.height())))
            for point in points:
                if grid.indexAt(point) != index:
                    continue
                action = grid._hit_card_action(index, point)
                if (role == "photo" and action is not None) or (role != "photo" and action != role):
                    continue
                pos = grid.viewport().mapToGlobal(point)
                if not dialog and QApplication.widgetAt(pos) is not grid.viewport():
                    continue
                if dialog:
                    hit = dialog.childAt(dialog.mapFromGlobal(pos))
                    if hit is not None and hit not in (dialog.panel, dialog.scroll.viewport(), dialog.evidence_panel):
                        continue
                return pos, record
        raise AssertionError(f"No visible background over {role} on this workspace")

    def snapshot(self):
        w = self.window
        return (tuple(w.model.get(index).asset.asset_id for index in w.grid.selectedIndexes()),
                {r.asset.asset_id: (r.decision.override, r.decision.revision) for r in w.model.analyses})

    def journey(self):
        w = self.window
        yield from self.check("show v3 workspace", lambda: w.isVisible() and w.launch_workflow_version == 3)
        self.action = "submit source path"
        w.path_entry.setFocus()
        w.path_entry.setText(str(self.album))
        QTest.keyClick(w.path_entry, Qt.Key.Key_Return)
        yield from self.check("source selection waits for Analyze",
                              lambda: w._analysis_worker is None and w.analyze_button.isEnabled())
        self.click_widget(w.analyze_button)
        yield from self.check("Analyze starts live review",
                              lambda: w.review_now_button.isEnabled() and w.review_now_button.isVisible(), 120)
        self.click_widget(w.pause_button)
        yield from self.check("pause running review", lambda: w.resume_button.isVisible() and w.resume_button.isEnabled())
        self.click_widget(w.review_now_button)
        yield from self.check("open first live result", lambda: self.modal() is not None)
        self.outside()
        yield from self.check("dismiss live detail", lambda: self.modal() is None)
        recent = w.live_lanes.photo_list
        yield from self.check("show live result rows", lambda: recent.isVisible() and recent.count() > 0)
        item = recent.item(0)
        origin = item.data(Qt.ItemDataRole.UserRole)
        point = recent.viewport().mapToGlobal(recent.visualItemRect(item).center())
        self.mouse.click(point, w)
        yield from self.check("select a live result row", lambda: recent.currentItem() is item)
        QTimer.singleShot(0, lambda: QTest.keyClick(recent, Qt.Key.Key_Return))
        yield from self.check("open selected live result", lambda: self.modal() and self.modal().active_asset_id == origin)
        self.outside()
        yield from self.check("return to paused live results", lambda: self.modal() is None and w.resume_button.isVisible())
        self.click_widget(w.resume_button)
        yield from self.check("resume live review", lambda: not w.resume_button.isVisible())
        yield from self.check("finish one 32-photo session", lambda: w.analysis_finished and
                              len(w.model.analyses) == 32 and len(w.session_catalog.list_runs()) == 1, 240)
        yield from self.check("show results grid", lambda: w.grid.isVisible())

        for mode, button, role, count in (("grid", w.view_grid_btn, "photo", 1),
                                          ("list", w.view_list_btn, "keep", 2)):
            self.action = f"switch to {mode}"
            self.click_widget(button)
            yield from self.check(self.action, lambda: w.grid.display_mode == mode.upper())
            point, opened = self.grid_target("expand")
            self.action = f"open detail from {mode}"
            self.mouse.click(point, w)
            yield from self.check(self.action, lambda: self.modal() and self.modal().active_asset_id == opened.asset.asset_id)
            d = self.modal()
            yield from self.check(f"decode {mode} preview", lambda: d.preview_size_button.isEnabled())
            self.click_widget(d.zoom_in_button)
            yield from self.check(f"zoom inside {mode} detail", lambda: d.current_zoom > 1)
            self.click_widget(d.fit_button)
            yield from self.check(f"fit inside {mode} detail", lambda: d.current_zoom == 1)
            baseline = self.snapshot()
            point, target = self.grid_target(role, dialog=d, exclude=opened.asset.asset_id)
            finishes = []
            d.finished.connect(finishes.append)
            self.action = f"{count} physical click(s) over another {role}"
            self.mouse.click(point, d)
            if count == 2:
                # Deliver the second native down close to the measured system deadline.
                yield max(20, self.app.styleHints().mouseDoubleClickInterval() - 90)
                assert self.modal() is None, "First physical press did not dismiss A"
                self.mouse.click(point, w)
            yield 100
            yield from self.check(self.action, lambda: self.modal() is None and len(finishes) == 1 and
                                  self.snapshot() == baseline)
            if role == "keep":
                rid = target.asset.asset_id
                old = baseline[1][rid][0]
                self.mouse.click(point, w)
                yield from self.check("fresh click toggles only B", lambda: w.model.find(rid).decision.override != old
                                      and all(r.decision.override == baseline[1][r.asset.asset_id][0]
                                              for r in w.model.analyses if r.asset.asset_id != rid))
                self.click_widget(w.undo_button)
                yield from self.check("undo B", lambda: w.model.find(rid).decision.override == old)
                self.click_widget(w.redo_button)
                yield from self.check("redo B", lambda: w.model.find(rid).decision.override != old)

        self.click_widget(w.view_grid_btn)
        yield from self.check("show issue badges in grid", lambda: w.grid.display_mode == "GRID")
        self.action = "open an issue badge"
        grid = w.grid
        located = None
        for row in range(w.model.rowCount()):
            index = w.model.index(row, 0)
            rec = w.model.get(index)
            if not rec.decision.issues:
                continue
            grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
            yield 70
            for badge, _, rect in grid.card_delegate.badge_layout(grid.visualRect(index), rec.decision.issues):
                point = rect.center()
                global_point = grid.viewport().mapToGlobal(point)
                if (grid.indexAt(point) == index and grid._hit_card_action(index, point) == "issue:" + badge.code
                        and QApplication.widgetAt(global_point) is grid.viewport()):
                    located = (global_point, rec.asset.asset_id, badge.code)
                    break
            if located:
                break
        assert located, "The completed synthetic duplicate set has no visible badge"
        self.mouse.click(located[0], w)
        yield from self.check(self.action, lambda: self.modal() and self.modal().active_asset_id == located[1]
                              and self.modal().focus_issue == located[2])
        evidence = self.modal()
        self.click_widget(evidence.subject_button)
        yield from self.check("open subject and camera intent",
                              lambda: self.app.activeModalWidget() and self.app.activeModalWidget().windowTitle() == "Người và góc máy trong cảnh")
        subjects = self.app.activeModalWidget()
        QTest.keyClick(subjects.intent, Qt.Key.Key_End)
        yield from self.check("choose a scene intent draft", lambda: subjects.intent.currentIndex() == subjects.intent.count() - 1)
        QTest.keyClick(subjects, Qt.Key.Key_Escape)
        yield from self.check("return to the same evidence photo", lambda: self.modal() is evidence)
        self.outside()
        yield from self.check("dismiss issue evidence on its background", lambda: self.modal() is None)

        for caption, title in (("Nhóm để ghép mặt…", "Nhóm để ghép"),
                               ("Gu của studio…", "Gu của studio")):
            self.action = "open menu for " + caption
            self.click_widget(w.settings_button)
            menu = w.settings_button.menu()
            yield from self.check(self.action, menu.isVisible)
            assert all(a.objectName() != "otis-studio-vision" for a in menu.actions())
            action = next(a for a in menu.actions() if a.text() == caption and a.isEnabled())
            self.mouse.click(menu.mapToGlobal(menu.actionGeometry(action).center()), menu)
            yield from self.check("open " + caption, lambda: self.app.activeModalWidget() and
                                  self.app.activeModalWidget().windowTitle() == title)
            tool = self.app.activeModalWidget()
            if hasattr(tool, "matrix"):
                yield from self.check("show retouch frame matrix", lambda: tool.scene.count() > 0 and tool.base.count() >= 2)
            if hasattr(tool, "studio"):
                yield from self.check("show studio genre choices", lambda: tool.studio is not None and tool.studio.genre.count() >= 2)
            QTest.keyClick(tool, Qt.Key.Key_Escape)
            yield from self.check("return from " + caption, lambda: self.app.activeModalWidget() is None)

        self.action = "switch to large review"
        self.click_widget(w.view_large_btn)
        yield from self.check(self.action, lambda: w.large_review.isVisible())
        initial = w.large_review.active_asset_id
        self.click_widget(w.large_review.next_button)
        yield from self.check("next large photo", lambda: w.large_review.active_asset_id != initial)
        self.click_widget(w.large_review.previous_button)
        yield from self.check("previous large photo", lambda: w.large_review.active_asset_id == initial)
        self.click_widget(w.large_review.detail_button)
        yield from self.check("open from large review", lambda: self.modal() and self.modal().active_asset_id == initial)
        self.click_widget(self.modal().title_close)
        yield from self.check("close detail with X", lambda: self.modal() is None)

        self.action = "open session history"
        self.click_widget(w.history_button)
        yield from self.check(self.action, lambda: isinstance(self.app.activeModalWidget(), HistoryDialog))
        history = self.app.activeModalWidget()
        self.click_widget(history.open_button)
        yield from self.check("reopen existing session", lambda: w._history_active and
                              self.app.activeModalWidget() is None and not w._active_workers(), 120)
        self.click_widget(w.view_list_btn)
        yield from self.check("view reopened result list", lambda: w.grid.isVisible() and w.grid.display_mode == "LIST")
        index_point, _ = self.grid_target("expand")
        self.mouse.click(index_point, w)
        yield from self.check("open history detail", lambda: self.modal() is not None)
        QTest.keyClick(self.modal(), Qt.Key.Key_Escape)
        yield from self.check("Esc returns to existing session", lambda: self.modal() is None
                              and len(w.session_catalog.list_runs()) == 1)


def use_synthetic_measurements(stack):
    """Keep UI and worker paths real while isolating the two measurement providers."""
    from otis_culling.models import isolated_face, variant_landmarks

    class NoFace:
        review_only = True

        def __init__(self, *args, **kwargs):
            pass

        def analyze(self, rgb):
            # Leave enough time to interact with the streaming controls.
            sleep(.1)
            return dict(eye_status="NO_FACE", face_count=0, face_regions=[], issues=[], diagnostics=[])

        def close(self):
            pass

    def no_pose(record, rgb, *, should_cancel=None):
        record.quality_evidence["variant_observation"] = dict(
            version=1, status="UNKNOWN", people=[], size=[rgb.shape[1], rgb.shape[0]],
        )

    stack.enter_context(patch.object(isolated_face, "IsolatedFaceAnalyzer", NoFace))
    stack.enter_context(patch.object(variant_landmarks, "measure_variants", no_pose))
    stack.enter_context(patch.dict(sys.modules, {"mediapipe": None}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--synthetic-providers", action="store_true",
                        help="Exercise Windows controls using fixed face and pose results.")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Requires an interactive Windows desktop")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        if args.synthetic_providers:
            use_synthetic_measurements(stack)
        scratch = stack.enter_context(TemporaryDirectory(prefix="otis-v3-smoke-"))
        root = Path(scratch)
        album = root / "album"
        make_album(album)
        app = QApplication.instance() or QApplication(sys.argv[:1])
        if app.platformName() != "windows":
            parser.error("Requires the windows QPA platform for native input")
        window = MainWindow(data_dir=root / "state", workflow_version=3)
        window.showMaximized()
        window.raise_()
        window.activateWindow()
        smoke = Smoke(app, window, album, args.report)
        QTimer.singleShot(200, smoke.tick)
        app.exec()
        if not smoke.completed and not smoke.failed:
            smoke.failed = True
            smoke.record("FAIL", "The application exited before the last smoke check")
        return int(smoke.failed)


if __name__ == "__main__":
    raise SystemExit(main())
