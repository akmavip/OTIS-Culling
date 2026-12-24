"""OTIS gallery actions backed by the native session, review and transfer services."""
from __future__ import annotations

import os
from pathlib import Path
from weakref import WeakSet

from PySide6.QtCore import QObject, QThread, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QPushButton, QSizePolicy, QStyle,
    QVBoxLayout,
)

from ..core import record_outcome


SIDEBAR_STYLE = """
QListWidget#otis-folder-results:focus, QPushButton#otis-history-card:focus
{border:1px solid #d7b66d;}
QLineEdit#otis-folder-search {min-height:25px; padding:4px 8px;}
QListWidget#otis-folder-results {background:#101318; color:#c1c9d5; border:0; font:12px 'Segoe UI';}
QListWidget#otis-folder-results::item {height:28px; padding:0 5px;}
QListWidget#otis-folder-results::item:selected {background:#282d36; color:#ecd39f;}
QPushButton#otis-history-card {background:#1a1e25; border:1px solid #353c47; border-radius:5px;}
QPushButton#otis-history-card:hover {background:#20252c;}
QLabel#otis-history-counts {font:11px 'Segoe UI'; color:#a6b5c7;}
"""


class FolderResults(QListWidget):
    """Confirm a search result with Enter."""

    sourceRequested = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.sourceRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class SourceFolders(QObject):
    PATH_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, window, side):
        super().__init__(window)
        self.window = window
        side.parentWidget().setStyleSheet(SIDEBAR_STYLE)
        self.tree = window.tree
        self.fs = window.folder_model
        self.catalog_paths = ()
        self.current_roots = ()
        self.current_source = None

        position = side.indexOf(self.tree)
        self.search = QLineEdit()
        self.search.setObjectName("otis-folder-search")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Lọc thư mục")
        self.search.setAccessibleName("Lọc thư mục")
        side.insertWidget(position, self.search)
        self.results = FolderResults()
        self.results.setObjectName("otis-folder-results")
        self.results.setAccessibleName("Thư mục nguồn phù hợp")
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.sourceRequested.connect(self._choose_result)
        side.insertWidget(position + 2, self.results, 1)
        self.empty = QLabel("Không có thư mục phù hợp.")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignTop)
        side.insertWidget(position + 3, self.empty, 1)
        # v11.18 PD-01: Enter or double-click selects; no separate confirm button.
        self.results.itemDoubleClicked.connect(self.select)
        self.search.textChanged.connect(self.render)
        self._directory_connection = self.fs.directoryLoaded.connect(self._directory_loaded)
        self.render()

    def active_source(self):
        return self.window._selected_source_folder()

    def set_sources(self, roots):
        source = self.active_source()
        if self.current_roots == roots and self.current_source == source:
            return
        self.current_roots = roots
        self.current_source = source
        if source is not None:
            current = self.tree.model().mapFromSource(self.fs.index(str(source)))
            if current.isValid():
                self.tree.setCurrentIndex(current)
                self.tree.scrollTo(current)
        self.render()

    def shutdown(self):
        """Stop filesystem notifications before the sidebar widgets are destroyed."""
        if self._directory_connection is not None:
            QObject.disconnect(self._directory_connection)
            self._directory_connection = None

    @Slot(str)
    def _directory_loaded(self, _path):
        # Disconnect does not remove events already queued by the file model.
        if self._directory_connection is None or self.window._close_pending:
            return
        if self.search.text().strip():
            self.render()

    def _search_paths(self):
        paths = [*self.current_roots, *self.catalog_paths]
        parent_indexes = [self.tree.rootIndex()]
        while parent_indexes:
            parent = parent_indexes.pop()
            proxy = self.tree.model()
            for row in range(proxy.rowCount(parent)):
                index = proxy.index(row, 0, parent)
                path = self.fs.filePath(proxy.mapToSource(index))
                if path:
                    paths.append(Path(path))
                if self.tree.isExpanded(index):
                    parent_indexes.append(index)
        return paths

    def render(self, *_):
        query = self.search.text().strip().casefold()
        self.tree.setVisible(not query)
        previous = self.results.currentItem()
        selected = previous.data(self.PATH_ROLE) if previous is not None else self.current_source
        self.results.clear()
        if query:
            unique = {os.path.normcase(str(path)): path for path in self._search_paths() if path}
            for key, path in sorted(unique.items()):
                if query not in str(path).casefold():
                    continue
                item = QListWidgetItem(self.tree.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon),
                                       path.name or str(path))
                item.setToolTip(str(path))
                item.setData(self.PATH_ROLE, str(path))
                self.results.addItem(item)
                if selected is not None and os.path.normcase(str(selected)) == key:
                    self.results.setCurrentItem(item)
        self.results.setVisible(bool(query and self.results.count()))
        self.empty.setVisible(bool(query and not self.results.count()))

    def _choose_result(self):
        self.select(self.results.currentItem())

    def select(self, item):
        value = item.data(self.PATH_ROLE) if item is not None else None
        if value:
            self.window._select_active_source(Path(value))


class GalleryActions(QObject):
    def __init__(self, window, side):
        super().__init__(window)
        self.window = window
        self.folders = SourceFolders(window, side)
        self.menu = QMenu(window.settings_button)
        self.menu.setObjectName("otis-filter-menu")
        self.menu.setMinimumWidth(235)
        self.menu.setStyleSheet(
            "QMenu{background:#20252d;color:#dce1e9;border:1px solid #3c434e;padding:5px;}"
            "QMenu::item{padding:7px 14px;border-radius:3px;}"
            "QMenu::item:selected{background:#303742;}"
            "QMenu::item:disabled{color:#7f8999;}"
            "QMenu::separator{height:1px;background:#363e48;margin:5px;}"
        )
        self.menu_actions = {}

        def add(key, label, slot, name=None):
            action = self.menu.addAction(label)
            action.setObjectName("otis-filter-" + (name or key))
            action.triggered.connect(slot)
            self.menu_actions[key] = action

        # v11.18 PD-03: no duplicate entries ("Phân tích lại" = the Lọc lại button,
        # "Thư mục JPG / RAW" = the source bar, glossary = filter tooltips).
        # Three groups: Gu / analysis / errors and recovery.
        if window.launch_workflow_version >= 3:
            from PySide6.QtWidgets import QWidgetAction
            profiles = window.profiles
            selectors = QWidgetAction(self.menu)
            selectors.setDefaultWidget(profiles.selectors)
            self.menu.addAction(selectors)
            self.menu.addAction("Thiết lập gu…", lambda: profiles.edit(0))
            self.menu.addAction("Quyết định theo gu…", lambda: profiles.edit(1))
            from .studio_menu import add_scene_actions
            add_scene_actions(self.menu, window)
            self.menu.addSeparator()
            add("fresh", "Phân tích mới · Không dùng cache/lựa chọn cũ", self.analyze_fresh,
                name="fresh-analysis")
        else:
            # Legacy windows do not have the workflow 3 profile editor.
            add("settings", "Cài đặt lọc…", window.open_settings)
        add("source", "Mở thư mục đang lọc", self.open_source)
        self.menu.addSeparator()
        add("errors", "Kiểm tra lỗi…", lambda: window.open_errors())
        add("report", "Lưu báo cáo lỗi", lambda: window.export_error_report())
        add("return", "Trả ảnh đạt về chỗ cũ", self.recover)
        self.menu.aboutToShow.connect(self.prepare_menu)
        window.settings_button.setMenu(self.menu)
        window.rescan_button.clicked.connect(self.analyze)
        window.transfer_button.clicked.connect(self.transfer)

        self.latest = None
        self.history_run = None
        self.history_card = QPushButton()
        self.history_card.setObjectName("otis-history-card")
        self.history_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.history_card.clicked.connect(self.reopen_latest)
        card = QVBoxLayout(self.history_card)
        card.setContentsMargins(9, 6, 9, 6)
        card.setSpacing(3)
        self.history_thumbs = QLabel()
        self.history_title = QLabel()
        self.history_title.setTextFormat(Qt.TextFormat.PlainText)
        self.history_counts = QLabel()
        self.history_counts.setWordWrap(True)
        self.history_counts.setObjectName("otis-history-counts")
        for widget in (self.history_thumbs, self.history_title, self.history_counts):
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            card.addWidget(widget)
        side.addWidget(self.history_card)
        self.table_toast = None
        if window.launch_workflow_version >= 3:
            from .table_toast_dialog import TableToastController

            self.table_toast = TableToastController(window, side)
        self.thumb_key = None
        self.counts = (0, 0)
        self.review_count = 0
        self.watched_workers = WeakSet()
        self.stale_targets = set()
        window.recovery_button.setText("Khôi phục mọi giao dịch…")
        window.recovery_button.setAccessibleName(window.recovery_button.text())
        side.addWidget(window.recovery_button)
        self.refresh_recovery()

        self.model_update = QTimer(self)
        self.model_update.setSingleShot(True)
        self.model_update.setInterval(40)
        self.model_update.timeout.connect(self.refresh)
        for signal in (window.model.modelReset, window.model.rowsInserted,
                       window.model.rowsRemoved, window.model.dataChanged):
            signal.connect(self._queue_model_update)
        # Worker handles can be replaced after a counter refresh (history hydration,
        # settings, transfer). This checks only the flags; it never scans the model.
        self.gate_timer = QTimer(self)
        self.gate_timer.setInterval(150)
        self.gate_timer.timeout.connect(self._refresh_gates)
        self.gate_timer.start()
        self.refresh_history()
        self.refresh()

    def _queue_model_update(self, *_):
        if not self.window._close_pending and self.window.analysis_finished and not self.model_update.isActive():
            self.model_update.start()

    def _idle(self):
        w = self.window
        return not (w._close_pending or w._history_loading or w._source_refresh_timer.isActive() or w._active_workers())

    def _has_preview(self):
        w = self.window
        return bool(w.preview_complete and self.folders.active_source() and w.model.analyses
                    and w.analyze_button.isEnabled())

    def can_analyze(self):
        w = self.window
        if w.launch_workflow_version >= 3:
            return w._has_selected_sources() and self._idle()
        return self._has_preview() and self._idle()

    def _can_choose_sources(self):
        return not self.window._close_pending and (
            self.window.launch_workflow_version >= 3 or self._idle()
        )

    def refresh_recovery(self):
        from .transfer_dialog import has_recovery_transactions
        self.window.recovery_button.setVisible(
            has_recovery_transactions(self.window.session_store.root / "transfer_journals"))

    def _is_stale(self, record):
        return (record.asset.asset_id in self.window._history_stale_ids
                or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics)

    def mark_stale(self, record):
        self.stale_targets.add(record_outcome(record))
        self._refresh_gates()

    def _refresh_outcomes(self, kept=None, rejected=None, review=None):
        w = self.window
        if kept is not None and rejected is not None and review is not None and not w.analysis_finished:
            self.review_count = review
            self.counts = kept, rejected
            self.stale_targets.clear()
            return
        counts = {True: 0, False: 0}
        review_count = 0
        stale = set()
        for row in w.model.analyses:
            target = record_outcome(row)
            if target is not None:
                counts[target] += 1
                if w.analysis_finished and self._is_stale(row):
                    stale.add(target)
            elif row.status == "OK":
                review_count += 1
        self.review_count = review_count
        if w.model.excluded_keep_keys and w.model.filter_index is not None:
            from .review_filters import eligible_keep_ids
            counts[True] = len(eligible_keep_ids(w.model.filter_index, w.model.excluded_keep_keys))
        self.counts = counts[True], counts[False]
        self.stale_targets = stale

    def _has_saved_run(self):
        w = self.window
        return bool(w.analysis_finished and w._active_catalog_run_id and w._active_source_folder())

    def can_transfer(self):
        if not self._has_saved_run() or not self._idle():
            return False
        self._refresh_outcomes()
        self._refresh_gates()
        keep = self.window.settings.transfer_target == "KEEP"
        if keep in self.stale_targets:
            self.window.status_label.setText(self.window.transfer_button.toolTip())
            return False
        return self.counts[0 if keep else 1] > 0

    def _refresh_gates(self):
        w = self.window
        if w._close_pending:
            return
        workers = w._active_workers()
        for worker in workers:
            if isinstance(worker, QThread) and worker not in self.watched_workers:
                self.watched_workers.add(worker)
                worker.finished.connect(self._refresh_gates)
        idle = not workers and not w._history_loading and not w._source_refresh_timer.isActive()
        if w.launch_workflow_version >= 3:
            available = w._has_selected_sources() and idle
            # v11.18 PD-12: Phân tích stays clickable while a stopped run winds down.
            from .stop_gate import can_queue_analysis
            queue = can_queue_analysis(
                workers, w._analysis_worker if w._analysis_stopping else None,
                has_sources=w._has_selected_sources(),
                busy=w._history_loading or w._source_refresh_timer.isActive())
            w.analyze_button.setEnabled(available or queue)
            w.rescan_button.setEnabled(available and w._selected_source_matches_run())
        else:
            w.rescan_button.setEnabled(self._has_preview() and idle)
        keep = w.settings.transfer_target == "KEEP"
        count = self.counts[0 if keep else 1]
        label = f"Chuyển ảnh {'đạt' if keep else 'bỏ'} · {count}"
        if w.transfer_button.text() != label:
            w.transfer_button.setText(label)
            w.transfer_button.setAccessibleName(label)
        stale = keep in self.stale_targets
        reason = ("Có ảnh đã thay đổi trong nhóm này. Hãy phân tích lại trước khi chuyển."
                  if stale else label)
        w.transfer_button.setToolTip(reason)
        w.transfer_button.setAccessibleDescription(reason)
        w.transfer_button.setEnabled(idle and count > 0 and not stale and self._has_saved_run())
        w.recovery_button.setEnabled(idle)
        self.history_card.setEnabled(not w._other_history_workers() if w.launch_workflow_version >= 3 else idle)
        if self.table_toast is not None:
            self.table_toast.refresh(idle)

    def prepare_menu(self):
        self.refresh()
        if "fresh" in self.menu_actions:
            self.menu_actions["fresh"].setEnabled(self.can_analyze())
        source = self.window._active_source_folder()
        self.menu_actions["source"].setEnabled(bool(source and source.is_dir()))
        self.menu_actions["return"].setEnabled(self._idle() and source is not None)
        self.refresh_recovery()

    def refresh(self, *, kept=None, rejected=None, review=None):
        self.model_update.stop()
        w = self.window
        if w._close_pending:
            return
        self._refresh_outcomes(kept, rejected, review)
        self._refresh_gates()
        self.folders.set_sources(tuple(path for path in w._selected_source_roots() if path))
        if self.history_run != w._active_catalog_run_id:
            self.refresh_history()
        else:
            self._render_history()

    def refresh_history(self):
        w = self.window
        if w._close_pending:
            return
        runs = w.session_catalog.list_runs()
        self.history_run = w._active_catalog_run_id
        self.latest = runs[0] if runs else None
        paths = tuple(dict.fromkeys(path for run in runs for path in (run.source_root, run.raw_root)
                                    if path is not None))
        if paths != self.folders.catalog_paths:
            self.folders.catalog_paths = paths
            self.folders.render()
        self._render_history()

    def _render_history(self):
        entry = self.latest
        self.history_card.setVisible(entry is not None)
        if entry is None:
            return
        path = entry.source_root or entry.raw_root
        title = (path.name or str(path)) if path else entry.created_at_utc[:10]
        active = self.window.analysis_finished and entry.run_id == self.window._active_catalog_run_id
        kept = self.counts[0] if active else entry.kept
        rejected = self.counts[1] if active else entry.rejected
        review = self.review_count if active else entry.review_count
        summary = f"{entry.total} ảnh · {kept} ảnh đạt\n{rejected} bỏ · {review} cần duyệt"
        self.history_title.setText(title)
        self.history_counts.setText(summary)
        self.history_card.setToolTip(str(path or title))
        self.history_card.setAccessibleName(f"Mở phiên {title}, {summary}")
        # Only use verified thumbnails already hydrated by the session. The history
        # catalog stores metadata, so opening the app never decodes arbitrary originals.
        rows = self.window.model.analyses[:4] if active else []
        key = (entry.run_id, tuple((r.asset.asset_id, id(r.thumbnail_png)) for r in rows))
        if self.thumb_key == key:
            return
        self.thumb_key = key
        strip = QPixmap(156, 32)
        strip.fill(Qt.GlobalColor.transparent)
        painter = QPainter(strip)
        count = 0
        for record in rows:
            image = QPixmap()
            if record.thumbnail_png and image.loadFromData(record.thumbnail_png):
                crop = image.scaled(38, 32, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                    Qt.TransformationMode.SmoothTransformation)
                painter.drawPixmap(count * 39, 0, crop, (crop.width() - 38) // 2,
                                   (crop.height() - 32) // 2, 38, 32)
                count += 1
        painter.end()
        self.history_thumbs.setPixmap(strip)
        self.history_thumbs.setVisible(count > 0)
        self.history_card.setMinimumHeight(100 if count else 64)

    def reopen_latest(self):
        if not self._idle():
            return
        self.refresh_history()
        entry = self.latest
        if entry is None:
            return
        if any(path is not None and not path.is_dir() for path in (entry.source_root, entry.raw_root)):
            self.window.open_history()
        else:
            self.window.reopen_history_entry(entry)

    def analyze(self):
        w = self.window
        if self.can_analyze():
            fast = (w.analysis_finished and w._active_catalog_run_id is not None and w.launch_workflow_version >= 3
                    and w._selected_source_matches_run() and len(w._preview_assets) == len(w.model.analyses))
            if not fast:
                w.start_analysis()
            elif w.refilter_saved_run() is False:
                from ..diagnostics.delivery_patch import saved_fresh_token
                # Reanalysis of an isolated run remains isolated.
                w.start_analysis(fresh=bool(saved_fresh_token(w.model.analyses)))
        self._refresh_gates()

    def analyze_fresh(self):
        if self.can_analyze() and self.window.launch_workflow_version >= 3:
            self.window.start_analysis(fresh=True)
        self._refresh_gates()

    def transfer(self):
        if self.can_transfer():
            self.window.open_transfer()
        self.refresh()

    def recover(self):
        if self._idle() and self.window._active_source_folder() is not None:
            self.window.open_recovery(album_only=True)

    def open_source(self):
        source = self.window._active_source_folder()
        if not source or not source.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(source))):
            self.window.status_label.setText("Không thể mở thư mục nguồn.")

    def choose_sources(self):
        w = self.window
        if not self._can_choose_sources():
            return
        dlg = QDialog(w)
        dlg.setObjectName("otis-source-chooser")
        dlg.setWindowTitle("Thư mục JPG / RAW")
        dlg.setMinimumWidth(360)
        dlg.setStyleSheet(
            "QDialog{background:#161a20;} QLabel{color:#dce1e9;}"
            "QPushButton{background:#272d36;color:#dce1e9;border:1px solid #414956;"
            "border-radius:4px;padding:6px 12px;}"
        )
        body = QVBoxLayout(dlg)
        choice = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        choice.button(QDialogButtonBox.StandardButton.Close).setText("Đóng")
        choice.rejected.connect(dlg.reject)
        jpg, raw = w._selected_source_roots()
        options = (("JPG", jpg, w._browse_jpg), ("RAW", raw, w._browse_raw))
        if w.launch_workflow_version >= 3 and w.mode.currentIndex() != 2:
            options = (options[w.mode.currentIndex()],)
        for label, path, browse in options:
            name = QLabel(str(path) if path else "Chưa chọn")
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setWordWrap(True)
            button = QPushButton(f"Chọn thư mục {label}…")
            button.setObjectName("otis-choose-" + label.lower())
            def choose(checked=False, action=browse):
                dlg.accept()
                if self._can_choose_sources():
                    action()
            button.clicked.connect(choose)
            body.addWidget(name)
            body.addWidget(button)
        body.addWidget(choice)
        dlg.exec()
        dlg.deleteLater()


def install_actions(window, side: QVBoxLayout):
    window.otis_actions = GalleryActions(window, side)
    # v11.19 OD-4 (T3): "Gu của studio" is hidden; its data and code are kept. Without the
    # dialog no shoot can be named, so no studio vote or eye correction becomes learnable.
    return window.otis_actions
