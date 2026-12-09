"""Inline, single-photo review over the current results filter."""
from html import escape

from PySide6.QtCore import QItemSelectionModel, QRect, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QImage, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from ..core import needs_review
from ..ui import original_removed_image, read_bounded_preview
from .detail_decision import bind_review_shortcuts
from .live_photo_preview import LivePhotoPreviewWorker
from .issue_presentation import decision_label, displayed_outcome, issue_badges
from .photo_actions import close_photo, style_decision
from .otis_shell import action


class PreviewLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.image = QImage()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setAccessibleName("Ảnh xem trước")
        self._payload = None
        self._dim = False

    def set_preview(self, png, dim, description, placeholder):
        if png is not self._payload or dim != self._dim:
            self._payload, self._dim = png, dim
            self.image = read_bounded_preview(png)
            if dim and not self.image.isNull():
                self.image = original_removed_image(self.image, QColor("#171a20"))
        self.setAccessibleDescription(description)
        self.setText(placeholder if self.image.isNull() else "")
        self.update()

    def paintEvent(self, event):
        if self.image.isNull():
            super().paintEvent(event)
            return
        area = self.contentsRect().adjusted(8, 8, -8, -8)
        if area.isEmpty():
            return
        size = self.image.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(area.topLeft(), size)
        target.moveCenter(area.center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(target, self.image)
        painter.end()


def _label(text="", *, style=None):
    control = QLabel(text)
    control.setTextFormat(Qt.TextFormat.PlainText)
    control.setWordWrap(True)
    control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    if style:
        control.setStyleSheet(style)
    return control


def _info_section(layout, text):
    control = _label(text, style="color:#a9b2bf; font:600 11px 'Segoe UI';")
    layout.addSpacing(9)
    layout.addWidget(control)


def _info_value(layout, title):
    row = QHBoxLayout()
    name = title if isinstance(title, QLabel) else QLabel(title)
    name.setObjectName("otisMuted")
    value = _label()
    value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    row.addWidget(name)
    row.addWidget(value, 1)
    layout.addLayout(row)
    return value


class LargeReview(QWidget):
    def __init__(self, window):
        super().__init__()
        self.review = window
        self.active_asset_id = None
        self._previous_mode = "GRID"
        self._active = False
        self._choice_busy = False
        self._large_worker = None
        self._retiring_workers = set()
        self._large_asset_id = None
        self._large_png = None
        self._large_dim = False
        self.setObjectName("otisLargeReview")
        self.setAccessibleName("Xem lớn")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(14)

        canvas = QFrame()
        canvas.setObjectName("otisLargeCanvas")
        canvas.setStyleSheet("QFrame#otisLargeCanvas {background:#171a20; border-radius:5px;}")
        left = QVBoxLayout(canvas)
        left.setSpacing(0)
        left.setContentsMargins(0, 0, 0, 0)
        self.exit_button = close_photo(self.exit_large)
        left.addWidget(self.exit_button, 0, Qt.AlignmentFlag.AlignRight)
        escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape_shortcut.activated.connect(self.exit_large)
        self.surface = QWidget()
        surface_layout = QVBoxLayout(self.surface)
        surface_layout.setContentsMargins(0, 0, 0, 0)
        self.preview = PreviewLabel()
        surface_layout.addWidget(self.preview)
        left.addWidget(self.surface, 1)
        nav = QFrame()
        nav.setObjectName("otisLargeNav")
        nav.setStyleSheet("QFrame#otisLargeNav {border-top:1px solid #303641;}")
        controls = QHBoxLayout(nav)
        controls.setContentsMargins(8, 6, 8, 6)
        self.position = QLabel()
        self.position.setObjectName("otisStats")
        self.previous_button = action("Ảnh trước", lambda: self.navigate(-1), glyph="back", role="ghost", icon_only=True)
        self.next_button = action("Ảnh tiếp theo", lambda: self.navigate(1), glyph="forward", role="ghost", icon_only=True)
        self.keep_button = action("Giữ ảnh", lambda: self._decide(True), glyph="check")
        self.reject_button = action("Bỏ ảnh", lambda: self._decide(False), glyph="close")
        style_decision(self.keep_button, True)
        style_decision(self.reject_button, False)
        controls.addWidget(self.position)
        controls.addStretch()
        for control in (self.previous_button, self.keep_button, self.reject_button, self.next_button):
            controls.addWidget(control)
        controls.addStretch()
        left.addWidget(nav)
        layout.addWidget(canvas, 1)

        details = QScrollArea()
        details.setFixedWidth(226)
        details.setWidgetResizable(True)
        details.setFrameShape(QFrame.Shape.NoFrame)
        details.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        details.setStyleSheet("QScrollArea, QWidget#otisLargeDetails {background:transparent; border:0;}")
        body = QWidget()
        body.setObjectName("otisLargeDetails")
        info = QVBoxLayout(body)
        info.setContentsMargins(1, 5, 5, 5)
        info.setSpacing(6)
        self.filename = _label(style="font:600 15px 'Segoe UI';")
        info.addWidget(self.filename)
        self.badges = _label()
        self.badges.setTextFormat(Qt.TextFormat.RichText)
        info.addWidget(self.badges)
        _info_section(info, "TRẠNG THÁI DUYỆT")
        self.decision = _info_value(info, "Quyết định")
        self.group = _info_value(info, "Nhóm ảnh")
        self.group.linkActivated.connect(lambda _link: self.review.open_group_review(self.active_asset_id))
        self.rank = _info_value(info, "Xếp hạng")
        _info_section(info, "THÔNG TIN ẢNH")
        self.file_format = _info_value(info, "Định dạng")
        self.dimensions_heading = QLabel("Kích thước ảnh")
        self.dimensions = _info_value(info, self.dimensions_heading)
        self.orientation = _info_value(info, "Chiều ảnh")
        _info_section(info, "ĐƯỜNG DẪN")
        self.path = _label(style="color:#b6bfcc; background:#191e25; border:1px solid #2d343e; border-radius:5px; padding:7px;")
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(self.path)
        self.select_button = action("Chọn ảnh này", self._select, glyph="check", role="ghost")
        self.select_button.setCheckable(True)
        self.folder_button = action("Mở thư mục chứa ảnh", self._open_folder, glyph="folder", role="ghost")
        self.detail_button = action("Xem chi tiết", self._open_detail, glyph="image", role="ghost")
        for control in (self.select_button, self.detail_button, self.folder_button):
            info.addWidget(control)
        info.addStretch()
        details.setWidget(body)
        layout.addWidget(details)

        for key, delta in ((Qt.Key.Key_Left, -1), (Qt.Key.Key_Right, 1)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda step=delta: self.navigate(step))

        if window.launch_workflow_version >= 3:
            bind_review_shortcuts(self, lambda keep: self._decide_v5(keep, keyboard=True))

        model = window.model
        model.modelReset.connect(self.refresh)
        model.rowsInserted.connect(self._membership_changed)
        model.rowsRemoved.connect(self._membership_changed)
        model.dataChanged.connect(self._data_changed)
        window.grid.selectionModel().selectionChanged.connect(self._update_selection)
        window.grid.displayModeChanged.connect(self.set_mode)

    def set_preview_background(self, value):
        from .general_settings import apply_preview_surface
        apply_preview_surface(self.surface, self.preview, value)

    def exit_large(self):
        self.review.grid.set_display_mode(self._previous_mode)
        self.review.grid.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_mode(self, mode):
        if mode in ("GRID", "LIST"):
            self._previous_mode = mode
        active = mode == "LARGE"
        grid = self.review.grid
        if active and not self._active:
            index = grid.currentIndex()
            if not index.isValid():
                selected = grid.selectedIndexes()
                if selected:
                    index = selected[0]
            record = self.review.model.get(index)
            if record is not None:
                self.active_asset_id = record.asset.asset_id
        self._active = active
        grid.setVisible(not active)
        if active:
            self.refresh()
            if self.isVisible():
                self.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.hide()
            self._cancel_large_worker()
            self.preview.set_preview(None, False, "", "")
            if grid.currentIndex().isValid():
                grid.scrollTo(grid.currentIndex())

    def _data_changed(self, first, last, *_):
        if self._active and first.row() <= self.review.grid.currentIndex().row() <= last.row():
            self.refresh()

    def _membership_changed(self, *_):
        if self._active:
            index = self.review.model.visible_index(self.active_asset_id)
            if index.isValid() and not self.isHidden():
                # Live batches append rows individually; the same photo and
                # metadata can stay on screen while the counter advances.
                self._set_position(index)
            else:
                self.refresh()

    def _set_position(self, index):
        count = self.review.model.rowCount()
        self.review.grid.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.position.setText(f"{index.row() + 1} / {count}")
        self.previous_button.setEnabled(count > 1)
        self.next_button.setEnabled(count > 1)

    def refresh(self, *_):
        if not self._active:
            return
        model = self.review.model
        index = model.visible_index(self.active_asset_id)
        if not index.isValid():
            index = model.index(0, 0)
        record = model.get(index)
        if record is None:
            # Preserve the anchor across an empty filter, but not a source reset.
            if model.find(self.active_asset_id) is None:
                self.active_asset_id = None
            self.preview.set_preview(None, False, "", "")
            self.hide()
            return
        self.show()
        self.active_asset_id = record.asset.asset_id
        self._set_position(index)
        self._show_record(record)
        self._update_selection()

    def _show_record(self, record):
        asset, decision = record.asset, record.decision
        outcome = displayed_outcome(record)
        color = {True: "#7bd2a8", False: "#ed9da1", None: "#b6bfcc"}[outcome]
        if needs_review(record):
            color = "#f4c27d"
        results = self.review.grid.show_results
        self.decision.setText(decision_label(record) if results else "")
        self.decision.setStyleSheet(f"color:{color};")
        self.filename.setText(asset.path.name)
        from .photo_actions import label_choices
        label_choices(self.keep_button, self.reject_button, asset.path.name,
                      pair=bool(record.quality_evidence.get("merge_protected")),
                      shortcuts=self.review.launch_workflow_version >= 3)
        from ..culling.scenes import relation_label
        relation = relation_label(record)
        if relation and decision.group_id:
            self.group.setTextFormat(Qt.TextFormat.RichText)
            self.group.setText('<a href="scene">' + escape(relation) + '</a>')
        else:
            self.group.setTextFormat(Qt.TextFormat.PlainText)
            self.group.setText(f"Nhóm {decision.group_id}" if decision.group_id is not None else "Ảnh đơn")
        self.rank.setText(f"#{decision.machine_rank}" if decision.machine_rank is not None else "—")
        from .review_filters import gallery_tags
        labels = [(badge.label, badge.color) for badge in issue_badges(gallery_tags(record))]
        if outcome is True and decision.machine_rank is not None and decision.override is None:
            labels.append((f"Máy chọn #{decision.machine_rank}", "#7bd2a8"))
        self.badges.setText("  ".join(
            f'<span style="color:{color}; background-color:#252b34;">&nbsp;{escape(label)}&nbsp;</span>'
            for label, color in labels
        ))
        self.badges.setVisible(results and bool(labels))
        self.file_format.setText(asset.path.suffix.lstrip(".").upper() or asset.media_type or "—")
        w, h = asset.width, asset.height
        self.dimensions_heading.setText("Kích thước ảnh" if asset.source_dimensions_known or not (w and h)
                                        else "Khung phân tích")
        self.dimensions.setText(f"{w} × {h}" if w and h else "—")
        orientation = "—"
        if w and h:
            orientation = "Vuông" if w == h else "Ngang" if w > h else "Dọc"
        self.orientation.setText(orientation)
        self.path.setText(str(asset.path))
        self.path.setToolTip(str(asset.path))
        self.keep_button.setEnabled(record.status in ("OK", "PENDING"))
        self.reject_button.setEnabled(self.keep_button.isEnabled())

        stale = "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics
        if stale:
            placeholder = "Cần phân tích lại để cập nhật ảnh xem trước."
        elif self.review._history_active and not record.thumbnail_png:
            placeholder = "Chưa có ảnh xem trước đã xác minh."
        else:
            placeholder = {"PENDING": "Chưa có ảnh xem trước", "UNREADABLE": "Không đọc được ảnh",
                           "UNSUPPORTED": "RAW không hỗ trợ"}.get(record.status, "Không có ảnh xem trước")
        dim = results and outcome is False
        png = record.thumbnail_png
        if self._large_asset_id == asset.asset_id and self._large_png:
            png = self._large_png
        self.preview.set_preview(None if stale else png, dim,
                                 asset.path.name, placeholder)
        if not stale:
            self._request_large_preview(record, dim)

    def _request_large_preview(self, record, dim):
        # V11.4: the large view upgrades its own preview to the 1600px
        # tier in the background; the grid thumbnail stays untouched.
        if self._large_asset_id == record.asset.asset_id and (
                self._large_png or self._large_worker is not None):
            return
        self._cancel_large_worker()
        self._large_asset_id = record.asset.asset_id
        self._large_png = None
        self._large_dim = dim
        if not record.source_fingerprints:
            return
        worker = LivePhotoPreviewWorker(
            record, request_id=0, scope=("large", record.asset.asset_id),
            parent=self, size=1600)
        self._large_worker = worker
        worker.finished.connect(self._large_preview_ready, Qt.ConnectionType.QueuedConnection)
        worker.start()

    def _cancel_large_worker(self):
        worker = self._large_worker
        if worker is not None:
            self._large_worker = None
            worker.cancel()
            self._retiring_workers.add(worker)
            worker.finished.connect(lambda w=worker: self._retired_large_worker(w))

    def _retired_large_worker(self, worker):
        self._retiring_workers.discard(worker)
        worker.deleteLater()

    def _large_preview_ready(self):
        worker = self._large_worker
        if worker is None or self.sender() is not worker:
            return
        self._large_worker = None
        worker.deleteLater()
        if not self._active or worker.record.asset.asset_id != self.active_asset_id:
            return
        if worker.fresh and worker.png:
            self._large_png = worker.png
            record = self.review.model.find(self.active_asset_id)
            if record is not None:
                self.preview.set_preview(worker.png, self._large_dim,
                                         record.asset.path.name, "")

    def navigate(self, delta):
        model = self.review.model
        index = model.visible_index(self.active_asset_id)
        if self._active and index.isValid():
            record = model.get(model.index((index.row() + delta) % model.rowCount(), 0))
            self.active_asset_id = record.asset.asset_id
            self.refresh()

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.NoModifier:
            if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                self.navigate(1 if event.key() == Qt.Key.Key_Right else -1)
                event.accept()
                return
        super().keyPressEvent(event)

    def _update_selection(self, *_):
        if self._active:
            index = self.review.model.visible_index(self.active_asset_id)
            selected = index.isValid() and self.review.grid.selectionModel().isSelected(index)
            label = "Bỏ chọn ảnh" if selected else "Chọn ảnh này"
            self.select_button.setChecked(selected)
            self.select_button.setText(label)
            self.select_button.setAccessibleName(label)
            self.select_button.setToolTip(label)

    def _select(self):
        index = self.review.model.visible_index(self.active_asset_id)
        if index.isValid():
            self.review.grid.selectionModel().select(index, QItemSelectionModel.SelectionFlag.Toggle)

    def _decide_v5(self, keep, *, keyboard=False):
        if self._choice_busy or not self._active:
            return
        model = self.review.model
        anchor = self.active_asset_id
        record = model.find(anchor)
        if (record is None or record.status not in ("OK", "PENDING")
                or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics):
            return
        if displayed_outcome(record) is keep and record.decision.override is keep:
            return
        queue = None
        if model.active_filter == "REVIEW":
            queue = tuple(row.asset.asset_id for i in range(model.rowCount())
                          if (row := model.get(model.index(i, 0))) is not None
                          and row.status == "OK" and needs_review(row))
        self._choice_busy = True
        try:
            changed = (self.review.set_manual_choice(anchor, keep, single=True) if keyboard
                       else self.review.set_manual_choice(anchor, keep))
        finally:
            self._choice_busy = False
        if not isinstance(changed, int) or changed <= 0 or not self._active:
            return
        if queue is not None and anchor in queue:
            from .review_order import next_unresolved_id
            following = next_unresolved_id(queue, anchor, model.find)
            if following is None:
                self.exit_large()
                return
            if model.visible_index(following).isValid():
                self.active_asset_id = following
                self.refresh()

    def _decide(self, keep):
        if getattr(self.review, "launch_workflow_version", 2) >= 3:
            self._decide_v5(keep)
            return
        model = self.review.model
        index = model.visible_index(self.active_asset_id)
        record = model.get(model.index(index.row(), 0)) if index.isValid() else None
        next_id = None
        if index.isValid() and model.rowCount() > 1:
            following = model.get(model.index((index.row() + 1) % model.rowCount(), 0))
            next_id = following.asset.asset_id if following is not None else None
        if record is not None and (displayed_outcome(record) is not keep or record.decision.override is not keep):
            self.review.set_manual_choice(record.asset.asset_id, keep)
        if next_id is not None and model.visible_index(next_id).isValid():
            self.active_asset_id = next_id
            self.refresh()

    def _open_detail(self):
        if self.review.model.visible_index(self.active_asset_id).isValid():
            self.review.open_photo(self.active_asset_id, show_details=True)

    def _open_folder(self):
        record = self.review.model.get(self.review.model.visible_index(self.active_asset_id))
        if record is not None:
            folder = record.asset.path.parent.absolute()
            if not folder.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self.review.status_label.setText(f"Không thể mở thư mục {folder}")


def install_large_review(window, stack):
    page = LargeReview(window)
    window.large_review = page
    stack.addWidget(page)
    page.set_mode(window.grid.display_mode)
    prefs = getattr(window, "general_settings_dialog", None)
    if prefs is not None:
        page.set_preview_background(prefs.preview_background())
    return page
