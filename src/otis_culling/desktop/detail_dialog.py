"""CM11 interactive detail viewer. Bounded decode, real ROI, no source changes."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Callable, Sequence

from PySide6.QtCore import QEvent, QRectF, QSize, QSignalBlocker, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget
)

from ..engine import PhotoAnalysis
from ..ui import read_bounded_preview
from ..media.face_evidence import FaceRegion, project_roi
from ..media.full_preview import FullPreviewWorker, needs_full_frame, true_zoom_percent
from ..media.thumbnail_service import ThumbnailService
from ..sources.fingerprints import FingerprintCancelled
from ..workflows.reclassification_evidence import verified_source_preview
from .detail_decision import bind_review_shortcuts, comparison_record, detail_summary, display_name, measured_subjects
from .detail_overlay import DetailOverlay
from .issue_presentation import (
    comparison_status_text, decision_label, displayed_outcome, issue_badges, measured_face_rectangles,
)


class _VerifiedDetailWorker(QThread):
    def __init__(self, record: PhotoAnalysis, generation: int, parent, *, peer=False, verify=True):
        super().__init__(parent)
        self.setObjectName("photoSourceVerification")
        self.record = replace(
            record, asset=replace(record.asset), source_fingerprints=deepcopy(record.source_fingerprints),
        )
        self.peer = peer
        self.verify = verify
        self.generation = generation
        self.fresh = None
        self.png = None
        self.used_thumbnail_fallback = False

    def is_cancelled(self) -> bool:
        return self.isInterruptionRequested()

    def run(self):
        def decode(digest):
            # V11.4: RAW uses the same verified 1600px service path as JPG;
            # the analysis thumbnail is only a fallback on decode failure.
            result = ThumbnailService().get(
                self.record.asset, size=1600, decoder_version="verified-detail-v1:" + digest, cancel=self,
            )
            if result.png:
                return result.png
            self.used_thumbnail_fallback = True
            return self.record.thumbnail_png or None

        try:
            if self.verify:
                self.fresh, self.png = verified_source_preview(
                    self.record, decode, should_cancel=self.is_cancelled,
                )
            elif not self.is_cancelled():
                self.fresh, self.png = True, decode("local")
        except (FingerprintCancelled, OSError, ValueError):
            pass


PREFETCH_COUNT = 3


class _PrefetchWorker(QThread):
    """Fill only the bounded disk cache; never publish decoded pixels to a widget."""

    def __init__(self, records, generation, parent):
        super().__init__(parent)
        self.setObjectName("photoDetailPrefetch")
        self.generation = generation
        self.records = tuple(
            replace(record, asset=replace(record.asset),
                    source_fingerprints=deepcopy(record.source_fingerprints))
            for record in records
        )
        self.completed_ids = []

    def is_cancelled(self):
        return self.isInterruptionRequested()

    def run(self):
        # Private RAM cache, shared atomic disk files. One service for this batch.
        thumbnails = ThumbnailService()
        for record in self.records:
            if self.is_cancelled():
                return
            def decode(digest):
                return thumbnails.get(record.asset, size=1600,
                                      decoder_version="verified-detail-v1:" + digest,
                                      cancel=self).png
            try:
                fresh, png = verified_source_preview(record, decode, should_cancel=self.is_cancelled)
            except FingerprintCancelled:
                return
            except (OSError, ValueError):
                continue
            if self.is_cancelled():
                return
            if fresh and png:
                self.completed_ids.append(record.asset.asset_id)
        thumbnails.cache.clear_memory()


class PhotoDetailDialog(DetailOverlay):
    """Zoom / Fit / previous / next; all images are locally decoded <=1600px."""
    workersDrained = Signal()

    def __init__(self, records: Sequence[PhotoAnalysis], *,
                 start_asset_id: str,
                 on_toggle: Callable[[str], None] | None = None,
                 on_set_decision: Callable[[str, bool], None] | None = None,
                 on_keyboard_decision: Callable[[str, bool], int] | None = None,
                 on_keep_pair: Callable[[str, str], int] | None = None,
                 review_model=None,
                 focus_issue: str | None = None, show_details=False, show_results=True,
                 require_source_verification: bool = False,
                 enable_prefetch: bool = False,
                 keep_only_keyboard: bool = False,
                 review_queue=None,
                 parent=None):
        super().__init__(parent, start_asset_id)
        self._related_order = review_model is None or review_model.related_order
        self.records = self._review_records(records)
        ids = [rec.asset.asset_id for rec in self.records]
        if not ids or start_asset_id not in ids:
            raise ValueError("DETAIL_ASSET_NOT_FOUND")
        self.index = ids.index(start_asset_id)
        self._positions = {key: i for i, key in enumerate(ids)}
        self._review_model = review_model
        self._source_key = None
        self._raw_frame = QImage()
        self._drawn_evidence = None
        self._show_results = bool(show_results)
        self._source_stale = False
        self._pressed_choice = None
        self.on_set_decision = on_set_decision
        self.on_keyboard_decision = on_keyboard_decision or on_set_decision
        self.on_keep_pair = on_keep_pair
        self._pressed_pair = None
        self._keep_only_keyboard = bool(keep_only_keyboard)
        self._review_queue = None if review_queue is None else tuple(review_queue)
        self._choice_busy = False
        self.current_zoom = 1.0
        self._fit_scale = True
        self._preview_pixmap = QPixmap()
        self.rendered_face_rectangles: tuple[tuple[float, float, float, float], ...] = ()
        self.on_toggle = on_toggle
        self.focus_issue = focus_issue
        self.thumbnails = ThumbnailService()
        self._require_source_verification = require_source_verification
        self._frame_generation = 0
        self._verified_worker: _VerifiedDetailWorker | None = None
        self._pending_verified = None
        self._pending_peer = None
        self._peer_key = None
        self._peer_generation = 0
        self._peer_pixmap = QPixmap()
        self._peer_record = None
        self._peer_timer = QTimer(self)
        self._peer_timer.setSingleShot(True)
        self._peer_timer.timeout.connect(self._start_verified_frame)
        self._close_pending = False
        self._workers_drained = False
        self._enable_prefetch = bool(enable_prefetch)
        self._prefetch_worker: _PrefetchWorker | None = None
        self._prefetch_attempted_generation = None
        self._full_worker: FullPreviewWorker | None = None
        self._full_asset_id = None
        self._rendered_main_w = 0
        self._zoom_settle = QTimer(self)
        self._zoom_settle.setSingleShot(True)
        self._zoom_settle.timeout.connect(self._start_full_frame)
        self._evidence_frame = QImage()
        self._evidence_regions: list[tuple[str, tuple[float, float, float, float]]] = []
        self._evidence_asset_id: str | None = None
        self.setWindowTitle("Chi tiết ảnh")
        self.resize(1100, 760)
        if parent is None:
            self.setMinimumSize(680, 520)
        self.setStyleSheet(
            "QWidget#photoDetailPanel {background:#111318;color:#e5eaf0;border-radius:7px;}"
            "QLabel {color:#e5eaf0;}"
            "QPushButton {background:#262b35;color:white;"
            "border:1px solid #454c58;border-radius:5px;padding:6px 10px;}"
            "QPushButton:checked {background:#354d62;border-color:#83aecb;}"
            "QPushButton:focus {border:2px solid #e5eaf0;}"
        )

        layout = QVBoxLayout(self.panel)
        toolbar = QHBoxLayout()
        self.previous_button = QPushButton("← Ảnh trước")
        self.next_button = QPushButton("Ảnh sau →")
        self.fit_button = QPushButton("Vừa khung")
        self.preview_size_button = QPushButton("100%")
        self.zoom_out_button = QPushButton("−")
        self.zoom_in_button = QPushButton("+")
        self.relation_button = QPushButton()
        self.relation_button.setObjectName("detailDuplicateRelation")
        self.relation_button.clicked.connect(self._open_scene)
        self.zoom_label = QLabel("100%")
        for button, callback in (
            (self.previous_button, self.previous_photo),
            (self.next_button, self.next_photo),
            (self.fit_button, self.fit_to_window),
            (self.preview_size_button, self.show_preview_at_100_percent),
            (self.zoom_out_button, self.zoom_out),
            (self.zoom_in_button, self.zoom_in),
        ):
            button.clicked.connect(callback)
            button.setAccessibleName(button.text())
            toolbar.addWidget(button)
        toolbar.addWidget(self.zoom_label)
        self.full_status_label = QLabel("")
        toolbar.addWidget(self.full_status_label)
        toolbar.addStretch()
        from .photo_actions import close_photo
        self.title_close = close_photo(self.reject)
        toolbar.addWidget(self.title_close)
        layout.addLayout(toolbar)

        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-size:16px; font-weight:600;")
        self.summary.hide()
        self._pan_origin = None
        images = QHBoxLayout()
        layout.addLayout(images, 1)
        self.main_pane, self.main_caption, self.scroll, self.image_label = self._make_pane(images)
        self.peer_pane, self.peer_caption, self.peer_scroll, self.peer_image = self._make_pane(images)
        self._fit_resize = QTimer(self)
        self._fit_resize.setSingleShot(True)
        self._fit_resize.timeout.connect(self._render_preview)
        self._preview_viewports = (self.scroll.viewport(), self.peer_scroll.viewport())
        for viewport in self._preview_viewports:
            viewport.installEventFilter(self)

        options = QHBoxLayout()
        self.compare_button = QPushButton("So hai ảnh")
        self.compare_button.setCheckable(True)
        self.compare_button.setChecked(True)
        self.compare_button.setAccessibleName("Hiện hai ảnh cạnh nhau")
        self.compare_button.toggled.connect(lambda _: self.refresh_current())
        options.addWidget(self.compare_button)
        self.evidence_button = QPushButton("Xem chi tiết")
        self.evidence_button.setCheckable(True)
        self.evidence_button.setAccessibleName("Xem chi tiết lý do giữ hoặc bỏ")
        options.addWidget(self.evidence_button)
        options.addWidget(self.relation_button)
        options.addStretch()
        layout.addLayout(options)

        evidence_area = QScrollArea()
        evidence_area.setWidgetResizable(True)
        evidence_area.setMaximumHeight(170)
        evidence_area.setAccessibleName("Chi tiết phép đo")
        evidence_area.setStyleSheet("QScrollArea { border:0; background:transparent; }")
        evidence_content = QWidget()
        evidence_content.setObjectName("photoDetailEvidence")
        evidence_content.setStyleSheet("QWidget#photoDetailEvidence { background:#171a20; }")
        evidence_details = QVBoxLayout(evidence_content)
        evidence_area.setWidget(evidence_content)
        layout.addWidget(evidence_area)
        evidence_details.addWidget(self.summary)
        self.summary.show()
        self.evidence_button.setChecked(show_details or focus_issue is not None)
        self._evidence_area = evidence_area
        self.evidence_button.setVisible(self._show_results)
        evidence_area.setVisible(self._show_results and self.evidence_button.isChecked())
        self.evidence_button.toggled.connect(lambda checked: evidence_area.setVisible(self._show_results and checked))
        self.evidence_button.toggled.connect(lambda _: self.refresh_current())

        self.metadata_label = QLabel()
        self.issues_label = QLabel()
        self.issues_label.setTextFormat(Qt.TextFormat.PlainText)
        self.issues_label.setWordWrap(True)
        self.issues_label.setStyleSheet("color:#b8c4d1;")
        self.technical_toggle = QToolButton()
        self.technical_toggle.setText("Chi tiết kỹ thuật ▸")
        self.technical_toggle.setCheckable(True)
        self.technical_toggle.setChecked(False)
        self.technical_label = QLabel()
        self.technical_label.setWordWrap(True)
        self.technical_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.technical_label.setVisible(False)
        self.technical_toggle.toggled.connect(self._toggle_technical)
        self.metadata_label.setTextFormat(Qt.TextFormat.PlainText)
        self.metadata_label.setWordWrap(True)
        evidence_details.addWidget(self.metadata_label)
        self.evidence_notice = QLabel("Không có tọa độ khuôn mặt đã đo cho lỗi này.")
        self.evidence_notice.setObjectName("face-evidence-notice")
        self.evidence_notice.setWordWrap(True)
        evidence_details.addWidget(self.evidence_notice)

        self.evidence_panel = QWidget(self)
        evidence_layout = QHBoxLayout(self.evidence_panel)
        evidence_layout.setContentsMargins(0, 0, 0, 0)
        self.evidence_image = QLabel("Vùng mặt")
        self.evidence_image.setObjectName("face-evidence-preview")
        self.evidence_image.setAccessibleName("Ảnh phóng to vùng mặt đã đo")
        self.evidence_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.evidence_image.setFixedSize(196, 112)
        self.evidence_image.setStyleSheet("background:#0a0b0f;")
        evidence_layout.addWidget(self.evidence_image)
        evidence_controls = QVBoxLayout()
        self.evidence_title = QLabel("Vùng mặt đã đo")
        evidence_controls.addWidget(self.evidence_title)
        self.evidence_selector = QComboBox()
        self.evidence_selector.setObjectName("face-evidence-selector")
        self.evidence_selector.setAccessibleName("Chọn khuôn mặt")
        self.evidence_selector.currentIndexChanged.connect(self._show_evidence_region)
        evidence_controls.addWidget(self.evidence_selector)
        evidence_controls.addStretch()
        evidence_layout.addLayout(evidence_controls)
        evidence_layout.addStretch()
        evidence_details.addWidget(self.evidence_panel)
        evidence_details.addWidget(self.issues_label)
        evidence_details.addWidget(self.technical_toggle)
        evidence_details.addWidget(self.technical_label)

        footer = QHBoxLayout()
        from .subject_controls import install_scene_button
        self.subject_button = install_scene_button(self, evidence_details)
        from .photo_actions import style_decision
        self.keep_button = QPushButton("Giữ ảnh")
        self.reject_button = QPushButton("Bỏ ảnh")
        footer.addStretch()
        self.decision_target = QLabel()
        self.decision_target.setTextFormat(Qt.TextFormat.PlainText)
        footer.addWidget(self.decision_target)
        for control, keep in ((self.keep_button, True), (self.reject_button, False)):
            control.setAccessibleName(control.text())
            style_decision(control, keep)
            control.pressed.connect(lambda value=keep: self._remember_choice(value))
            control.clicked.connect(lambda checked=False, value=keep: self._choose(value))
            footer.addWidget(control)
        self.keep_pair_button = QPushButton("Giữ cả 2 (Nguồn ghép)")
        self.keep_pair_button.setAccessibleName(self.keep_pair_button.text())
        self.keep_pair_button.setAutoDefault(False)
        self.keep_pair_button.setVisible(False)
        self.keep_pair_button.pressed.connect(self._remember_pair)
        self.keep_pair_button.clicked.connect(self._choose_pair)
        footer.addWidget(self.keep_pair_button)
        layout.addLayout(footer)

        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=self.previous_photo)
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=self.next_photo)
        if self._keep_only_keyboard:
            bind_review_shortcuts(self, self._decide_from_keyboard)
        self.watch_background(self.scroll.viewport(), self.peer_scroll.viewport(), self.evidence_panel)
        if review_model is not None:
            review_model.dataChanged.connect(self._rows_updated)
            review_model.recordUpdated.connect(self._record_updated)
            review_model.modelReset.connect(self._model_reset)
        self._render()

    def _make_pane(self, layout):
        pane = QWidget()
        column = QVBoxLayout(pane)
        column.setContentsMargins(0, 0, 0, 0)
        caption = QLabel()
        caption.setTextFormat(Qt.TextFormat.PlainText)
        caption.setWordWrap(True)
        column.addWidget(caption)
        scroll = QScrollArea()
        scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image = QLabel()
        image.setTextFormat(Qt.TextFormat.PlainText)
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image.setStyleSheet("background:#0a0b0f;")
        image.installEventFilter(self)
        scroll.setWidget(image)
        column.addWidget(scroll, 1)
        layout.addWidget(pane, 1)
        return pane, caption, scroll, image

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_peer is not None:
            self._peer_timer.start(0)
        self._schedule_prefetch()

    @property
    def active_asset_id(self) -> str:
        return self.records[self.index].asset.asset_id

    def _open_scene(self):
        owner = self._workspace
        if hasattr(owner, "open_group_review"):
            owner.open_group_review(self.active_asset_id)
            self.refresh_unbound_records(owner.model)

    def refresh_unbound_records(self, model):
        if self._review_model is None:
            self.records = [model.find(r.asset.asset_id) or r for r in self.records]
            self.refresh_current()

    def append_scene_records(self, additions):
        self._order_navigation([*self.records, *additions])

    def _review_records(self, records):
        if not self._related_order:
            return list(records)
        from .review_order import review_order
        rows, _ = review_order(records)
        return rows

    def _order_navigation(self, records):
        anchor = self.active_asset_id
        self.records = self._review_records(records)
        self._positions = {row.asset.asset_id:i for i, row in enumerate(self.records)}
        self.index = self._positions[anchor]

    def _rows_updated(self, first, last, _roles):
        for row in range(first.row(), last.row() + 1):
            record = self._review_model.get(self._review_model.index(row, 0))
            if record is not None:
                self._record_updated(record.asset.asset_id)

    @Slot(str)
    def _record_updated(self, asset_id):
        pos = self._positions.get(asset_id)
        if self._close_pending or not self.isVisible():
            return
        if pos is not None:
            self.records[pos] = self._review_model.find(asset_id)
        if pos == self.index or (self._peer_record and asset_id == self._peer_record.asset.asset_id):
            self.refresh_current()

    @Slot()
    def _model_reset(self):
        if self._close_pending or not self.isVisible():
            return
        anchor = self.active_asset_id
        if self._review_model.find(anchor) is None:
            self.dismiss_background()
            return
        if self._related_order:
            ordered = [self._review_model.analyses[i] for i in self._review_model.visible]
            if all(r.asset.asset_id != anchor for r in ordered):
                ordered.append(self._review_model.find(anchor))
        else:
            ordered = [current for item in self.records
                       if (current := self._review_model.find(item.asset.asset_id)) is not None]
        self._order_navigation(ordered)
        self.refresh_current()

    @staticmethod
    def _source_identity(record):
        asset = record.asset
        return (asset.asset_id, asset.path, asset.media_type, tuple(asset.companions),
                record.source_fingerprints)

    def refresh_current(self):
        if self._close_pending:
            return
        record = self.records[self.index]
        identity = self._source_identity(record)
        worker = self._verified_worker
        verifying_main = self._pending_verified is not None or (
            worker is not None and not worker.peer and worker.generation == self._frame_generation
        )
        needs_thumbnail = (record.asset.media_type == "RAW"
                           or (self._raw_frame.isNull() and not verifying_main))
        if (identity != self._source_key or
                (needs_thumbnail and record.thumbnail_png != self._source_thumbnail)):
            self._render()
            return
        self._update_labels(record)
        if not self._raw_frame.isNull():
            self._show_decoded_frame(record, self._raw_frame, reuse_pixels=True)

    def _load_upright(self, rec: PhotoAnalysis) -> QImage:
        # V11.4: RAW and JPG share the 1600px service path; the analysis
        # thumbnail is only a fallback when service decoding fails.
        result = self.thumbnails.get(rec.asset, 1600)
        if result.png:
            return read_bounded_preview(result.png)
        return read_bounded_preview(rec.thumbnail_png)

    def _lookup(self, asset_id):
        if self._review_model is not None:
            return self._review_model.find(asset_id)
        pos = self._positions.get(asset_id)
        return self.records[pos] if pos is not None else None

    def _update_peer(self, peer):
        self._peer_record = peer
        self.compare_button.setVisible(peer is not None)
        show = peer is not None and self.compare_button.isChecked()
        self.peer_pane.setVisible(show)
        current = self.records[self.index]
        self.keep_pair_button.setVisible(bool(
            show and self.on_keep_pair is not None and current.status == peer.status == "OK"
            and not current.quality_evidence.get("merge_protected")
            and not peer.quality_evidence.get("merge_protected")
        ))
        self.keep_pair_button.setEnabled(not self._source_stale)
        self.compare_button.setToolTip("Đặt ảnh đang xem cạnh ảnh liên quan để kiểm tra nét, mắt hoặc dáng. Hai nút Giữ/Bỏ áp dụng cho ảnh đang xem.")
        key = None
        if show:
            self.peer_caption.setText(f"Ảnh đối chiếu · {display_name(peer)} · {comparison_status_text(peer)}")
            self.peer_image.setAccessibleName(self.peer_caption.text())
            stale = ("METRICS_CACHE_STALE_REANALYZE" in peer.diagnostics
                     or bool(peer.quality_evidence.get("source_requires_reanalysis")))
            key = (self._source_identity(peer), peer.thumbnail_png, stale)
        if key == self._peer_key:
            return
        self._peer_key = deepcopy(key)
        self._peer_generation += 1
        self._pending_peer = None
        self._peer_pixmap = QPixmap()
        self.peer_image.clear()
        if self._verified_worker is not None and self._verified_worker.peer:
            self._verified_worker.requestInterruption()
        if show:
            self.peer_image.setText("Phân tích lại nguồn để so ảnh." if stale else "Đang mở ảnh đối chiếu…")
            self.peer_image.adjustSize()
            if not stale:
                self._pending_peer = (self._peer_generation, peer)
                if self.isVisible():
                    self._peer_timer.start(0)

    def _update_labels(self, rec):
        self.subject_button.setVisible(bool(rec.quality_evidence.get("burst_v3")))
        self.subject_button.setEnabled(rec.quality_evidence.get("burst_v3", {}).get("state") != "PROVISIONAL")
        from ..culling.scenes import relation_label
        relation = relation_label(rec)
        records = self.records if self._review_model is None else self._review_model.analyses
        if rec.quality_evidence.get("merge_protected"):
            self.compare_button.setChecked(True)
        peer = comparison_record(rec, self._lookup, records, self.focus_issue)
        if peer is not None and self._review_model is not None:
            peer = self._lookup(peer.asset.asset_id)
        self._update_peer(peer)
        self.summary.setText(detail_summary(rec, peer))
        self.evidence_button.setText("Ẩn chi tiết" if self.evidence_button.isChecked() else "Xem chi tiết")
        name = display_name(rec)
        self.main_caption.setText("Ảnh đang xem · " + name)
        self.decision_target.setText(name)
        if rec.quality_evidence.get("burst_v3", {}).get("set_id"):
            self.main_caption.setText(self.main_caption.text() + "   ·   " + relation)
        from .photo_actions import label_choices
        label_choices(self.keep_button, self.reject_button, name, comparing=not self.peer_pane.isHidden(),
                      pair=bool(rec.quality_evidence.get("merge_protected")), shortcuts=self._keep_only_keyboard)
        self.image_label.setAccessibleName(self.main_caption.text())
        scene_action = "So cảnh · " + display_name(peer) if peer else "So ảnh cùng cảnh"
        if rec.quality_evidence.get("burst_v3", {}).get("set_id"):
            scene_action = "Xem nhóm trùng"
        self.relation_button.setAccessibleName(scene_action)
        self.relation_button.setText(self.relation_button.fontMetrics().elidedText(
            scene_action, Qt.TextElideMode.ElideMiddle, 200))
        self.relation_button.setVisible(bool(rec.decision.group_id) and (bool(rec.quality_evidence.get("burst_v3", {}).get("set_id")) or self.evidence_button.isChecked()))
        self.setWindowTitle(f"Chi tiết ảnh — {rec.asset.path.name}")
        self.previous_button.setEnabled(self.index > 0)
        self.next_button.setEnabled(self.index < len(self.records) - 1)
        enabled = rec.status in ("OK", "PENDING")
        self.keep_button.setEnabled(enabled)
        self.reject_button.setEnabled(enabled)
        from .review_filters import tags
        issues = issue_badges(tags(rec))
        self.issues_label.setText(
            "Lý do: " + (", ".join(
                ("▶ " if badge.code == self.focus_issue else "") + badge.label
                for badge in issues
            ) or "Không có lỗi được xác nhận")
        )
        from .issue_presentation import record_explanation_parts
        plain, technical = record_explanation_parts(rec, self._lookup)
        self.issues_label.setText(plain)
        self.technical_label.setText(technical)
        self.technical_toggle.setVisible(bool(technical))

        if self._source_stale:
            self.summary.setText("Phân tích lại nguồn để xem bằng chứng đã cập nhật.")
            self.issues_label.setText(self.summary.text())
        size_label = "Kích thước ảnh" if rec.asset.source_dimensions_known else "Khung phân tích"
        self.metadata_label.setText(
            f"Tệp: {rec.asset.path.name} | "
            f"{size_label}: {rec.asset.width or '?'} × {rec.asset.height or '?'} | "
            f"Loại: {rec.asset.media_type} | "
            f"{decision_label(rec)}"
        )

    def _render(self):
        if self._close_pending:
            return
        self._cancel_prefetch()
        self._cancel_full_frame()
        self._frame_generation += 1
        self._pending_verified = None
        if self._verified_worker is not None and not self._verified_worker.peer:
            self._verified_worker.requestInterruption()
        rec = self.records[self.index]
        self._source_key = deepcopy(self._source_identity(rec))
        self._source_thumbnail = rec.thumbnail_png
        self._source_stale = False
        self._full_asset_id = None
        self._set_full_status("")
        self._update_labels(rec)
        if rec.source_fingerprints or self._require_source_verification:
            self._clear_frame("Đang xác minh tệp nguồn…")
            self._pending_verified = (self._frame_generation, rec)
            self._start_verified_frame()
            return
        self._show_decoded_frame(rec, self._load_upright(rec))
        self._schedule_prefetch()

    def _clear_frame(self, message: str):
        self._full_asset_id = None
        self._raw_frame = QImage()
        self._drawn_evidence = None
        self._preview_pixmap = QPixmap()
        self.rendered_face_rectangles = ()
        self._set_evidence_regions(QImage(), [], expected=False, is_eye=False)
        self.preview_size_button.setEnabled(False)
        self.image_label.clear()
        self.image_label.setText(message)
        self.image_label.adjustSize()

    def _start_verified_frame(self):
        if self._verified_worker is not None or self._close_pending:
            return
        if self._prefetch_worker is not None:
            if self._pending_verified is not None or self._pending_peer is not None:
                self._cancel_prefetch()
            return
        peer = self._pending_verified is None
        if peer:
            if self._pending_peer is None or not self.isVisible():
                self._schedule_prefetch()
                return
            generation, record = self._pending_peer
            self._pending_peer = None
        else:
            generation, record = self._pending_verified
            self._pending_verified = None
        self._verified_worker = _VerifiedDetailWorker(
            record, generation, self, peer=peer,
            verify=bool(record.source_fingerprints) or self._require_source_verification,
        )
        self._verified_worker.finished.connect(self._verified_frame_ready, Qt.ConnectionType.QueuedConnection)
        self._verified_worker.start()

    @Slot()
    def _verified_frame_ready(self):
        worker = self._verified_worker
        if worker is None or self.sender() is not worker:
            return
        self._verified_worker = None
        if self._close_pending:
            worker.deleteLater()
            self._maybe_finish_close()
            return
        if worker.peer:
            if worker.generation == self._peer_generation and not worker.isInterruptionRequested():
                frame = read_bounded_preview(worker.png) if worker.fresh else QImage()
                self._peer_pixmap = QPixmap.fromImage(frame)
                if frame.isNull():
                    self.peer_image.setText("Tệp đối chiếu đã thay đổi hoặc chưa được xác minh."
                                            if worker.fresh is False else "Không thể xem trước ảnh đối chiếu.")
                    self.peer_image.adjustSize()
                else:
                    self._render_preview()
        elif worker.generation == self._frame_generation and not worker.isInterruptionRequested():
            record = self.records[self.index]
            if worker.fresh is False:
                self._source_stale = True
                self._clear_frame("Tệp nguồn đã thay đổi hoặc chưa có dấu vân tay xác minh.")
                self.summary.setText("Phân tích lại nguồn để xem bằng chứng đã cập nhật.")
                self.issues_label.setText(self.summary.text())
            elif worker.used_thumbnail_fallback and record.thumbnail_png != worker.record.thumbnail_png:
                # A gallery thumbnail may have arrived while full preview verification ran.
                # If full decoding failed, verify again with the newest fallback.
                self._render()
            else:
                frame = read_bounded_preview(worker.png)
                self._show_decoded_frame(record, frame)
        worker.deleteLater()
        self._start_verified_frame()

    def _prefetch_records(self):
        upcoming = self.records[self.index + 1:self.index + 1 + PREFETCH_COUNT]
        candidates = list(upcoming)
        all_records = self.records if self._review_model is None else self._review_model.analyses
        for row in upcoming:
            peer = comparison_record(row, self._lookup, all_records, self.focus_issue)
            if peer is not None:
                candidates.append(peer)
        seen = {self.active_asset_id}
        if self._peer_record is not None and not self.peer_pane.isHidden():
            seen.add(self._peer_record.asset.asset_id)
        result = []
        for row in candidates:
            key = row.asset.asset_id
            if key in seen:
                continue
            seen.add(key)
            if (not row.source_fingerprints or row.asset.media_type == "RAW"
                    or row.quality_evidence.get("source_requires_reanalysis")
                    or "METRICS_CACHE_STALE_REANALYZE" in row.diagnostics):
                continue
            result.append(row)
        return result[:2 * PREFETCH_COUNT]

    def _schedule_prefetch(self):
        if (not self._enable_prefetch or self._close_pending or not self.isVisible()
                or self._verified_worker is not None or self._prefetch_worker is not None
                or self._pending_verified is not None or self._pending_peer is not None
                or self._prefetch_attempted_generation == self._frame_generation):
            return
        self._prefetch_attempted_generation = self._frame_generation
        rows = self._prefetch_records()
        if rows:
            worker = _PrefetchWorker(rows, self._frame_generation, self)
            self._prefetch_worker = worker
            worker.finished.connect(self._prefetch_finished, Qt.ConnectionType.QueuedConnection)
            worker.start(QThread.Priority.LowPriority)

    def _cancel_prefetch(self):
        if self._prefetch_worker is not None:
            self._prefetch_worker.requestInterruption()
            self._prefetch_attempted_generation = None

    @Slot()
    def _prefetch_finished(self):
        worker = self._prefetch_worker
        if worker is None or self.sender() is not worker:
            return
        self._prefetch_worker = None
        worker.deleteLater()
        if self._close_pending:
            self._maybe_finish_close()
        else:
            self._start_verified_frame()

    def has_pending_workers(self):
        # Also covers finished-but-not-yet-delivered queued signals.
        return (self._verified_worker is not None or self._prefetch_worker is not None
                or self._full_worker is not None)

    def set_show_results(self, shown):
        self._show_results = bool(shown)
        self.evidence_button.setVisible(self._show_results)
        self._evidence_area.setVisible(self._show_results and self.evidence_button.isChecked())
        if not self._raw_frame.isNull():
            self._show_decoded_frame(self.records[self.index], self._raw_frame)

    def _show_decoded_frame(self, rec: PhotoAnalysis, frame: QImage, *, reuse_pixels=False):
        self._raw_frame = frame
        if frame.isNull():
            self._clear_frame("Không thể xem trước ảnh này")
            return
        relevant = set(rec.decision.issues) & {"BLUR", "EYES_CLOSED", "HEAD_DOWN_EYE", "EYE_UNCERTAIN"}
        if self.focus_issue is not None:
            relevant.intersection_update({self.focus_issue})
        result = rec.quality_evidence.get("policy_result") or {}
        evidence_code = self.focus_issue or result.get("final_reason") or result.get("winning")
        subjects = measured_subjects(rec, evidence_code)
        size = (frame.width(), frame.height())
        subject_ids = None
        if subjects is None:
            self.rendered_face_rectangles = measured_face_rectangles(
                issues=relevant, face_regions=rec.face_regions, bounds=(0, 0, *size))
            regions = [(f"Khuôn mặt {i}", rect) for i, rect in enumerate(self.rendered_face_rectangles, 1)]
        else:
            subject_ids = {box.face_id for _, box in subjects}
            regions = [("Người " + n if n else "Chủ thể", project_roi(box, display_size=size))
                       for n, box in subjects]
            self.rendered_face_rectangles = tuple(rect for _, rect in regions)
        eyes = []
        if evidence_code == "EYES_CLOSED" and relevant:
            eyes = self._eye_regions(rec, frame, subject_ids)
            regions = eyes or regions
        from .subject_controls import measured_review_regions, SCENE_CODES
        if subjects is None and rec.decision.issues.intersection(SCENE_CODES):
            specific = measured_review_regions(rec, self.focus_issue, (frame.width(), frame.height()))
            if specific:
                regions = specific + regions if self.focus_issue is None else specific
                relevant.update(rec.decision.issues.intersection(SCENE_CODES))
        expanded = self._show_results and self.evidence_button.isChecked()
        evidence = (frozenset(relevant), tuple(regions), bool(eyes), expanded)
        if reuse_pixels and evidence == self._drawn_evidence:
            return
        self._drawn_evidence = evidence
        self._set_evidence_regions(frame, regions, expected=bool(relevant), is_eye=bool(eyes))
        frame = frame.convertToFormat(QImage.Format.Format_ARGB32)
        if expanded and regions:
            annotated = frame.copy()
            painter = QPainter(annotated)
            try:
                color = next(
                    (badge.color for badge in issue_badges(relevant)),
                    "#EF5350"
                )
                painter.setPen(QPen(QColor(color), 3))
                for _, (x, y, width, height) in regions:
                    painter.drawRect(int(x), int(y), max(1, int(width)), max(1, int(height)))
            finally:
                painter.end()
            frame = annotated
        self._preview_pixmap = QPixmap.fromImage(frame)
        self.preview_size_button.setEnabled(True)
        self._render_preview()
        self._schedule_full_frame()

    def _render_preview(self):
        self._scale_pane(self._preview_pixmap, self.scroll, self.image_label)
        self._scale_pane(self._peer_pixmap, self.peer_scroll, self.peer_image)
        self._schedule_full_frame()

    # ---- V11.4 tier T2: full-res frame on real zoom ----

    def _set_full_status(self, text):
        if hasattr(self, "full_status_label"):
            self.full_status_label.setText(text)

    def _cancel_full_frame(self):
        if hasattr(self, "_zoom_settle"):
            self._zoom_settle.stop()
        if getattr(self, "_full_worker", None) is not None:
            self._full_worker.requestInterruption()

    def _schedule_full_frame(self):
        if self._close_pending or not hasattr(self, "_zoom_settle"):
            return
        if self._raw_frame.isNull() or self._full_worker is not None:
            return
        rec = self.records[self.index]
        if self._full_asset_id == rec.asset.asset_id:
            return
        original = (rec.asset.width or 0, rec.asset.height or 0)
        frame_long = max(self._raw_frame.width(), self._raw_frame.height())
        if needs_full_frame(frame_long, original, self._rendered_main_w):
            self._zoom_settle.start(250)

    def _start_full_frame(self):
        if (self._close_pending or self._full_worker is not None
                or self._verified_worker is not None or self._raw_frame.isNull()):
            return
        rec = self.records[self.index]
        if self._full_asset_id == rec.asset.asset_id:
            return
        original = (rec.asset.width or 0, rec.asset.height or 0)
        frame_long = max(self._raw_frame.width(), self._raw_frame.height())
        if not needs_full_frame(frame_long, original, self._rendered_main_w):
            return
        self._set_full_status("Đang tải ảnh gốc…")
        worker = FullPreviewWorker(rec, self._frame_generation, self)
        self._full_worker = worker
        worker.finished.connect(self._full_frame_ready, Qt.ConnectionType.QueuedConnection)
        worker.start()

    @Slot()
    def _full_frame_ready(self):
        worker = self._full_worker
        if worker is None or self.sender() is not worker:
            return
        self._full_worker = None
        worker.deleteLater()
        if self._close_pending:
            self._maybe_finish_close()
            return
        rec = self.records[self.index]
        if (worker.generation != self._frame_generation or worker.isInterruptionRequested()
                or worker.record.asset.asset_id != rec.asset.asset_id):
            return
        if worker.frame.isNull():
            if worker.diagnostic not in (None, "CANCELLED"):
                self._set_full_status("Không tải được ảnh gốc — đang hiện bản xem trước")
            return
        self._full_asset_id = rec.asset.asset_id
        self._set_full_status(f"Ảnh gốc {worker.frame.width()} × {worker.frame.height()}")
        hbar, vbar = self.scroll.horizontalScrollBar(), self.scroll.verticalScrollBar()
        old_w, old_h = self._preview_pixmap.width(), self._preview_pixmap.height()
        old_x, old_y = hbar.value(), vbar.value()
        self._show_decoded_frame(rec, worker.frame)
        if old_w and old_h and not self._preview_pixmap.isNull():
            hbar.setValue(round(old_x * self._preview_pixmap.width() / old_w))
            vbar.setValue(round(old_y * self._preview_pixmap.height() / old_h))

    def _scale_pane(self, preview, scroll, image):
        if preview.isNull():
            return
        base = QSize(preview.size())
        if self._fit_scale:
            viewport_size = scroll.maximumViewportSize()
            if viewport_size.isEmpty():
                return
            base.scale(viewport_size, Qt.AspectRatioMode.KeepAspectRatio)
        size = QSize(
            max(1, round(base.width() * self.current_zoom)),
            max(1, round(base.height() * self.current_zoom)),
        )
        rendered = preview.scaled(
            size, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        image.setPixmap(rendered)
        image.resize(rendered.size())
        if image is self.image_label:
            self._rendered_main_w = rendered.width()
            rec = self.records[self.index]
            percent = (true_zoom_percent(rendered.width(), rec.asset.width)
                       if rec.asset.source_dimensions_known else None)
            if percent is None:
                percent = round(100 * rendered.width() / preview.width())
            self.zoom_label.setText(f"{percent}%")

    def eventFilter(self, watched, event):
        if getattr(self, "_close_pending", False):
            return False
        if (any(watched is viewport for viewport in getattr(self, "_preview_viewports", ()))
                and event.type() == QEvent.Type.Resize and self._fit_scale):
            self._fit_resize.start(0)
        if watched is getattr(self, "image_label", None) or watched is getattr(self, "peer_image", None):
            scroll = self.scroll if watched is self.image_label else self.peer_scroll
            kind = event.type()
            if kind == QEvent.Type.Wheel and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y()
                if delta:
                    (self.zoom_in if delta > 0 else self.zoom_out)()
                return True
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                horizontal, vertical = scroll.horizontalScrollBar(), scroll.verticalScrollBar()
                self._pan_origin = (event.globalPosition(), horizontal.value(), vertical.value())
                return True
            if kind == QEvent.Type.MouseMove and self._pan_origin is not None:
                if not event.buttons() & Qt.MouseButton.LeftButton:
                    self._pan_origin = None
                    return False
                point, x, y = self._pan_origin
                delta = (event.globalPosition() - point).toPoint()
                scroll.horizontalScrollBar().setValue(x - delta.x())
                scroll.verticalScrollBar().setValue(y - delta.y())
                return True
            if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self._pan_origin = None
                return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _eye_regions(record: PhotoAnalysis, frame: QImage, subject_ids=None):
        observations = record.face_evidence.get("face_observations")
        if not isinstance(observations, list):
            return []
        regions = []
        for face, observation in enumerate(observations, 1):
            if not isinstance(observation, dict) or observation.get("validity") != "VALID":
                continue
            if subject_ids is not None and observation.get("face_id", f"face-{face - 1}") not in subject_ids:
                continue
            measured = observation.get("eye_regions")
            if not isinstance(measured, dict):
                continue
            for side, label in (("left", "Mắt trái"), ("right", "Mắt phải")):
                box = measured.get(side)
                if box is None:
                    continue
                region = FaceRegion(record.asset.asset_id, str(face), box)
                projected = project_roi(region, display_size=(frame.width(), frame.height()))
                if projected is not None:
                    regions.append((f"{label} · Khuôn mặt {face}", projected))
        return regions

    def _set_evidence_regions(self, frame: QImage, regions: list, *, expected: bool, is_eye: bool):
        self._evidence_regions = regions
        count = len(regions)
        self.evidence_title.setText("Vùng mắt đã đo" if is_eye else "Vùng mặt đã đo")
        self.evidence_selector.setAccessibleName("Chọn vùng mắt" if is_eye else "Chọn khuôn mặt")
        self.evidence_notice.setVisible(expected and count == 0)
        self.evidence_panel.setVisible(count > 0)
        self.evidence_selector.setVisible(count > 1)
        self.evidence_image.clear()
        self._evidence_frame = frame if count else QImage()
        asset_id = self.active_asset_id
        selected = self.evidence_selector.currentIndex() if asset_id == self._evidence_asset_id else 0
        self._evidence_asset_id = asset_id
        with QSignalBlocker(self.evidence_selector):
            self.evidence_selector.clear()
            self.evidence_selector.addItems([label for label, _ in regions])
            if count:
                self.evidence_selector.setCurrentIndex(max(0, min(selected, count - 1)))
        self._show_evidence_region(self.evidence_selector.currentIndex())

    def _show_evidence_region(self, index: int):
        if not 0 <= index < len(self._evidence_regions):
            return
        label, bounds = self._evidence_regions[index]
        frame = self._evidence_frame
        region = QRectF(*bounds).toAlignedRect().intersected(frame.rect())
        crop = frame.copy(region)
        self.evidence_image.setAccessibleName(f"Ảnh phóng to {self.evidence_title.text().lower()} · {label}")
        self.evidence_image.setPixmap(QPixmap.fromImage(crop).scaled(
            self.evidence_image.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def previous_photo(self):
        if self.index > 0:
            self.index -= 1
            self.current_zoom = 1.0
            self._render()

    def next_photo(self):
        if self.index + 1 < len(self.records):
            self.index += 1
            self.current_zoom = 1.0
            self._render()

    def zoom_in(self):
        self.current_zoom = min(4.0, round(self.current_zoom * 1.25, 3))
        self._render_preview()

    def zoom_out(self):
        self.current_zoom = max(0.25, round(self.current_zoom / 1.25, 3))
        self._render_preview()

    def fit_to_window(self):
        self._fit_scale = True
        self.current_zoom = 1.0
        self._render_preview()

    def show_preview_at_100_percent(self):
        self._fit_scale = False
        self.current_zoom = 1.0
        self._render_preview()

    def keyPressEvent(self, event):
        """Support arrow navigation when the dialog itself owns keyboard focus."""
        if event.key() == Qt.Key.Key_Left:
            self.previous_photo()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Right:
            self.next_photo()
            event.accept()
            return
        super().keyPressEvent(event)

    def _begin_close(self):
        if self._close_pending:
            return
        self._close_pending = True
        self._pending_verified = self._pending_peer = None
        self._peer_timer.stop()
        self._fit_resize.stop()
        self._workspace_timer.stop()
        self.panel.setEnabled(False)
        if self._verified_worker is not None:
            self._verified_worker.requestInterruption()
        self._cancel_prefetch()
        self._cancel_full_frame()
        # Remove the local filters while the native widgets are alive.
        from shiboken6 import isValid
        watched = [*self._blank, *self._preview_viewports, self.image_label, self.peer_image]
        for widget in watched:
            if widget is not None and isValid(widget):
                widget.removeEventFilter(self)

    def _maybe_finish_close(self):
        if self._close_pending and not self.has_pending_workers() and not self._workers_drained:
            self._workers_drained = True
            if self.isVisible():
                super().reject()
            self.workersDrained.emit()

    def reject(self):
        self._begin_close()
        self._maybe_finish_close()

    def dismiss_background(self):
        # Modal loop may end before cancellation; app retains us until drained.
        self._begin_close()
        super().reject()
        self._maybe_finish_close()

    def closeEvent(self, event):
        if self.has_pending_workers():
            self.reject()
            event.ignore()
            return
        self._begin_close()
        self._maybe_finish_close()
        super().closeEvent(event)

    def _remember_pair(self):
        peer = self._peer_record
        self._pressed_pair = (self.active_asset_id, peer.asset.asset_id) if peer else None

    def _choose_pair(self):
        pair, self._pressed_pair = self._pressed_pair, None
        peer = self._peer_record
        if (self._choice_busy or self._close_pending or self._source_stale or self.on_keep_pair is None
                or self.keep_pair_button.isHidden() or peer is None
                or pair != (self.active_asset_id, peer.asset.asset_id)):
            return
        self._choice_busy = True
        try:
            changed = self.on_keep_pair(*pair)
        finally:
            self._choice_busy = False
        self._after_saved_choice(pair[0], changed)

    def _remember_choice(self, keep):
        self._pressed_choice = self.active_asset_id, keep

    def _toggle_technical(self, checked):
        self.technical_label.setVisible(checked)
        self.technical_toggle.setText("Chi tiết kỹ thuật ▾" if checked else "Chi tiết kỹ thuật ▸")

    def _lookup_choice_record(self, asset_id):
        if self._review_model is not None:
            return self._review_model.find(asset_id)
        return next((r for r in self.records if r.asset.asset_id == asset_id), None)

    def _decide_from_keyboard(self, keep):
        self._pressed_choice = None
        self._choose_v5(self.active_asset_id, keep, self.on_keyboard_decision)

    def _choose_v5(self, asset_id, keep, save):
        if self._choice_busy or self._close_pending or self._source_stale or asset_id != self.active_asset_id:
            return
        row = self._lookup_choice_record(asset_id)
        if row is None or row.status not in ("OK", "PENDING") or save is None:
            return
        if row.decision.override is keep and displayed_outcome(row) is keep:
            return
        self._choice_busy = True
        try:
            changed = save(asset_id, keep)
        finally:
            self._choice_busy = False
        self._after_saved_choice(asset_id, changed)

    def _after_saved_choice(self, asset_id, changed):
        if not isinstance(changed, int) or changed <= 0 or self._close_pending or self.active_asset_id != asset_id:
            return
        if self._review_model is None:
            self.refresh_current()
        if self._review_queue is None or asset_id not in self._review_queue:
            return
        from .review_order import next_unresolved_id
        next_id = next_unresolved_id(self._review_queue, asset_id, self._lookup_choice_record)
        if next_id is None:
            self.reject()
            return
        if next_id not in self._positions:
            following = self._lookup_choice_record(next_id)
            if following is None:
                return
            self.append_scene_records([following])
        self.index = self._positions[next_id]
        self.current_zoom = 1.0
        self._render()

    def _choose(self, keep):
        asset_id, keep = self._pressed_choice or (self.active_asset_id, keep)
        self._pressed_choice = None
        if self._keep_only_keyboard:
            self._choose_v5(asset_id, keep, self.on_set_decision)
            return
        if self.on_set_decision is not None:
            self.on_set_decision(asset_id, keep)
        elif self.on_toggle is not None:
            record = next((r for r in self.records if r.asset.asset_id == asset_id), None)
            if record is not None and displayed_outcome(record) is not keep:
                self.on_toggle(asset_id)
        if self._review_model is None:
            self.refresh_current()
        if self.index + 1 < len(self.records):
            self.next_photo()
