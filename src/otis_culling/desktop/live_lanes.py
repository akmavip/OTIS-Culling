"""Bounded native live progress, with thumbnails supplied by the analysis worker."""
from __future__ import annotations

from collections import Counter, OrderedDict, deque

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..engine import PhotoAnalysis
from .otis_progress import ProgressStrip
from .progress_page import measurement_text
from ..workflows.events import RunPhase

PREVIEW_SIZE = (160, 120)


def summary_rate_text(rate):
    if rate is None or rate <= 0:
        return "Đang đo…"
    value, unit = (rate, "ảnh/giây") if rate >= 1 else (1 / rate, "giây/ảnh")
    return f"{value:.1f}".replace(".", ",") + " " + unit


def summary_eta_text(eta_seconds):
    if eta_seconds is None:
        return "Đang đo…"
    return f"{max(1, round(eta_seconds))} giây" if eta_seconds < 60 else f"{round(eta_seconds / 60)} phút"


def summary_speed_text(rate, eta_seconds):
    """Plain speed/ETA line for the summary page (v11.18)."""
    if rate is None and eta_seconds is None:
        return "Đang đo tốc độ…"
    parts = []
    if eta_seconds is not None:
        remaining = (f"{max(1, round(eta_seconds))} giây" if eta_seconds < 60
                     else f"{round(eta_seconds / 60)} phút")
        parts.append("Còn khoảng " + remaining)
    if rate is not None and rate > 0:
        value, unit = (rate, "ảnh/giây") if rate >= 1 else (1 / rate, "giây/ảnh")
        parts.append(f"{value:.1f}".replace(".", ",") + " " + unit)
    return " · ".join(parts) or "Đang đo tốc độ…"


class LiveLanePanel(QWidget):
    laneSelected = Signal(str)
    thumbnailRequested = Signal(str, int)
    openRequested = Signal(str)
    groupExpanded = Signal(str)
    pauseRequested = Signal()
    resumeRequested = Signal()
    stopRequested = Signal()

    _LANES = {'ANY': 'Tất cả', 'BLUR': 'Mờ / rung', 'EYES_CLOSED': 'Nhắm mắt',
              'DUPLICATE': 'Gần giống'}
    _ACCENTS = {'BLUR': '#ed7f89', 'EYES_CLOSED': '#d68fbb', 'DUPLICATE': '#d0af69'}

    def __init__(self, parent=None, *, max_visible_group: int = 4, max_recent_records: int = 512,
                 deferred: bool = False, summary_only: bool = False):
        super().__init__(parent)
        self.deferred = bool(deferred)
        # v11.18 PD-05: run-and-forget page. No photos, lanes or detail opening;
        # only stage progress, an elapsed clock and speed/ETA.
        self.summary_only = bool(summary_only)
        self._dirty = False
        self.max_visible_group = max(1, int(max_visible_group))
        self.max_recent_records = max(16, int(max_recent_records))
        self.selected_lane = 'ANY'
        self.run_id: str | None = None
        self.generation: int | None = None
        self._records: dict[str, PhotoAnalysis] = {}
        self._lane_members: dict[str, frozenset[str]] = {}
        self._group_of: dict[str, str] = {}
        self._expanded: set[str] = set()
        self._active_overflow_group: str | None = None
        self._hovered_asset_id: str | None = None
        self._preview_asset_id: str | None = None
        self._latest_asset_id: str | None = None
        self._visible_ids: tuple[str, ...] = ()
        self._pictures: OrderedDict[str, tuple[bytes, QPixmap | None]] = OrderedDict()

        self.setObjectName('otisLiveProgress')
        self.setAccessibleName('Tiến độ lọc ảnh')
        self.setStyleSheet('''
            QFrame#otisProgressCard {background:#1b2028;border:1px solid #38414e;border-radius:9px;}
            QScrollArea, QWidget#otisProgressSurface {background:#0b0d11;border:0;}
            QLabel {color:#dce5f1;font:12px 'Segoe UI';background:transparent;}
            QListWidget#otisRecentPhotos {background:#171c23;color:#cdd7e3;font:12px 'Segoe UI';
                border:1px solid #39424f;border-radius:5px;padding:2px;}
            QListWidget#otisRecentPhotos::item {padding:3px 5px;}
            QListWidget#otisRecentPhotos::item:selected {background:#37465a;color:#f0f3f7;}
            QLabel#otisProgressHeading {font-size:17px;font-weight:600;color:#e7edf6;}
            QLabel#otisProgressNote {color:#9cacbf;}
            QLabel#otisProgressSection {font-weight:600;color:#dce5f1;}
            QLabel#otisEmptyStrip {border:1px dashed #4b5665;border-radius:6px;padding-left:12px;color:#9cacbf;}
            QLabel#otisCurrentFrame {background:#171c23;border:1px solid #3f4956;border-radius:5px;color:#a8b6c8;}
            QPushButton#otisLaneChoice {background:transparent;border:1px solid transparent;border-radius:4px;
                padding:3px 7px;text-align:left;color:#c9d5e5;}
            QPushButton#otisLaneChoice:checked {background:#293343;border:1px solid #43536c;color:#edf3fa;}
            QPushButton#otisLaneChoice:hover, QToolButton#otisProgressPhoto:hover {border:1px solid #7488a4;}
            QToolButton#otisProgressPhoto, QToolButton#otisProgressMore, QPushButton#otisProgressOverflow {
                background:#20262e;color:#ced9e9;border:1px solid #444e5c;border-radius:5px;font:12px 'Segoe UI';}
            QLabel#otisGroupSize {background:#493d28;color:#f0cd88;border-radius:7px;padding:0 4px;}
        ''')
        if self.summary_only:
            self._build_summary()
            self._refresh()
            return
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 4, 2, 4)
        layout.setSpacing(16)
        card = QFrame()
        card.setObjectName('otisProgressCard')
        card.setMaximumWidth(260)
        left = QVBoxLayout(card)
        left.setContentsMargins(12, 12, 12, 10)
        left.setSpacing(3)
        title = QLabel('Tiến độ lọc ảnh')
        title.setObjectName('otisProgressHeading')
        left.addWidget(title)
        self.stage_values = {}
        for key, label in (('scan', 'Quét thư mục'), ('analyze', 'Chấm ảnh'), ('group', 'Dựng kết quả')):
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            row.addStretch()
            value = QLabel('—')
            value.setObjectName('otisProgressNote')
            row.addWidget(value)
            self.stage_values[key] = value
            left.addLayout(row)
        self.speed_label = QLabel("")
        self.speed_label.setObjectName('otisProgressNote')
        self.speed_label.setWordWrap(True)
        left.addWidget(self.speed_label)
        left.addSpacing(6)
        self.results_heading = QLabel('Ảnh gần đây')
        self.results_heading.setObjectName('otisProgressSection')
        left.addWidget(self.results_heading)
        self.lane_buttons = {}
        for code in self._LANES:
            button = QPushButton()
            button.setObjectName('otisLaneChoice')
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, key=code: self.select_lane(key))
            self.lane_buttons[code] = button
            left.addWidget(button)
        self.photo_list = QListWidget()
        self.photo_list.setObjectName('otisRecentPhotos')
        self.photo_list.setAccessibleName('Ảnh đang được phân tích')
        self.photo_list.setMinimumSize(80, 50)
        self.photo_list.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.photo_list.setUniformItemSizes(True)
        self.photo_list.setMouseTracking(True)
        self.photo_list.itemEntered.connect(self._hover_item)
        self.photo_list.itemActivated.connect(self._open_item)
        left.addWidget(self.photo_list, 1)
        self.empty_label = QLabel('Chưa có ảnh phù hợp trong làn này.')
        self.empty_label.setWordWrap(True)
        self.empty_label.setObjectName('otisProgressNote')
        left.addWidget(self.empty_label)
        self.overflow_button = QPushButton('Xem thêm ảnh nhóm')
        self.overflow_button.setObjectName('otisProgressOverflow')
        self.overflow_button.clicked.connect(self._expand_active)
        left.addWidget(self.overflow_button)
        layout.addWidget(card, 1)

        scroll = QScrollArea()
        scroll.viewport().setObjectName('otisProgressSurface')
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(120)
        scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        surface = QWidget()
        surface.setObjectName('otisProgressSurface')
        right = QVBoxLayout(surface)
        right.setContentsMargins(0, 0, 8, 4)
        right.setSpacing(12)
        current = QHBoxLayout()
        self.preview_label = QLabel()
        self.preview_label.setObjectName('otisCurrentFrame')
        self.preview_label.setWordWrap(True)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFixedSize(*PREVIEW_SIZE)
        current.addWidget(self.preview_label)
        caption = QVBoxLayout()
        self.current_caption = QLabel()
        self.current_caption.setObjectName('otisProgressNote')
        caption.addWidget(self.current_caption)
        self.current_file = QLabel()
        self.current_file.setTextFormat(Qt.TextFormat.PlainText)
        self.current_file.setObjectName('otisProgressSection')
        self.current_file.setWordWrap(True)
        self.current_file.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        caption.addWidget(self.current_file)
        caption.addStretch()
        current.addLayout(caption, 1)
        right.addLayout(current)
        right.addStretch(1)
        self.strips = {}
        for code, color in self._ACCENTS.items():
            strip = ProgressStrip(self._LANES[code], color)
            strip.previewRequested.connect(self.hover_photo)
            strip.openRequested.connect(self.open_photo)
            strip.moreRequested.connect(lambda key=code: self._browse_lane(key))
            self.strips[code] = strip
            right.addWidget(strip)
        scroll.setWidget(surface)
        layout.addWidget(scroll, 2)
        self._refresh()

    _SUMMARY_STYLE = '''
        QFrame#otisSummaryCard {background:#171b22;border:1px solid #333b47;border-radius:14px;}
        QLabel#otisSummaryTitle {font:600 22px 'Segoe UI';color:#eef2f7;}
        QLabel#otisSummarySource {font:14px 'Segoe UI';color:#93a1b5;}
        QLabel#otisSummaryBig {font:600 52px 'Segoe UI';color:#f3f5f8;}
        QLabel#otisSummaryCaption {font:15px 'Segoe UI';color:#b7c2d1;}
        QLabel#otisSummaryKey {font:15px 'Segoe UI';color:#8f9db1;}
        QLabel#otisSummaryValue {font:600 15px 'Segoe UI';color:#e8edf3;}
        QLabel#otisSummaryStep {font:15px 'Segoe UI';color:#6f7b8e;}
        QLabel#otisSummaryStep[state="active"] {color:#f0f3f7;font-weight:600;}
        QLabel#otisSummaryStep[state="done"] {color:#aeb9c7;}
        QLabel#otisSummaryNote {font:13px 'Segoe UI';color:#7f8ca0;}
        QFrame#otisSummaryRule {background:#2a313b;border:0;max-height:1px;min-height:1px;}
        QProgressBar#otisSummaryBar {background:#262c35;border:0;border-radius:5px;}
        QProgressBar#otisSummaryBar::chunk {background:#c9a45c;border-radius:5px;}
        QPushButton#otisSummaryButton {background:#252b34;color:#dce3ec;border:1px solid #3d4552;
            border-radius:7px;padding:8px 22px;font:14px 'Segoe UI';}
        QPushButton#otisSummaryButton:hover {background:#2e3540;}
        QPushButton#otisSummaryStop {background:#3a2427;color:#f0c4c8;border:1px solid #6b3a40;
            border-radius:7px;padding:8px 22px;font:14px 'Segoe UI';}
        QPushButton#otisSummaryStop:hover {background:#4a2c30;}
    '''
    # Traffic-light order: red = scanning, yellow = scoring, green = building results.
    _STEPS = (('scan', 'Quét thư mục', '#e5534b'), ('analyze', 'Chấm ảnh', '#e2b93b'),
              ('group', 'Dựng kết quả', '#57ab5a'))

    def _build_summary(self):
        from PySide6.QtWidgets import QGridLayout, QProgressBar
        center = Qt.AlignmentFlag.AlignHCenter
        self.setStyleSheet(self.styleSheet() + self._SUMMARY_STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(2, 8, 2, 4)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        card = QFrame()
        card.setObjectName('otisSummaryCard')
        card.setMinimumWidth(420)
        card.setMaximumWidth(560)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        body = QVBoxLayout(card)
        body.setContentsMargins(34, 28, 34, 26)
        body.setSpacing(0)

        def label(text, name, align=center):
            widget = QLabel(text)
            widget.setObjectName(name)
            widget.setAlignment(align)
            return widget

        def rule():
            line = QFrame()
            line.setObjectName('otisSummaryRule')
            return line

        self.summary_title = label('Đang lọc ảnh', 'otisSummaryTitle')
        body.addWidget(self.summary_title)
        body.addSpacing(4)
        self.source_line = label('', 'otisSummarySource')
        self.source_line.setTextFormat(Qt.TextFormat.PlainText)
        self.source_line.setWordWrap(True)
        body.addWidget(self.source_line)
        body.addSpacing(18)
        self.percent_label = label('0%', 'otisSummaryBig')
        body.addWidget(self.percent_label)
        body.addSpacing(8)
        self.summary_bar = QProgressBar()
        self.summary_bar.setObjectName('otisSummaryBar')
        self.summary_bar.setRange(0, 1000)
        self.summary_bar.setTextVisible(False)
        self.summary_bar.setFixedHeight(10)
        body.addWidget(self.summary_bar)
        body.addSpacing(10)
        self.progress_text = label('Đang chuẩn bị…', 'otisSummaryCaption')
        body.addWidget(self.progress_text)
        body.addSpacing(22)
        body.addWidget(rule())
        body.addSpacing(16)

        facts = QGridLayout()
        facts.setHorizontalSpacing(16)
        facts.setVerticalSpacing(10)
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        self.clock_label = label('00:00', 'otisSummaryValue', right)
        self.clock_label.setToolTip('Thời gian thực từ lúc bấm, gồm cả lúc tạm dừng.')
        self.rate_label = label('Đang đo…', 'otisSummaryValue', right)
        self.eta_label = label('Đang đo…', 'otisSummaryValue', right)
        for line, (key, value) in enumerate((('Thời gian chạy', self.clock_label),
                                             ('Tốc độ', self.rate_label),
                                             ('Còn khoảng', self.eta_label))):
            facts.addWidget(label(key, 'otisSummaryKey', left), line, 0)
            facts.addWidget(value, line, 1)
        body.addLayout(facts)
        # Kept for set_speed() of the full lane page; the summary uses rate/eta labels.
        self.speed_label = QLabel(card)
        self.speed_label.hide()
        body.addSpacing(16)
        body.addWidget(rule())
        body.addSpacing(16)

        steps = QGridLayout()
        steps.setHorizontalSpacing(12)
        steps.setVerticalSpacing(12)
        self.stage_values = {}
        self.step_labels = {}
        for line, (key, text, color) in enumerate(self._STEPS):
            light = QLabel()
            light.setFixedSize(16, 16)
            name = label(text, 'otisSummaryStep', left)
            value = label('—', 'otisSummaryKey', right)
            self.step_labels[key] = (light, name, color)
            self.stage_values[key] = value
            steps.addWidget(light, line, 0)
            steps.addWidget(name, line, 1)
            steps.addWidget(value, line, 2)
        steps.setColumnStretch(1, 1)
        body.addLayout(steps)
        body.addSpacing(24)

        controls = QHBoxLayout()
        controls.setSpacing(10)
        controls.addStretch(1)
        self.pause_control = QPushButton('Tạm dừng')
        self.resume_control = QPushButton('Tiếp tục')
        self.stop_control = QPushButton('Dừng')
        for button, name, signal in ((self.pause_control, 'otisSummaryButton', self.pauseRequested),
                                     (self.resume_control, 'otisSummaryButton', self.resumeRequested),
                                     (self.stop_control, 'otisSummaryStop', self.stopRequested)):
            button.setObjectName(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(signal.emit)
            button.setVisible(False)
            controls.addWidget(button)
        controls.addStretch(1)
        body.addLayout(controls)
        body.addSpacing(16)
        note = label('Có thể để đó và làm việc khác. Xong sẽ báo ở chuông thông báo.', 'otisSummaryNote')
        note.setWordWrap(True)
        body.addWidget(note)

        row.addWidget(card, 3)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(2)
        self._set_steps(RunPhase.INITIALIZING)

    def _set_steps(self, phase):
        order = {RunPhase.INITIALIZING: 0, RunPhase.SCANNING: 0, RunPhase.ANALYZING: 1,
                 RunPhase.GROUPING: 2, RunPhase.SAVING: 3, RunPhase.COMPLETE: 3}
        current = order.get(phase, 0)
        for index, (key, _text, _color) in enumerate(self._STEPS):
            light, name, color = self.step_labels[key]
            state = 'done' if index < current else 'active' if index == current else 'wait'
            if name.property('state') == state:
                continue
            fill, edge = {'active': (color, '#ffffff55'), 'done': (color + '66', 'transparent'),
                          'wait': ('#2c323b', '#3a414c')}[state]
            light.setStyleSheet(f'background:{fill};border:2px solid {edge};border-radius:8px;')
            name.setProperty('state', state)
            name.style().unpolish(name)
            name.style().polish(name)

    def set_controls(self, *, pause: bool, resume: bool, stop: bool):
        """Mirror the window's Tạm dừng / Tiếp tục / Dừng state (summary page only)."""
        if not self.summary_only:
            return
        for button, enabled in ((self.pause_control, pause), (self.resume_control, resume),
                                (self.stop_control, stop)):
            button.setVisible(enabled)
            button.setEnabled(enabled)
        self.summary_title.setText('Đã tạm dừng' if resume and stop else 'Đang lọc ảnh')

    def set_source_line(self, text: str):
        if self.summary_only:
            self.source_line.setText(text)
            self.source_line.setVisible(bool(text))

    def set_elapsed(self, seconds):
        if self.summary_only:
            from .elapsed_text import format_clock
            self.clock_label.setText(format_clock(seconds))

    def update_progress(self, completed: int, total: int | None, *, found: int = 0,
                        phase=RunPhase.ANALYZING, grouped=0, group_total=0, grouping=False,
                        percent=None):
        self.stage_values["scan"].setText(f"Đã tìm {found}" if total is None else f"{total} ảnh")
        self.stage_values["analyze"].setText(
            f"{completed} · đang xác định tổng" if total is None else f"{completed} / {total}")
        self.stage_values["group"].setText(
            (f"{grouped} / {group_total} cảnh" if group_total else "Đang dựng")
            if grouping or phase == RunPhase.GROUPING else
            "Xong" if phase in (RunPhase.SAVING, RunPhase.COMPLETE) else "Chờ"
        )
        if self.summary_only:
            grouping = grouping or phase == RunPhase.GROUPING
            if grouping:
                text = (f"Dựng kết quả · {grouped:,} / {group_total:,} cảnh" if group_total
                        else "Dựng kết quả…")
            elif phase in (RunPhase.SAVING, RunPhase.COMPLETE):
                text = "Đang lưu kết quả…"
            elif total:
                text = f"{completed:,} / {total:,} ảnh đã chấm"
            else:
                text = f"Đang quét · đã tìm {found:,} ảnh"
            self.progress_text.setText(text.replace(",", "."))
            if percent is None:
                percent = 100. * completed / total if total else 0.
            value = max(0., min(100., float(percent)))
            self.percent_label.setText(f"{int(value)}%")
            self.summary_bar.setValue(round(value * 10))
            self._set_steps(RunPhase.GROUPING if grouping else RunPhase(phase))

    @staticmethod
    def _lanes_for(record) -> frozenset[str]:
        issues = record.decision.issues
        lanes = {'ANY'}
        if issues.intersection({'BLUR', 'BLUR_SUSPECTED_GLOBAL', 'MOTION_BLUR'}):
            lanes.add('BLUR')
        if 'EYES_CLOSED' in issues:
            lanes.add('EYES_CLOSED')
        return frozenset(lanes)

    def _remember(self, record):
        asset_id = record.asset.asset_id
        self._lane_members[asset_id] = self._lanes_for(record)
        if record.decision.group_id is not None:
            self._group_of[asset_id] = record.decision.group_id
        else:
            self._group_of.pop(asset_id, None)

    def lane_counts(self) -> dict[str, int]:
        counts = {key: 0 for key in self._LANES}
        for lanes in self._lane_members.values():
            for key in lanes:
                counts[key] += 1
        counts["DUPLICATE"] = len(set(self._group_of.values()))
        return counts

    def set_speed(self, rate, eta_seconds, origin="UNKNOWN", *, approximate_eta=False):
        if self.summary_only:
            self.rate_label.setText(summary_rate_text(rate))
            self.eta_label.setText(summary_eta_text(eta_seconds))
            return
        self.speed_label.setText(measurement_text(rate, eta_seconds, origin, approximate_eta=approximate_eta))

    def start(self, run_id: str, generation: int, *, keep_counts: bool = False):
        self._dirty = False
        self.run_id = str(run_id)
        self.generation = int(generation)
        self._records.clear()
        if not keep_counts:
            self._lane_members.clear()
            self._group_of.clear()
        self._expanded.clear()
        self._pictures.clear()
        self._hovered_asset_id = self._preview_asset_id = self._latest_asset_id = None
        self.selected_lane = 'ANY'
        self.set_speed(None, None)
        for value in self.stage_values.values():
            value.setText('—')
        if self.summary_only:
            self.progress_text.setText('Đang chuẩn bị…')
            self.percent_label.setText('0%')
            self.summary_bar.setValue(0)
            self._set_steps(RunPhase.INITIALIZING)
            self.set_elapsed(0)
        self._refresh()

    def push(self, record: PhotoAnalysis, *, run_id: str, generation: int) -> bool:
        if self.run_id != run_id or self.generation != generation:
            return False
        self._remember(record)
        if self.summary_only:
            return True
        self._latest_asset_id = record.asset.asset_id
        self._records[self._latest_asset_id] = record
        while len(self._records) > self.max_recent_records:
            del self._records[next(iter(self._records))]
        self._changed()
        return True

    def load_results(self, records, *, run_id: str, generation: int) -> bool:
        if self.run_id != run_id or self.generation != generation:
            return False
        records = list(records)
        for item in records:
            self._remember(item)
        if self.summary_only:
            return True
        recent = deque(records, maxlen=self.max_recent_records)
        self._records = {item.asset.asset_id: item for item in recent}
        self._changed()
        return True

    def _changed(self):
        if self.deferred:
            self._dirty = True
        else:
            self._refresh()

    def flush(self):
        """Publish the latest bounded lane contents once, when due."""
        if self._dirty:
            self._refresh()

    def select_lane(self, code: str):
        if code not in self._LANES:
            raise ValueError('INVALID_ISSUE_LANE')
        if self.summary_only:
            return
        self.selected_lane = code
        self._refresh()
        self.laneSelected.emit(code)

    def _browse_lane(self, code: str):
        self.select_lane(code)
        self.photo_list.setCurrentRow(0)
        self.photo_list.setFocus()

    def _refresh(self):
        self._dirty = False
        if self.summary_only:
            return
        lanes = {key: [] for key in self._LANES}
        group_sizes = Counter()
        for rec in self._records.values():
            issues = rec.decision.issues
            lanes['ANY'].append(rec)
            if issues.intersection({'BLUR', 'BLUR_SUSPECTED_GLOBAL', 'MOTION_BLUR'}):
                lanes['BLUR'].append(rec)
            if 'EYES_CLOSED' in issues:
                lanes['EYES_CLOSED'].append(rec)
            if rec.decision.group_id is not None:
                lanes['DUPLICATE'].append(rec)
            if rec.decision.group_id is not None:
                group_sizes[rec.decision.group_id] += 1
        self._expanded.intersection_update(group_sizes)
        groups = {rec.decision.group_id for rec in lanes['DUPLICATE'] if rec.decision.group_id is not None}
        counts = self.lane_counts()
        for code, button in self.lane_buttons.items():
            count = f"{counts['DUPLICATE']} nhóm" if code == 'DUPLICATE' else str(counts[code])
            button.setText(f'{self._LANES[code]}   {count}')
            button.setAccessibleName(f'Làn {self._LANES[code]} · {count}')
            button.setChecked(code == self.selected_lane)

        visible = []
        selected_group = None
        overflow = 0
        visible_counts = Counter()
        for rec in lanes[self.selected_lane]:
            group = rec.decision.group_id
            if group is not None and group not in self._expanded:
                if visible_counts[group] >= self.max_visible_group:
                    if selected_group is None:
                        selected_group = group
                    if selected_group == group:
                        overflow += 1
                    continue
                visible_counts[group] += 1
            visible.append(rec)
        self._visible_ids = tuple(record.asset.asset_id for record in visible)
        self._update_visible_items(visible)
        self.empty_label.setVisible(not visible)
        self._active_overflow_group = selected_group
        self.overflow_button.setEnabled(bool(overflow))
        self.overflow_button.setVisible(bool(overflow))
        self.overflow_button.setText(f'Xem thêm ảnh nhóm +{overflow}' if overflow else 'Không còn ảnh ẩn')
        self.overflow_button.setAccessibleName(self.overflow_button.text())

        visible_ids = set(self._visible_ids)
        for code, strip in self.strips.items():
            is_active = self.selected_lane in ('ANY', code)
            strip.setVisible(is_active)
            if is_active:
                matches = [rec for rec in lanes[code] if rec.asset.asset_id in visible_ids]
                count = f'{len(lanes[code])} ảnh'
                if code == 'DUPLICATE':
                    count = f'{len(groups)} nhóm · {count}'
                strip.update_records(matches, count_text=count,
                                     groups=group_sizes if code == 'DUPLICATE' else {},
                                     picture_for=self._picture)
        if self._hovered_asset_id not in visible_ids:
            self._hovered_asset_id = self._preview_asset_id = None
            latest = self._latest_asset_id if self._latest_asset_id in visible_ids else next(reversed(self._visible_ids), None)
            self._display(latest)

    def _update_visible_items(self, records: list[PhotoAnalysis]):
        listing = self.photo_list
        role = Qt.ItemDataRole.UserRole
        incoming = set(self._visible_ids)
        items = {}
        for row in reversed(range(listing.count())):
            item = listing.item(row)
            asset_id = item.data(role)
            if asset_id in incoming:
                items[asset_id] = item
            else:
                listing.takeItem(row)
        for row, record in enumerate(records):
            asset_id = record.asset.asset_id
            item = items.get(asset_id)
            if item is None:
                item = QListWidgetItem(record.asset.path.name)
                item.setData(role, asset_id)
                listing.insertItem(row, item)
            else:
                if listing.row(item) != row:
                    current = item is listing.currentItem()
                    selected = item.isSelected()
                    listing.insertItem(row, listing.takeItem(listing.row(item)))
                    if current:
                        listing.setCurrentItem(item)
                    item.setSelected(selected)
                if item.text() != record.asset.path.name:
                    item.setText(record.asset.path.name)

    def visible_asset_ids(self) -> tuple[str, ...]:
        return self._visible_ids

    def _picture(self, record):
        data = record.thumbnail_png
        if not data:
            return None
        key = record.asset.asset_id
        entry = self._pictures.get(key)
        if entry is not None and entry[0] is data:
            self._pictures.move_to_end(key)
            return entry[1]
        pixmap = QPixmap()
        picture = None
        if pixmap.loadFromData(data, 'PNG'):
            picture = pixmap.scaled(*PREVIEW_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        self._pictures[key] = (data, picture)
        self._pictures.move_to_end(key)
        while len(self._pictures) > 40:
            self._pictures.popitem(last=False)
        return picture

    def _display(self, asset_id, *, missing='Chưa có bản xem trước'):
        record = self._records.get(asset_id)
        picture = self._picture(record) if record is not None else None
        filename = record.asset.path.name if record is not None else ''
        self.current_file.setText(filename)
        self.current_file.setToolTip(filename)
        self.current_caption.setText('Ảnh đang xem' if self._hovered_asset_id else 'Ảnh vừa chấm')
        self.preview_label.setAccessibleName('Ảnh xem trước ' + filename)
        if picture is None:
            self.preview_label.setText(missing if record else 'Chưa có ảnh')
        else:
            self.preview_label.setPixmap(picture)
        return picture is not None

    def hover_photo(self, asset_id: str) -> bool:
        if asset_id not in self._visible_ids or asset_id not in self._records:
            return False
        self._hovered_asset_id = asset_id
        available = self._display(asset_id, missing='Đang tải ảnh xem trước…')
        self._preview_asset_id = asset_id if available else None
        self.thumbnailRequested.emit(asset_id, 512)
        return True

    def has_preview_for(self, asset_id: str) -> bool:
        return self._hovered_asset_id == asset_id and self._preview_asset_id == asset_id

    def accept_thumbnail(self, asset_id: str, png: bytes | None, *, run_id: str,
                         generation: int, message: str = 'Không có ảnh xem trước') -> bool:
        if (self.run_id != run_id or self.generation != generation
                or self._hovered_asset_id != asset_id or asset_id not in self._visible_ids
                or asset_id not in self._records):
            return False
        record = self._records[asset_id]
        previous = record.thumbnail_png
        if png:
            record.thumbnail_png = png
        if png and self._display(asset_id):
            self._preview_asset_id = asset_id
            self._refresh()
        else:
            record.thumbnail_png = previous
            self._preview_asset_id = None
            self.preview_label.setText(message)
        return True

    def open_photo(self, asset_id: str) -> bool:
        if asset_id not in self._visible_ids or asset_id not in self._records:
            return False
        self.openRequested.emit(asset_id)
        return True

    def _hover_item(self, item: QListWidgetItem):
        self.hover_photo(item.data(Qt.ItemDataRole.UserRole))

    def _open_item(self, item: QListWidgetItem):
        self.open_photo(item.data(Qt.ItemDataRole.UserRole))

    def _expand_active(self):
        group = self._active_overflow_group
        if group is not None:
            self._expanded.add(group)
            self._refresh()
            self.groupExpanded.emit(group)
