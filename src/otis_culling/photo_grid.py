"""Native virtual photo grid: original-inspired dimming, caption, hover and issue labels."""
from __future__ import annotations

from bisect import bisect_left
from collections import OrderedDict
from math import isfinite
from numbers import Real
from PySide6.QtCore import (
    QAbstractListModel, QModelIndex, QItemSelection, QItemSelectionModel, Qt, QSize, QRect, QRectF, Signal, QEvent, QTimer
)
from PySide6.QtGui import (
    QPainter, QImage, QColor, QFont, QPen, QFontMetrics, QContextMenuEvent
)
from PySide6.QtWidgets import QListView, QStyledItemDelegate, QStyle, QMenu, QLabel

from .desktop.detail_decision import review_shortcut_allowed
from .desktop.review_order import capture_key, review_order
from .desktop.otis_gallery_layout import GalleryRows, preview_ratio
from .core import needs_review, record_outcome, visible_override
from .culling.scenes import relation_label
from .desktop.review_filters import (
    DEFAULT_KEEP_EXCLUSIONS, ReviewFilterIndex, gallery_tags, matches, reset_keep_exclusions,
)
from .engine import PhotoAnalysis
from .ui import original_removed_image, source_border_kind
from .desktop.issue_presentation import (
    ISSUE_ORDER, ISSUE_MEANINGS, decision_label, displayed_outcome, dominant_issue, issue_badges, measured_face_rectangles,
)


def _valid_region_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(isinstance(v, Real) and not isinstance(v, bool) and isfinite(v) for v in box)
            and box[2] > 0 and box[3] > 0)


def defect_face_regions(item, face_issues) -> list:
    """A new policy owns affected subjects; legacy snapshots retain their original ROI."""
    evidence = item.quality_evidence
    if "policy_result" not in evidence:
        return item.face_regions
    policy = evidence.get("policy_result")
    if not isinstance(policy, dict):
        return []
    return [region["box"] for region in (policy.get("subject_regions") or [])
            if isinstance(region, dict) and region.get("code") in face_issues
            and _valid_region_box(region.get("box"))]


def edge_boxes(item) -> list:
    """Display typed measured edge boxes only for an actual edge warning/defect."""
    if "EDGE_INTRUDER" not in item.decision.issues:
        return []
    return [region["box"] for region in (item.quality_evidence.get("edge_regions") or [])
            if isinstance(region, dict) and _valid_region_box(region.get("box"))]


def _group_label(record):
    if label := relation_label(record):
        return label
    decision = record.decision
    if decision.group_id is None:
        return "Ảnh đơn"
    text = f"Nhóm {decision.group_id}"
    if decision.machine_rank is not None:
        text += f" · hạng #{decision.machine_rank}"
    return text


class PhotoListModel(QAbstractListModel):
    # A detail opened from a live lane can show an asset hidden by the grid filter.
    recordUpdated = Signal(str)

    def __init__(self, parent=None, *, related_order=True, strict_categories=False):
        super().__init__(parent)
        self.related_order = related_order
        self.strict_categories = strict_categories
        self.filter_index = ReviewFilterIndex() if strict_categories else None
        self._album_order = None
        self.analyses: list[PhotoAnalysis] = []
        self.visible: list[int] = []
        self._by_asset_id: dict[str, int] = {}
        self.active_filter = "ALL"
        self.issue_filter = "ANY"
        self.excluded_keep_keys = DEFAULT_KEEP_EXCLUSIONS if strict_categories else frozenset()
        self.context_ids = set()
        self._has_links = False
        self._order_signatures = {}

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self.visible)

    def get(self, index: QModelIndex) -> PhotoAnalysis | None:
        if not index.isValid() or index.row() < 0 or index.row() >= len(self.visible):
            return None
        return self.analyses[self.visible[index.row()]]

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        record = self.get(index)
        if record is None:
            return None
        context = "Ảnh đối chiếu" if record.asset.asset_id in self.context_ids else ""
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return record.asset.path.name
        if role == Qt.ItemDataRole.AccessibleDescriptionRole:
            badges = ", ".join(badge.label for badge in issue_badges(self.signs(record)))
            manual = "Bạn đã giữ" if visible_override(record) is True else ""
            return ". ".join(filter(None, (context, decision_label(record), manual, _group_label(record), badges)))
        if role == Qt.ItemDataRole.UserRole:
            return record.asset.asset_id
        return None

    def signs(self, record):
        if self.filter_index is not None:
            return self.filter_index.photos[record.asset.asset_id].signs
        return gallery_tags(record)

    def append(self, record: PhotoAnalysis):
        self._album_order = None
        if self.filter_index is not None:
            self.filter_index.update(record)
        index = len(self.analyses)
        self.analyses.append(record)
        self._by_asset_id[record.asset.asset_id] = index
        self._order_signatures[record.asset.asset_id] = self._signature(record)
        if self._has_links or self._linked(record):
            self._sync_order()
        elif self._accept(record):
            row = self._insertion_row(index)
            self.beginInsertRows(QModelIndex(), row, row)
            self.visible.insert(row, index)
            self.endInsertRows()

    def replace(self, records: list[PhotoAnalysis], *, reset_filters=False, reset_exclusions=False,
                preserve_variant=False):
        self.beginResetModel()
        if self.filter_index is not None and (reset_exclusions or (reset_filters and not records)):
            self.excluded_keep_keys = reset_keep_exclusions(
                self.excluded_keep_keys, preserve_variant=preserve_variant,
            )
        if reset_filters:
            self.active_filter = "ALL"
            self.issue_filter = "ANY"
        self._album_order = None
        if self.filter_index is not None:
            self.filter_index = ReviewFilterIndex()
            for record in records:
                self.filter_index.update(record)
        self.analyses = list(records)
        self._by_asset_id = {a.asset.asset_id: i for i, a in enumerate(records)}
        self._set_order()
        self.endResetModel()

    def upsert(self, record: PhotoAnalysis, *, thumbnail_only=False):
        """Update an existing preview card in-place, preserving grid scroll.

        For a filter transition only the affected row is inserted/removed;
        do not reset the model on every live worker event.
        """
        index = self._by_asset_id.get(record.asset.asset_id)
        if index is None:
            self.append(record)
            return
        key = record.asset.asset_id
        if self.filter_index is not None and not thumbnail_only:
            self.filter_index.update(record)
        signature = self._signature(record)
        previous_signature = self._order_signatures[key]
        self.analyses[index] = record
        if signature == previous_signature:
            current = self.visible_index(key)
            if current.isValid():
                self.dataChanged.emit(current, current, [])
            else:
                self.recordUpdated.emit(key)
            return
        self._order_signatures[key] = signature
        if previous_signature[:1] + previous_signature[2:] != signature[:1] + signature[2:]:
            self._album_order = None
        if (self._has_links or self._linked(record) or
                previous_signature[0] != signature[0]):
            self._sync_order()
        else:
            row = self._insertion_row(index)
            visible = row < len(self.visible) and self.visible[row] == index
            if visible and not self._accept(record):
                self.beginRemoveRows(QModelIndex(), row, row)
                self.visible.pop(row)
                self.endRemoveRows()
            elif not visible and self._accept(record):
                self.beginInsertRows(QModelIndex(), row, row)
                self.visible.insert(row, index)
                self.endInsertRows()
        current = self.visible_index(record.asset.asset_id)
        if current.isValid():
            self.dataChanged.emit(current, current, [])
        else:
            self.recordUpdated.emit(record.asset.asset_id)

    def _insertion_row(self, index):
        if not self.related_order:
            return bisect_left(self.visible, index)
        return bisect_left(self.visible, capture_key(self.analyses[index]),
                           key=lambda i: capture_key(self.analyses[i]))

    def _linked(self, record):
        return self.related_order and bool(
            record.decision.group_id or record.quality_evidence.get("merge_plan_v3")
            or record.quality_evidence.get("burst_v3", {}).get("peer_id")
        )

    def _signature(self, record):
        if not self.related_order:
            return (None, self._accept(record))
        rel = record.quality_evidence.get("burst_v3", {})
        plan = record.quality_evidence.get("merge_plan_v3") or {}
        membership = self.filter_index.photos[record.asset.asset_id] if self.filter_index else self._accept(record)
        return (capture_key(record), membership, record.decision.group_id,
                rel.get("peer_id"), rel.get("representative_id"), plan.get("base"),
                tuple(p.get("donor") for p in plan.get("assignments", ())))

    def _category_rows(self):
        if self._album_order is None:
            ordered, _ = review_order(self.analyses)
            self._album_order = [self._by_asset_id[r.asset.asset_id] for r in ordered]
        return [i for i in self._album_order if self._accept(self.analyses[i])]

    def _set_order(self):
        self._order_signatures = {r.asset.asset_id: self._signature(r) for r in self.analyses}
        if self.filter_index is not None and self.active_filter != "ALL":
            self.visible = self._category_rows()
            self.context_ids = set()
            self._has_links = any(self._linked(r) for r in self.analyses)
            return
        if not self.related_order:
            self.visible = [i for i, row in enumerate(self.analyses) if self._accept(row)]
            return
        rows, self.context_ids = review_order(self.analyses, self._accept, include_context=not self.strict_categories or self.active_filter == "ALL")
        if self.excluded_keep_keys:
            rows = [r for r in rows if not self._keep_excluded(r)]
            self.context_ids.intersection_update(r.asset.asset_id for r in rows)
        self.visible = [self._by_asset_id[r.asset.asset_id] for r in rows]
        self._has_links = any(self._linked(r) for r in self.analyses)

    def _sync_order(self):
        if self.filter_index is not None and self.active_filter != "ALL":
            visible, context = self._category_rows(), set()
        else:
            rows, context = review_order(self.analyses, self._accept)
            if self.excluded_keep_keys:
                rows = [r for r in rows if not self._keep_excluded(r)]
                context.intersection_update(r.asset.asset_id for r in rows)
            visible = [self._by_asset_id[r.asset.asset_id] for r in rows]
        if visible != self.visible or context != self.context_ids:
            self.beginResetModel()
            self.visible = visible
            self.context_ids = context
            self.endResetModel()
        self._has_links = any(self._linked(r) for r in self.analyses)

    def matches_outcome(self, item: PhotoAnalysis) -> bool:
        if self.active_filter == "ALL":
            return True
        if self.filter_index is not None:
            return self.filter_index.photos[item.asset.asset_id].category == self.active_filter
        if self.active_filter == "REVIEW":
            return needs_review(item)
        from .culling.keep_budget import REASON
        from .core import policy_disposition
        reserve = bool(item.quality_evidence.get("policy_result")) and policy_disposition(
            item.status, item.decision, item.quality_evidence) == ("reject", REASON)
        if self.active_filter == "RESERVE":
            return reserve
        return not reserve and record_outcome(item) is (self.active_filter == "KEEP")

    def _keep_excluded(self, item):
        if not self.excluded_keep_keys or self.filter_index is None:
            return False
        entry = self.filter_index.photos[item.asset.asset_id]
        return entry.category == "KEEP" and not entry.keys.isdisjoint(self.excluded_keep_keys)

    def set_excluded_keep_keys(self, keys):
        if self.filter_index is None:
            return
        excluded = frozenset(keys) - {"ANY"}
        if excluded != self.excluded_keep_keys:
            self.excluded_keep_keys = excluded
            self._apply_filter()

    def _accept(self, item: PhotoAnalysis) -> bool:
        if self.filter_index is not None:
            entry = self.filter_index.photos[item.asset.asset_id]
            return ((self.active_filter == "ALL" or entry.category == self.active_filter)
                    and self.issue_filter in entry.keys and not self._keep_excluded(item))
        return self.matches_outcome(item) and matches(item, self.issue_filter)

    def set_filter(self, name: str):
        assert name in ("ALL", "KEEP", "REJECT", "REVIEW", "RESERVE")
        if self.filter_index is None or "/" not in self.issue_filter:
            self.issue_filter = "ANY"
        self.active_filter = name
        self._apply_filter()

    def set_issue(self, issue: str):
        self.issue_filter = issue
        self._apply_filter()

    def _apply_filter(self):
        if self.filter_index is None or self.active_filter == "ALL":
            self.refilter()
            return
        self.beginResetModel()
        self.visible = self._category_rows()
        self.context_ids = set()
        self.endResetModel()

    def refilter(self, *, changed=()):
        self.beginResetModel()
        if changed and self.filter_index is not None:
            self._album_order = None
            for record in changed:
                self.filter_index.update(record)
        self._set_order()
        self.endResetModel()

    def asset_ids(self):
        return self._by_asset_id.keys()

    def find(self, asset_id: str) -> PhotoAnalysis | None:
        index = self._by_asset_id.get(asset_id)
        return self.analyses[index] if index is not None else None

    def visible_index(self, asset_id: str | None) -> QModelIndex:
        position = self._by_asset_id.get(asset_id)
        if position is not None:
            try:
                return self.index(self.visible.index(position), 0)
            except ValueError:
                pass
        return QModelIndex()


class PhotoCardDelegate(QStyledItemDelegate):
    CARD_W = 194
    CARD_H = 231
    IMAGE_HEIGHT = 183

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cache: OrderedDict[tuple[str, bool, int], QImage] = OrderedDict()
        self.max_cache_bytes = 24 * 1024 * 1024
        self.max_cache_entries = 512
        self._cache_bytes = 0
        self.card_width = self.CARD_W
        self.card_height = self.CARD_H
        self.image_height = self.IMAGE_HEIGHT
        self.badge_font = QFont("Segoe UI", 8)

    def set_card_size(self, width: int, height: int):
        self.card_width = int(width)
        if self.parent().display_mode == "LIST":
            self.card_height = int(height)
            self.image_height = 52
            return
        metrics = QFontMetrics(self.badge_font, self.parent())
        left, top = self._badge_margins()
        rows = self._compact_badge_rows(issue_badges(ISSUE_ORDER), width - 18 - left - 4, metrics)
        minimum_height = self.status_height() + 48 + top + 5 + len(rows) * (max(18, metrics.height() + 2) + 1)
        self.card_height = max(int(height), minimum_height)
        self.image_height = self.card_height - 48

    def minimum_image_height(self, row, width):
        record = self.parent().model().get(self.parent().model().index(row, 0))
        if record is None:
            return 65
        badges = issue_badges(self.parent().model().signs(record))
        metrics = QFontMetrics(self.badge_font, self.parent())
        lines = self._compact_badge_rows(badges, max(1, width - 8), metrics)
        return 68 + len(lines) * (max(18, metrics.height() + 2) + 1)

    def image_rect(self, item_rect: QRect) -> QRect:
        if self.parent().display_mode == "LIST":
            return self.list_columns(item_rect)["thumbnail"]
        bounds = item_rect.adjusted(3, 3, -3, -3)
        height = bounds.height() - 48 - self.status_height()
        if self.parent().display_mode != "GRID":
            height = min(height, self.image_height)
        return QRect(bounds.x() + 6, bounds.y() + 6,
                     max(1, bounds.width() - 12), max(1, height))

    def status_height(self):
        font = QFont("Segoe UI", 8, QFont.Weight.Bold)
        return QFontMetrics(font, self.parent()).height() + 6

    def status_rect(self, rect, label):
        font = QFont("Segoe UI", 8, QFont.Weight.Bold)
        height = self.status_height()
        margins = min(3, max(0, (rect.width() - 1) // 2))
        width = min(rect.width() - 2 * margins,
                    QFontMetrics(font, self.parent()).horizontalAdvance(label) + 12)
        left = min(11, rect.width() - width - margins)
        return QRect(rect.left() + left, rect.bottom() - 44 - height, width, height)

    def card_action_rects(self, item_rect: QRect) -> dict[str, QRect]:
        """Share painted and clickable controls, keeping selection clear of rank."""
        if self.parent().display_mode == "LIST":
            columns = self.list_columns(item_rect)
            thumb = columns["thumbnail"]
            return {"select": columns["select"], "group": columns["group"],
                    "keep": columns["keep"], "expand": QRect(thumb.right() - 20, thumb.top(), 21, 21)}
        inner = self.image_rect(item_rect)
        return {
            "select": QRect(inner.x() + 5, inner.y() + 5, 23, 23),
            "expand": QRect(inner.right() - 27, inner.y() + 5, 23, 23),
            "keep": QRect(inner.x() + 5, inner.y() + 35, 67, 27),
            "group": QRect(inner.x() + 35, inner.y() + 5,
                           min(96, max(1, inner.width() - 70)), 20),
        }

    def _badge_margins(self) -> tuple[int, int]:
        return (4, 63)

    def list_columns(self, item_rect):
        inner = item_rect.adjusted(11, 8, -11, -8)
        middle = item_rect.center().y()
        thumb = QRect(inner.left(), middle - 26, 42, 52)
        select = QRect(inner.right() - 21, middle - 11, 22, 22)
        metrics = QFontMetrics(self.badge_font, self.parent())
        decision_width = max(metrics.horizontalAdvance("Chưa duyệt") + 6,
                             metrics.horizontalAdvance("Máy chọn #9") + 6,
                             min(100, inner.width() // 8))
        decision_x = select.left() - 12 - decision_width
        name_x = thumb.right() + 12
        space = max(2, decision_x - 20 - name_x)
        name_width = round(space * .52)
        badges_x = name_x + name_width + 10
        return {
            "thumbnail": thumb,
            "filename": QRect(name_x, middle - 20, name_width, 20),
            "group": QRect(name_x, middle + 1, name_width, 20),
            "badges": QRect(badges_x, inner.top(), space - name_width, inner.height()),
            "decision": QRect(decision_x, middle - 21, decision_width, 20),
            "keep": QRect(decision_x, middle + 1, min(54, decision_width), 22),
            "select": select,
        }

    @staticmethod
    def _compact_badge_rows(badges, available_width: int, metrics: QFontMetrics):
        rows = [[]]
        used = 0
        for badge in badges:
            label = badge.compact_label or badge.label
            width = metrics.horizontalAdvance(label) + 6
            if used and used + width > available_width:
                rows.append([])
                used = 0
            rows[-1].append((badge, label, used, width))
            used += width + 3
        return rows

    def badge_layout(self, item_rect: QRect, issues):
        """Use the same text and box positions for painting, mouse and help."""
        if not self.parent().show_results:
            return ()
        badges = issue_badges(issues)
        if not badges:
            return ()
        metrics = QFontMetrics(self.badge_font, self.parent())
        if self.parent().display_mode == "LIST":
            area = self.list_columns(item_rect)["badges"]
            rows = self._compact_badge_rows(badges, area.width(), metrics)
            if len(badges) == 1:
                badge = badges[0]
                full_width = metrics.horizontalAdvance(badge.label) + 6
                if full_width <= area.width():
                    rows = [[(badge, badge.label, 0, full_width)]]
            height = max(18, metrics.height() + 2)
            top = area.center().y() - (len(rows) * (height + 1) - 1) // 2
            return tuple((badge, label, QRect(area.x() + offset, top + line * (height + 1), width, height))
                         for line, row in enumerate(rows) for badge, label, offset, width in row)
        inner = self.image_rect(item_rect)
        left, top = self._badge_margins()
        width = inner.width() - left - 4
        if (metrics.height() <= 18
                and inner.height() - top - 5 >= len(badges) * 19
                and all(metrics.horizontalAdvance(badge.label) + 10 <= width for badge in badges)):
            y = inner.bottom() - 4 - len(badges) * 19
            return tuple((badge, badge.label, QRect(inner.x() + left, y + row * 19, width, 18))
                         for row, badge in enumerate(badges))

        rows = self._compact_badge_rows(badges, width, metrics)
        height = max(18, metrics.height() + 2)
        y = inner.bottom() - 4 - len(rows) * (height + 1)
        x = inner.x() + left
        return tuple((badge, label, QRect(x + offset, y + row_index * (height + 1), size, height))
                     for row_index, row in enumerate(rows)
                     for badge, label, offset, size in row)

    def badge_at(self, item_rect, issues, point):
        return next((badge for badge, _, box in self.badge_layout(item_rect, issues)
                     if box.contains(point)), None)

    def helpEvent(self, event, view, option, index):
        if event.type() == QEvent.Type.ToolTip:
            return True
        return super().helpEvent(event, view, option, index)

    def invalidate(self, asset_id: str):
        for key in tuple(self.cache):
            if key[0] == asset_id:
                image = self.cache.pop(key)
                self._cache_bytes -= image.sizeInBytes()

    def _thumbnail_image(self, item: PhotoAnalysis) -> QImage:
        kept = displayed_outcome(item) is not False
        key = (item.asset.asset_id, kept, hash(item.thumbnail_png))
        image = self.cache.get(key)
        if image is not None:
            self.cache.move_to_end(key)
            return image

        image = QImage.fromData(item.thumbnail_png, "PNG")
        if image.isNull():
            return image
        if not kept:
            image = original_removed_image(image, QColor("#0a0b0f"))
        size = image.sizeInBytes()
        if size > self.max_cache_bytes or self.max_cache_entries <= 0:
            return image
        self.cache[key] = image
        self._cache_bytes += size
        while self._cache_bytes > self.max_cache_bytes or len(self.cache) > self.max_cache_entries:
            _, evicted = self.cache.popitem(last=False)
            self._cache_bytes -= evicted.sizeInBytes()
        return image

    def sizeHint(self, option, index):
        grid = self.parent()
        if grid.display_mode == "GRID" and index.isValid():
            # QListView wraps when a cell's right edge reaches its layout boundary.
            width = grid.gallery_layout_width()
            target = max(80, self.card_width - (self.CARD_W - self.IMAGE_HEIGHT))
            size = grid.gallery_rows.size(index.row(), index.model().rowCount(), width, target)
            return QSize(size[0], size[1] + self.status_height() + 4)
        if self.parent().display_mode == "LIST":
            view = self.parent()
            width = max(1, view.viewport().width() - 2 * view.spacing())
            badges_width = self.list_columns(QRect(0, 0, width, 70))["badges"].width()
            metrics = QFontMetrics(self.badge_font, view)
            rows = self._compact_badge_rows(issue_badges(ISSUE_ORDER), badges_width, metrics)
            height = max(self.card_height, 20 + len(rows) * (max(18, metrics.height() + 2) + 1))
            return QSize(width, height)
        return QSize(self.card_width, self.card_height)

    def paint(self, painter: QPainter, option, index):
        item: PhotoAnalysis | None = index.model().get(index)
        if item is None:
            return
        grid = self.parent()
        results = grid.show_results
        if (item.status == "PENDING" and not item.thumbnail_png
                and grid.viewport().rect().intersects(option.rect)):
            grid.thumbnailNeeded.emit(item.asset)
        painter.save()
        try:
            bounds = option.rect.adjusted(3, 3, -3, -3)
            list_mode = self.parent().display_mode == "LIST"
            painter.setPen(QColor("#303641") if list_mode else Qt.PenStyle.NoPen)
            high_contrast = bool(self.parent().property("highContrastReview"))
            painter.setBrush(QColor("#000000" if high_contrast else "#191d24" if list_mode else "#14171c"))
            painter.drawRoundedRect(QRectF(bounds), 8, 8)
            inner = self.image_rect(option.rect)
            controls = self.card_action_rects(option.rect)
            painter.fillRect(inner, QColor("#000000" if high_contrast else "#0d0f13"))
            target = None
            image = self._thumbnail_image(item) if item.thumbnail_png else QImage()
            if not image.isNull():
                scaled = image.size()
                scaled.scale(inner.size(), Qt.AspectRatioMode.KeepAspectRatio)
                target = QRect(
                    inner.center().x() - scaled.width() // 2,
                    inner.center().y() - scaled.height() // 2,
                    scaled.width(), scaled.height()
                )
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawImage(QRectF(target), image)
                if results and grid.display_mode == "GRID" and displayed_outcome(item) is False:
                    painter.fillRect(target, QColor(0, 0, 0, 92))
            else:
                painter.setPen(QColor("#FFFFFF" if high_contrast else "#8792a0"))
                placeholder = {
                    "PENDING": "Chưa phân tích",
                    "UNSUPPORTED": "RAW không hỗ trợ",
                    "UNREADABLE": "Không đọc được",
                }.get(item.status, "Không có ảnh xem trước")
                history_status = grid.history_preview_status(item.asset.asset_id)
                if history_status is not None:
                    placeholder = history_status
                painter.drawText(inner, Qt.AlignmentFlag.AlignCenter,
                                 "—" if list_mode and history_status is None else placeholder)
            if grid._history_paint_ids is not None and grid.viewport().rect().intersects(option.rect):
                grid._history_paint_ids.append((item.asset.asset_id, not image.isNull()))

            owner = self.parent()
            hovered = (bool(option.state & QStyle.StateFlag.State_MouseOver)
                       or (getattr(owner, "_hover_row", None) is not None
                           and owner._hover_row == index.row()))
            focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            # Source-fidelity: outer border describes decision/review state,
            # not the first issue badge color. All issues keep their own badges.
            outcome = displayed_outcome(item)
            review = needs_review(item)
            issue_set=set(item.decision.issues)
            border_type = source_border_kind(
                manual_kept=visible_override(item) is True,
                head_down_unreviewed=(
                    review or ("HEAD_DOWN_EYE" in issue_set and item.decision.override is None)
                ),
                duplicate_tab=(
                    index.model().active_filter == "REJECT"
                    and index.model().issue_filter == "DUPLICATE"
                ),
                machine_selected=(
                    item.decision.machine_rank is not None
                    and item.decision.auto_keep
                ),
                # Warnings (such as darkness) are separate from NAC_LOI.
                originally_error=bool(issue_set & {"BLUR", "EYES_CLOSED", "UNREADABLE"})
                and "MODEL_REVIEW_ONLY_NO_AUTO_REJECT" not in item.diagnostics,
                rejected=outcome is False,
            )
            colors = {"giu": "#2cc692", "xam": "#526070", "canh_bao": "#e39f4c"}
            # Selection/focus rings must never fill over the thumbnail.
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if not results:
                border_type = None
            if border_type or hovered:
                painter.setPen(QPen(QColor(colors.get(border_type,"#3c414c")), 2))
                painter.drawRoundedRect(QRectF(bounds).adjusted(1, 1, -1, -1), 8, 8)
            if selected:
                painter.setPen(QPen(QColor("#f0d79d"), 2))
                painter.drawRoundedRect(QRectF(bounds).adjusted(3, 3, -3, -3), 7, 7)
            if focused:
                focus_color = "#FFD740" if high_contrast else "#55C5FF"
                painter.setPen(QPen(QColor(focus_color), 2))
                painter.drawRoundedRect(QRectF(bounds).adjusted(5, 5, -5, -5), 7, 7)

            face_issues = set(item.decision.issues).intersection(
                {"BLUR", "EYES_CLOSED", "HEAD_DOWN_EYE", "EYE_UNCERTAIN"}
            )
            regions = defect_face_regions(item, face_issues) if results else []
            if face_issues and regions and target is not None:
                face_color = issue_badges(face_issues)[0].color
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(face_color), 2))
                for x, y, width, height in measured_face_rectangles(
                    issues=face_issues, face_regions=regions,
                    bounds=(target.x(), target.y(), target.width(), target.height())
                ):
                    painter.drawRect(QRectF(x, y, width, height))
            if results and target is not None:
                boxes = edge_boxes(item)
                if boxes:
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(QColor("#D99758"), 2, Qt.PenStyle.DashLine))
                    for x, y, width, height in boxes:
                        rect = QRectF(target.x() + x * target.width(),
                                      target.y() + y * target.height(),
                                      width * target.width(), height * target.height())
                        clipped = rect.intersected(QRectF(target))
                        if not clipped.isEmpty():
                            painter.drawRect(clipped)
            named_relation = relation_label(item) if item.decision.group_id else ''
            card_label = ""
            if review:
                card_label = "Cần duyệt"
            elif visible_override(item) is not None:
                card_label = "Bạn đã giữ" if item.decision.override else "Bạn đã bỏ"
            elif outcome is False:
                card_label = "Bỏ"
            elif not named_relation and item.decision.group_id and item.decision.machine_rank is not None:
                prefix = "Máy chọn" if outcome is True else "Nhóm"
                card_label = f"{prefix} #{item.decision.machine_rank}"
            if item.asset.asset_id in index.model().context_ids:
                card_label = "Ảnh đối chiếu"
            if results and card_label and not list_mode:
                tag = self.status_rect(option.rect, card_label)
                painter.setBrush(QColor("#000000" if high_contrast else "#40321e" if review else "#214037"))
                painter.setPen(QColor("#ffffff" if high_contrast else "#f4c27d" if review else "#82f0bd"))
                painter.drawRoundedRect(QRectF(tag), 4, 4)
                painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
                text_rect = tag.adjusted(6, 0, -6, 0)
                text = painter.fontMetrics().elidedText(
                    card_label, Qt.TextElideMode.ElideRight, text_rect.width()
                )
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, text)

            if list_mode:
                self._paint_list_labels(painter, option.rect, item, selected, hovered or focused, high_contrast)

            if hovered or focused:
                painter.setBrush(QColor("#13161b"))
                painter.setPen(QColor("#dce3ea"))
                chooser = controls["select"]
                if not list_mode:
                    painter.drawEllipse(QRectF(chooser))
                    if selected:
                        painter.drawText(chooser, Qt.AlignmentFlag.AlignCenter, "✓")
                expand = controls["expand"]
                painter.drawRoundedRect(QRectF(expand), 4, 4)
                painter.drawText(expand, Qt.AlignmentFlag.AlignCenter, "⤢")
                action = controls["keep"]
                offer_keep = outcome is not True
                painter.setBrush(QColor("#217e65") if offer_keep else QColor("#a5534f"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(QRectF(action), 5, 5)
                painter.setPen(QColor("#ffffff"))
                painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
                painter.drawText(action, Qt.AlignmentFlag.AlignCenter,
                                 "Giữ" if offer_keep else "Bỏ")

            painter.setFont(self.badge_font)
            for badge, label, pill in self.badge_layout(option.rect, index.model().signs(item)):
                painter.setPen(QColor(badge.color))
                painter.setBrush(QColor(25, 29, 35, 230))
                painter.drawRoundedRect(QRectF(pill), 4, 4)
                painter.drawText(pill.adjusted(3, 0, -3, 0),
                                 Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)

            if list_mode:
                return
            painter.setPen(QColor("#c3c6d1") if not results or outcome is not False else QColor("#737c86"))
            painter.setFont(QFont("Segoe UI", 9))
            caption = QRect(bounds.x() + 8, bounds.bottom() - 31,
                            bounds.width() - 16, 24)
            if named_relation:
                caption.moveTop(bounds.bottom() - 39)
                group_box = self.scene_caption_rect(option.rect)
                painter.setFont(QFont("Segoe UI", 8))
                painter.setPen(QColor("#abe0c7"))
                card_relation = named_relation
                rel = item.quality_evidence.get("burst_v3", {})
                if rel.get("group_name") and rel.get("representative_id") and not rel.get("exception"):
                    if rel["representative_id"] == item.asset.asset_id:
                        card_relation = f"Chọn từ nhóm {rel['group_name']} · {rel['duplicate_count'] + 1} ảnh"
                    else:
                        card_relation = "Đã giữ " + rel["representative_name"]
                if not results:
                    card_relation = "Ảnh cùng nhóm"
                    painter.setPen(QColor("#a6afbd"))
                label = painter.fontMetrics().elidedText(card_relation, Qt.TextElideMode.ElideRight, group_box.width())
                painter.drawText(group_box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
                painter.setFont(QFont("Segoe UI", 9))
                painter.setPen(QColor("#c3c6d1"))
            text = QFontMetrics(painter.font()).elidedText(
                item.asset.path.name, Qt.TextElideMode.ElideMiddle,
                caption.width())
            painter.drawText(caption, Qt.AlignmentFlag.AlignVCenter |
                             Qt.AlignmentFlag.AlignLeft, text)
        finally:
            painter.restore()

    def scene_caption_rect(self, item_rect):
        bounds = item_rect.adjusted(3, 3, -3, -3)
        return QRect(bounds.left()+8, bounds.bottom()-18, max(1,bounds.width()-16), 17)

    def _paint_list_labels(self, painter, bounds, item, selected, interactive, high_contrast):
        columns = self.list_columns(bounds)
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        decision = ("Ảnh đối chiếu" if item.asset.asset_id in self.parent().model().context_ids
                    else decision_label(item))
        results = self.parent().show_results
        if not results:
            decision = ""
        status = columns["decision"]
        provenance = ""
        if visible_override(item) is True:
            provenance = "Bạn đã giữ"
        elif (item.decision.override is None and displayed_outcome(item) is True
              and item.decision.machine_rank is not None):
            provenance = f"Máy chọn #{item.decision.machine_rank}"
        if not interactive and not provenance:
            status.moveTop(bounds.center().y() - status.height() // 2)
        for rect, text, point_size, color in (
            (columns["filename"], item.asset.path.name, 9, "#d8dde5"),
            (columns["group"], _group_label(item) if results else
              ("Ảnh cùng nhóm" if item.decision.group_id else ""), 8, "#a6afbd"),
            (status, decision, 8, {"Giữ lại": "#82d2ac", "Cần duyệt": "#f4c27d"}.get(decision, "#acb5c2")),
        ):
            painter.setFont(QFont("Segoe UI", point_size))
            painter.setPen(QColor("#ffffff" if high_contrast else color))
            label = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, rect.width())
            painter.drawText(rect, align, label)
        if results and provenance and not interactive:
            tag = QRect(status.x(), columns["keep"].y(), status.width(), 20)
            painter.setPen(QColor("#ffffff" if high_contrast else "#82d2ac"))
            painter.setBrush(QColor("#22352e"))
            painter.drawRoundedRect(QRectF(tag), 4, 4)
            label = painter.fontMetrics().elidedText(provenance, Qt.TextElideMode.ElideRight, tag.width() - 6)
            painter.drawText(tag.adjusted(3, 0, -3, 0), align, label)
        chooser = columns["select"]
        painter.setPen(QColor("#f0d79d" if selected else "#9ca7b5"))
        painter.setBrush(QColor("#d7b66d") if selected else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(chooser))
        if selected:
            painter.setPen(QColor("#201a10"))
            painter.drawText(chooser, Qt.AlignmentFlag.AlignCenter, "✓")


class PhotoGrid(QListView):
    thumbnailNeeded = Signal(object)
    historyViewportPainted = Signal(int, object)
    displayModeChanged = Signal(str)
    keepRequested = Signal(str)
    keepOnlyRequested = Signal(str)
    rejectOnlyRequested = Signal(str)
    openRequested = Signal(str)
    groupRequested = Signal(str)
    manualDecisionRequested = Signal(str,bool)
    issueRequested = Signal(str,str)

    def __init__(self, model: PhotoListModel, parent=None):
        super().__init__(parent)
        self.keep_only_keyboard = False
        self.setModel(model)
        self.display_mode = "GRID"
        self._history_generation = None
        self._history_paint_ids = None
        self._history_preview_errors = {}
        self._history_banner = QLabel("Đang mở kết quả đã lưu...", self.viewport())
        self._history_banner.setStyleSheet("background:#222b39;color:white;padding:8px;border-radius:4px")
        self._history_banner.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._history_banner.hide()
        self.show_results = True
        self._pressed_action = None
        self._hover_row: int | None = None
        self.card_delegate = PhotoCardDelegate(self)
        self._gallery_width = None
        self._gallery_resize_timer = QTimer(self)
        self._gallery_resize_timer.setSingleShot(True)
        self._gallery_resize_timer.setInterval(100)
        self._gallery_resize_timer.timeout.connect(self._commit_gallery_resize)
        self.gallery_rows = GalleryRows(
            lambda row: preview_ratio(model.get(model.index(row, 0))),
            self.card_delegate.minimum_image_height,
        )
        model.modelAboutToBeReset.connect(self.gallery_rows.reset)
        model.rowsAboutToBeInserted.connect(self._gallery_rows_changing)
        model.rowsAboutToBeRemoved.connect(self._gallery_rows_changing)
        model.dataChanged.connect(self._gallery_data_changed)
        self.setItemDelegate(self.card_delegate)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Fixed)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setUniformItemSizes(False)
        self.setGridSize(QSize())
        self.setSpacing(0)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.viewport().installEventFilter(self)
        self.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self._selected_asset_ids: set[str] = set()
        self._restoring_selection = False
        self.selectionModel().selectionChanged.connect(self._remember_selection)
        model.modelAboutToBeReset.connect(self._begin_selection_reset)
        model.modelReset.connect(self._restore_selection)
        self.setStyleSheet(
            "QListView {background:#0a0b0f; border:0; outline:none;}"
            "QScrollBar:vertical {background:#111319; width:10px;}"
            "QScrollBar::handle:vertical {background:#434751; border-radius:4px;}"
        )
        self.doubleClicked.connect(self._double_click)

    def set_history_tracking(self, generation):
        if generation is None or generation != self._history_generation:
            self._history_preview_errors.clear()
        self._history_generation = generation
        self.viewport().update()

    def set_history_preview_status(self, asset_id, status):
        self._history_preview_errors[asset_id] = status
        index = self.model().visible_index(asset_id)
        if index.isValid():
            self.viewport().update(self.visualRect(index))

    def history_preview_status(self, asset_id):
        status = self._history_preview_errors.get(asset_id)
        if status == "STALE":
            return "Tệp nguồn đã thay đổi"
        if status == "UNAVAILABLE":
            return "Không tải được ảnh xem trước"
        if self._history_generation is not None:
            return "Đang tải ảnh xem trước…"
        return None

    def set_history_loading(self, loading):
        self.setEnabled(not loading)
        if loading:
            self._history_banner.adjustSize()
            self._history_banner.move(8, 8)
            self._history_banner.raise_()
            self._history_banner.show()
        else:
            self._history_banner.hide()

    def history_visible_ids(self):
        # Layout has already executed when called from the queued paint slot.
        viewport = self.viewport().rect()
        return tuple(self.model().get(index).asset.asset_id
                     for row in range(self.model().rowCount())
                     if self.visualRect(index := self.model().index(row, 0)).intersects(viewport))

    def paintEvent(self, event):
        generation = self._history_generation
        self._history_paint_ids = [] if generation is not None else None
        try:
            super().paintEvent(event)
            ids = tuple(dict.fromkeys(self._history_paint_ids or ()))
        finally:
            self._history_paint_ids = None
        if generation is not None:
            self.historyViewportPainted.emit(generation, ids)

    def gallery_layout_width(self):
        # A reserved scrollbar makes the width independent of how many rows fit.
        if self._gallery_width is None:
            self._gallery_width = max(1, self.viewport().width() - 1)
        return self._gallery_width

    def resizeEvent(self, event):
        super().resizeEvent(event)
        timer = getattr(self, "_gallery_resize_timer", None)
        if timer is not None and self.display_mode == "GRID":
            width = max(1, self.viewport().width() - 1)
            if self._gallery_width is None:
                self._gallery_width = width
            elif width != self._gallery_width:
                timer.start()
            else:
                timer.stop()

    def _commit_gallery_resize(self):
        if self.display_mode != "GRID":
            return
        width = max(1, self.viewport().width() - 1)
        if width == self._gallery_width:
            return
        self._gallery_width = width
        self.doItemsLayout()
        self.viewport().update()

    def _gallery_rows_changing(self, parent, first, last):
        self.gallery_rows.invalidate(first)

    def _gallery_data_changed(self, first, last, roles):
        if self.display_mode == "GRID" and self.gallery_rows.changed(first.row(), last.row()):
            self.scheduleDelayedItemsLayout()

    def _remember_selection(self, selected: QItemSelection, deselected: QItemSelection):
        if self._restoring_selection:
            return
        model = self.model()
        for index in deselected.indexes():
            record = model.get(index)
            if record is not None:
                self._selected_asset_ids.discard(record.asset.asset_id)
        for index in selected.indexes():
            record = model.get(index)
            if record is not None:
                self._selected_asset_ids.add(record.asset.asset_id)

    def _begin_selection_reset(self):
        self._restoring_selection = True
        self._reset_anchor = self.currentIndex().data(Qt.ItemDataRole.UserRole)

    def _restore_selection(self):
        model = self.model()
        # Hidden selections survive filtering. Removed assets do not survive a source change.
        self._selected_asset_ids.intersection_update(model.asset_ids())
        selection = QItemSelection()
        if self._selected_asset_ids:
            for row, record_index in enumerate(model.visible):
                if model.analyses[record_index].asset.asset_id in self._selected_asset_ids:
                    index = model.index(row, 0)
                    selection.select(index, index)
            self.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.Select)
        anchor = model.visible_index(self._reset_anchor)
        if anchor.isValid():
            self.selectionModel().setCurrentIndex(anchor, QItemSelectionModel.SelectionFlag.NoUpdate)
        self._restoring_selection = False

    def set_display_mode(self, mode: str):
        """Three native QListView layouts share one virtual model."""
        if mode not in ("GRID", "LARGE", "LIST"):
            raise ValueError("INVALID_VIEW_MODE")
        self._gallery_resize_timer.stop()
        self.display_mode = mode
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn if mode == "GRID" else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setResizeMode(QListView.ResizeMode.Fixed if mode == "GRID" else QListView.ResizeMode.Adjust)
        self._gallery_width = None
        self.setUniformItemSizes(mode != "GRID")
        self.setSpacing(0 if mode == "GRID" else 4)
        if mode == "LIST":
            self.setViewMode(QListView.ViewMode.ListMode)
            self.setFlow(QListView.Flow.TopToBottom)
            self.setWrapping(False)
            self.card_delegate.set_card_size(720, 70)
            self.setGridSize(QSize())
        else:
            self.setViewMode(QListView.ViewMode.IconMode)
            self.setFlow(QListView.Flow.LeftToRight)
            self.setWrapping(True)
            width, height = (308, 345) if mode == "LARGE" else (194, 231)
            self.card_delegate.set_card_size(width, height)
            self.setGridSize(QSize() if self.display_mode == "GRID" else QSize(width, self.card_delegate.card_height))
        self.doItemsLayout()
        self.viewport().update()

        self.displayModeChanged.emit(mode)

    def clearSelection(self):
        self._selected_asset_ids.clear()
        super().clearSelection()

    def set_show_results(self, shown: bool):
        """Toggle presentation without resetting the model or requesting source pixels."""
        shown = bool(shown)
        if self.show_results != shown:
            self.show_results = shown
            self.viewport().update()

    def set_thumbnail_size(self, width: int):
        if self.display_mode == "LIST":
            return
        width = max(130, min(420, int(width)))
        height = round(width * 1.18)
        self._gallery_resize_timer.stop()
        if self.display_mode == "GRID":
            self._gallery_width = max(1, self.viewport().width() - 1)
        self.card_delegate.set_card_size(width, height)
        self.setGridSize(QSize() if self.display_mode == "GRID" else QSize(width, self.card_delegate.card_height))
        self.doItemsLayout()
        self.viewport().update()

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()
        if key == Qt.Key.Key_Menu or (
            key == Qt.Key.Key_F10 and modifiers == Qt.KeyboardModifier.ShiftModifier
        ):
            if self._show_card_keyboard_menu():
                event.accept()
                return
        if modifiers in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
            record = self.model().get(self.currentIndex())
            if key == Qt.Key.Key_Delete:
                if (self.keep_only_keyboard and record is not None and not event.isAutoRepeat()
                        and review_shortcut_allowed(self)):
                    self.rejectOnlyRequested.emit(record.asset.asset_id)
                event.accept()
                return
            if key == Qt.Key.Key_Escape:
                self.clearSelection()
                event.accept()
                return
            if record is not None and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                if not event.isAutoRepeat():
                    signal = self.openRequested
                    if key == Qt.Key.Key_Space:
                        signal = self.keepOnlyRequested if self.keep_only_keyboard else self.keepRequested
                        if modifiers != Qt.KeyboardModifier.NoModifier or not review_shortcut_allowed(self):
                            event.accept()
                            return
                    signal.emit(record.asset.asset_id)
                event.accept()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        if event.reason() == QContextMenuEvent.Reason.Mouse:
            target = self.indexAt(event.pos())
            if target.isValid():
                self.selectionModel().setCurrentIndex(target, QItemSelectionModel.SelectionFlag.NoUpdate)
        if self._show_card_keyboard_menu():
            event.accept()
            return
        super().contextMenuEvent(event)

    def _show_card_keyboard_menu(self) -> bool:
        index = self.currentIndex()
        record = self.model().get(index)
        if record is None:
            return False
        menu = self.findChild(QMenu, "photoKeyboardMenu")
        if menu is None:
            menu = QMenu("Thao tác với ảnh", self)
            menu.setObjectName("photoKeyboardMenu")
        elif menu.isVisible():
            return True
        else:
            menu.clear()

        asset_id = record.asset.asset_id
        menu.addAction("Mở ảnh").triggered.connect(lambda: self.openRequested.emit(asset_id))
        pending = record.status == "PENDING" and record.decision.override is None
        keep_label = "Bỏ ảnh" if displayed_outcome(record) is True else "Giữ ảnh"
        menu.addAction(keep_label).triggered.connect(lambda: self.keepRequested.emit(asset_id))
        if pending:
            menu.addAction("Bỏ ảnh chưa phân tích").triggered.connect(
                lambda: self.manualDecisionRequested.emit(asset_id, False)
            )
        group_id = record.decision.group_id
        if group_id is not None:
            menu.addAction("Xem nhóm trùng").triggered.connect(
                lambda: self.groupRequested.emit(asset_id if record.quality_evidence.get("burst_v3") else group_id)
            )
        if self.model()._has_links:
            peers, related = review_order(self.model().analyses, lambda row: row is record)
            for peer in peers:
                if peer.asset.asset_id in related:
                    name = peer.quality_evidence.get("burst_v3", {}).get("display_name") or str(peer.asset.path)
                    menu.addAction("So với " + name).triggered.connect(
                        lambda _checked=False, key=peer.asset.asset_id: self.openRequested.emit(key))
        for badge in issue_badges(self.model().signs(record)):
            menu.addAction("Xem bằng chứng " + badge.label).triggered.connect(
                lambda _checked=False, code=badge.code: self.issueRequested.emit(asset_id, code)
            )
        menu.popup(self.viewport().mapToGlobal(self.visualRect(index).center()))
        return True

    def _double_click(self, index):
        record = self.model().get(index)
        if record is not None:
            self.openRequested.emit(record.asset.asset_id)

    def _issue_at(self, index: QModelIndex, pos) -> str | None:
        """Hit-test the same badge boxes drawn by the delegate."""
        record = self.model().get(index)
        if record is None:
            return None
        badge = self.card_delegate.badge_at(self.visualRect(index), self.model().signs(record), pos)
        return badge.code if badge is not None else None

    def _hit_card_action(self, index: QModelIndex, pos) -> str | None:
        """Keep click geometry in sync with the delegate; no invisible controls."""
        record = self.model().get(index)
        if record is None:
            return None
        controls = self.card_delegate.card_action_rects(self.visualRect(index))
        if controls["select"].contains(pos):
            return "select"
        if controls["expand"].contains(pos):
            return "expand"
        if record.decision.group_id and relation_label(record):
            zone = controls["group"] if self.display_mode == "LIST" else self.card_delegate.scene_caption_rect(self.visualRect(index))
            if zone.contains(pos):
                return "group"
        if (self.show_results and record.decision.group_id is not None and not relation_label(record) and
                record.decision.machine_rank is not None and
                (controls["group"] if self.display_mode == "LIST" else
                 self.card_delegate.status_rect(self.visualRect(index),
                     ("Máy chọn" if displayed_outcome(record) is True else "Nhóm") +
                     f" #{record.decision.machine_rank}")).contains(pos)):
            return "group"
        if controls["keep"].contains(pos):
            return "keep"
        issue = self._issue_at(index,pos)
        if issue is not None:
            return "issue:"+issue
        return None

    def _set_hover_position(self, point):
        index = self.indexAt(point) if point is not None else QModelIndex()
        row = index.row() if index.isValid() else None
        if row != self._hover_row:
            self._hover_row = row
            self.viewport().update()

    def eventFilter(self, watched, event):
        if watched is self.viewport():
            if event.type() == QEvent.Type.MouseMove:
                self._set_hover_position(event.position().toPoint())
            elif event.type() == QEvent.Type.Leave:
                self._set_hover_position(None)
        return super().eventFilter(watched,event)

    def mouseMoveEvent(self, event):
        self._set_hover_position(event.position().toPoint())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._set_hover_position(None)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        self._pressed_action = None
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.indexAt(event.position().toPoint())
            action = self._hit_card_action(index, event.position().toPoint())
            if action:
                record = self.model().get(index)
                self._pressed_action = (
                    action, record.asset.asset_id, record.asset.asset_id if record.quality_evidence.get("burst_v3") else record.decision.group_id
                )
                if action == "select":
                    self.selectionModel().select(
                        index, QItemSelectionModel.SelectionFlag.Toggle
                    )
                    self.viewport().update(self.visualRect(index))
                event.accept()
                return
        super().mousePressEvent(event)

    def _pending_context_menu(self, point):
        index = self.indexAt(point)
        record = self.model().get(index)
        if record is None or record.status != "PENDING":
            return
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose,True)
        reject = menu.addAction("Bỏ ảnh chưa phân tích")
        reject.triggered.connect(
            lambda _checked=False,asset_id=record.asset.asset_id:
            self.manualDecisionRequested.emit(asset_id,False)
        )
        self._pending_menu = menu
        menu.aboutToHide.connect(lambda: setattr(self,"_pending_menu",None))
        # Do not use QMenu.exec(): a blocking context menu can freeze Qt tests
        # and interfere with queued analysis progress events.
        menu.popup(self.viewport().mapToGlobal(point))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._pending_context_menu(event.position().toPoint())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_action:
            action, asset_id, group_id = self._pressed_action
            self._pressed_action = None
            index = self.indexAt(event.position().toPoint())
            record = self.model().get(index)
            if (record is not None and record.asset.asset_id == asset_id and
                    self._hit_card_action(index,event.position().toPoint()) == action):
                if action == "keep":
                    self.keepRequested.emit(asset_id)
                elif action == "expand":
                    self.openRequested.emit(asset_id)
                elif action == "group" and group_id is not None:
                    self.groupRequested.emit(group_id)
                elif action.startswith("issue:"):
                    self.issueRequested.emit(asset_id,action.split(":",1)[1])
            event.accept()
            return
        super().mouseReleaseEvent(event)
