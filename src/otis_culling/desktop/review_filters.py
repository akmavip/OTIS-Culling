"""Counts and predicates for the same collection of gallery records."""
from collections import Counter
from typing import NamedTuple

from ..core import disposition, policy_disposition, record_outcome
from .issue_presentation import ISSUE_MEANINGS, _LABEL, dominant_issue

VARIANT_KEY = "tag/VARIANT"
# v11.18 PD-02: variants are shown by default again (v11.2 had hidden them).
DEFAULT_KEEP_EXCLUSIONS = frozenset()


def reset_keep_exclusions(current, *, preserve_variant=False):
    """Reset the mask for a new display session or for a changed snapshot.

    ``preserve_variant`` keeps the photographer's own variant choice.
    """
    if preserve_variant:
        return frozenset({VARIANT_KEY}).intersection(current)
    return DEFAULT_KEEP_EXCLUSIONS


LABELS = {
    **_LABEL,
    "MANUAL_KEEP": "Giữ theo lựa chọn đã lưu", "MANUAL_REJECT": "Bỏ theo lựa chọn đã lưu",
    "REPRESENTATIVE": "Đại diện nhóm", "REPRESENTATIVE_MOMENT": "Đại diện nhóm",
    "MERGE_PROTECTED": "Nguồn ghép", "MERGE_SOURCE": "Nguồn ghép",
    "VARIANT": "Biến thể khác", "COORDINATED_POSE": "Động tác đồng loạt",
    "NO_ISSUE": "Ảnh đơn đạt", "NO_CONFIRMED_DEFECT": "Ảnh đơn đạt",
    "KEEP_BUDGET_RESERVE": "Dự phòng · vượt ngân sách giữ ảnh",
    "CAUTIOUS_POSE_REVIEW": "Cùng tư thế, khác khoảnh khắc · Thận trọng",
    "SHARP_SUBJECT": "Mặt chủ thể đủ nét", "OPEN_EYES": "Chủ thể mở mắt",
    "REVIEW_PAIR": "Cần chọn 1 trong nhóm", "SIMILAR_REVIEW": "Cần chọn 1 trong nhóm",
    "CONFIRMED_DUPLICATE": "Trùng",
    "COMPACT_SHOOT": "Thu gọn lượt chụp",
    "PENDING": "Chờ phân tích", "UNSUPPORTED": "Định dạng chưa hỗ trợ",
    "STALE_SOURCE": "Nguồn đã đổi", "STALE_MEASUREMENTS": "Cần cập nhật phép đo",
    "KEPT": "Đạt", "REJECTED": "Bỏ", "UNDECIDED": "Chưa quyết định",
    "SUSPECT_REJECT": "App tự bỏ vì nghi lỗi mắt", "SUSPECT_REVIEW": "Nghi lỗi · cần xem",
    "SUSPECT_OUTSIDE_QUOTA": "Nghi ngờ ngoài hạn mức", "POSED_CLOSED_EYES": "Nhắm mắt tạo dáng",
}
MEANINGS = {
    **ISSUE_MEANINGS,
    "TABLE_TOAST_UNCERTAIN": "Ảnh mời bàn được giữ, nhưng chưa xác minh được đôi chính hoặc chất lượng vùng mặt.",
    "COMPACT_SHOOT": "Đã giữ ảnh thay thế trong cùng lượt chụp được xác minh.",
    "KEEP_BUDGET_RESERVE": "Ảnh đạt nhưng trùng với một ảnh đã giữ, hoặc đã đủ ảnh cho phiên chụp, hoặc bị cắt theo trần đầu ra. Bấm Giữ để đưa về Đạt.",
    "CAUTIOUS_POSE_REVIEW": "Thận trọng: ảnh cùng tư thế nhưng khác khoảnh khắc với ảnh đã giữ; bạn chọn giữ hay bỏ.",
    "SHARP_SUBJECT": "Độ nét các vùng mặt chủ thể đã đo đều đạt ngưỡng của phiên.",
    "OPEN_EYES": "Các chủ thể được xét đều có phép đo mặt hợp lệ và tín hiệu mắt mở.",
    "MANUAL_KEEP": "Có lựa chọn Giữ đã lưu cho tấm này.",
    "MANUAL_REJECT": "Có lựa chọn Bỏ đã lưu cho tấm này.",
    "REPRESENTATIVE": "Tấm đang giữ để đại diện cho các ảnh có thể thay thế được.",
    "LESS_REVIEW_BEST_AVAILABLE": "Ảnh đại diện do Ít duyệt chọn. Xem các dấu hiệu của ảnh trước khi giao.",
    "VARIANT": "Máy ghi nhận khác biệt về dáng, cử chỉ, nét mặt hoặc bố cục.",
    "REVIEW_PAIR": "Cần so trực tiếp hai tấm trước khi chọn một tấm thay cho tấm kia.",
    "DUPLICATE": "Ảnh dư: đã giữ một tấm khác cùng khoảnh khắc.",
    "SUSPECT_REJECT": "Nhiều số đo cùng cho thấy lỗi mắt nên app tự bỏ. Bạn vẫn đổi lại được.",
    "SUSPECT_REVIEW": "Có dấu hiệu lỗi nhưng chưa chắc; nằm trong hạn mức Duyệt.",
    "SUSPECT_OUTSIDE_QUOTA": "Có dấu hiệu lỗi nhẹ nhưng vượt hạn mức Duyệt nên vẫn để ở Đạt.",
    "SIMILAR_REVIEW": "Hai tấm gần giống nhau; chọn giữ một tấm.",
    "MERGE_SOURCE": "Cặp ảnh dùng để ghép mặt; giữ cả hai hoặc bỏ cả hai.",
    "POSED_CLOSED_EYES": "Nhắm mắt có chủ đích (tạo dáng, hôn, cả loạt đều nhắm).",
    "COORDINATED_POSE": "Cả nhóm cùng làm một động tác.",
}
DISPLAY_GROUPS = {
    "Bỏ": ("EYES_CLOSED", "BLUR", "DARK_IMAGE", "DUPLICATE", "SUSPECT_REJECT", "TURNED_AWAY", "UNREADABLE", "RAW_UNSUPPORTED"),
    "Cảnh báo": ("TABLE_TOAST_UNCERTAIN", "SIMILAR_REVIEW", "SUSPECT_REVIEW", "POSSIBLE_OUTSIDER", "FACE_REGION_UNCERTAIN",
                 "HEAD_DOWN_EYE", "AWAY_FROM_CAMERA", "SUSPECT_OUTSIDE_QUOTA", "FACE_CHECK_UNAVAILABLE", "PAIR_CONFLICT"),
    "Quan hệ nhóm": ("REPRESENTATIVE", "VARIANT", "COORDINATED_POSE", "MERGE_SOURCE", "POSED_CLOSED_EYES"),
    "Lựa chọn của bạn": ("MANUAL_KEEP", "MANUAL_REJECT"),
}
POSITIVE = {"REPRESENTATIVE", "MERGE_PROTECTED", "VARIANT", "COORDINATED_POSE", "OPEN_EYES",
            "NO_ISSUE", "NO_CONFIRMED_DEFECT", "MANUAL_KEEP", "KEPT", "SHARP_SUBJECT",
            "LESS_REVIEW_BEST_AVAILABLE", "TABLE_TOAST_KEEP"}
HIDDEN_CODES = frozenset({"NO_ISSUE", "NO_CONFIRMED_DEFECT", "SHARP_SUBJECT", "OPEN_EYES", "KEPT",
                          "REJECTED", "UNDECIDED", "FACE_NOT_VISIBLE", "EYE_UNCERTAIN", "TILT_WARNING"})
SIGN_ALIASES = {"SHOOT_CONTEXT_REDUNDANT":"COMPACT_SHOOT", "SMALL_POSE_VARIANT":"COMPACT_SHOOT", "CONTEXT_CAP":"COMPACT_SHOOT", "DELIVERY_BUDGET":"COMPACT_SHOOT",
                "BLUR_SUSPECTED_GLOBAL": "BLUR", "MOTION_BLUR": "BLUR", "SAME_MOMENT": "DUPLICATE",
                "CONFIRMED_DUPLICATE": "DUPLICATE", "REVIEW_PAIR": "SIMILAR_REVIEW",
                "EDGE_INTRUDER": "POSSIBLE_OUTSIDER", "REPRESENTATIVE_MOMENT": "REPRESENTATIVE",
                "NO_CONFIRMED_DEFECT": "NO_ISSUE", "MERGE_PROTECTED": "MERGE_SOURCE"}


def canonical(code):
    return SIGN_ALIASES.get(code, code)


def primary_reason(record):
    q, d = record.quality_evidence, record.decision
    if q.get("policy_result"):
        action, reason = policy_disposition(record.status, d, q)
        if reason == "MANUAL":
            return "MANUAL_KEEP" if action == "keep" else "MANUAL_REJECT"
        if action == "keep" and reason in {"CONFIRMED_DUPLICATE", "REPRESENTATIVE_MOMENT"} and (
                q.get("burst_v3", {}).get("representative_id") == record.asset.asset_id):
            return "REPRESENTATIVE"
        return reason
    if d.override is not None:
        return "MANUAL_KEEP" if d.override else "MANUAL_REJECT"
    if record.status != "OK":
        return record.status
    outcome = record_outcome(record)
    if outcome is True:
        return "KEPT" if d.issues else "NO_ISSUE"
    return dominant_issue(d.issues) or ("REJECTED" if outcome is False else "UNDECIDED")


def tags(record, *, reason=None):
    codes = set(record.decision.issues)
    if record.workflow_version != 3 and not record.quality_evidence.get("burst_v3"):
        return {canonical(c) for c in codes} - HIDDEN_CODES
    codes.add(reason if reason is not None else primary_reason(record))
    rel = record.quality_evidence.get("burst_v3", {})
    if rel.get("state") == "VARIANT":
        codes.add("VARIANT")
    elif rel.get("state") == "REVIEW":
        codes.add("REVIEW_PAIR")
    if rel.get("representative_id") == record.asset.asset_id and record_outcome(record) is True:
        codes.add("REPRESENTATIVE")
    if record.status == "OK" and not record.quality_evidence.get("source_requires_reanalysis") and (
            "METRICS_CACHE_STALE_REANALYZE" not in record.diagnostics):
        codes.update(record.quality_evidence.get("policy_result", {}).get("positive_signs", ()))
        chosen = set(record.quality_evidence.get("subject_context", {}).get("face_ids", ()))
        faces = [f for f in record.face_evidence.get("face_observations", ()) if f.get("face_id") in chosen]
        if chosen and {f["face_id"] for f in faces} == chosen and all(
                f.get("validity") == "VALID" and f.get("eye_status") == "OPEN" for f in faces):
            codes.add("OPEN_EYES")
    if record.quality_evidence.get("merge_protected"):
        codes.add("MERGE_SOURCE")
    if "table_toast" in record.quality_evidence and record_outcome(record) is True:
        from ..culling.table_toast import TABLE_TOAST_UNCERTAIN, enabled_for_profile, toast_lead_state

        profile = record.quality_evidence.get("policy_result", {}).get("profile", {})
        if enabled_for_profile(profile) and toast_lead_state(record.quality_evidence) == "uncertain":
            codes.add(TABLE_TOAST_UNCERTAIN)
    return {canonical(c) for c in codes} - HIDDEN_CODES


HIDDEN_GALLERY_SIGNS = {"SHARP_SUBJECT", "OPEN_EYES", "REPRESENTATIVE"}


def gallery_tags(record):
    if record.workflow_version != 3 and not record.quality_evidence.get("burst_v3"):
        return tags(record) - HIDDEN_GALLERY_SIGNS
    if disposition(record) == "keep":
        return set()
    reason = canonical(primary_reason(record))
    return set() if reason in HIDDEN_CODES else {reason}


def matches(record, key):
    if key == "DUPLICATE" and record.quality_evidence.get("burst_v3", {}).get("set_id"):
        return True
    if key.startswith("why/"):
        return canonical(primary_reason(record)) == key[4:]
    if key.startswith("tag/"):
        return key[4:] in tags(record)
    return record.decision.matches_review_issue(key)


def breakdown(records):
    reasons, signs = Counter(), Counter()
    for record in records:
        reasons[canonical(primary_reason(record))] += 1
        signs.update(tags(record))
    return reasons, signs


QUICK_FILTERS = {
    "KEEP": ("VARIANT", "MANUAL_KEEP"),
    "REVIEW": ("SUSPECT_REVIEW", "SIMILAR_REVIEW"),
    "REJECT": ("DUPLICATE", "COMPACT_SHOOT", "MANUAL_REJECT"),
    "RESERVE": (),          # v11.8 keep budget "Dự phòng"
}
OVERVIEW_FILTERS = ("BLUR", "EYES_CLOSED", "DUPLICATE")


class IndexedPhoto(NamedTuple):
    category: str
    keys: frozenset[str]
    signs: frozenset[str]


def indexed_photo(record):
    """Shared membership for gallery counts, exclusion and COPY selection."""
    category = {"keep": "KEEP", "review": "REVIEW", "reject": "REJECT"}.get(disposition(record), "")
    reason = canonical(primary_reason(record))
    if category == "REJECT" and reason == "KEEP_BUDGET_RESERVE":
        category = "RESERVE"
    signs = tags(record, reason=reason) - HIDDEN_GALLERY_SIGNS
    keys = {"ANY", "why/" + reason, *(canonical(c) for c in record.decision.issues)}
    keys.update("tag/" + code for code in signs)
    # The aggregate variant filter also includes scene pairs needing comparison.
    # Only membership changes: signs are used by the actual photo/card badges.
    if record.quality_evidence.get("burst_v3", {}).get("state") == "REVIEW":
        keys.add("tag/VARIANT")
    keys.update(key for key in OVERVIEW_FILTERS if matches(record, key))
    return IndexedPhoto(category, frozenset(keys), frozenset(signs))


def eligible_keep_ids(index, excluded_keys):
    excluded = frozenset(excluded_keys) - {"ANY"}
    return frozenset(asset_id for asset_id, entry in index.photos.items()
                     if entry.category == "KEEP" and entry.keys.isdisjoint(excluded))


def select_export_records(records, *, keep, excluded_keys=(), expected_keep_ids=None):
    """Never use gallery visibility or modify a persisted decision."""
    selected = [r for r in records if record_outcome(r) is keep]
    excluded = frozenset(excluded_keys) - {"ANY"}
    if keep is not True or not excluded:
        if keep is True and expected_keep_ids is not None and (
                frozenset(r.asset.asset_id for r in selected)!=frozenset(expected_keep_ids)):
            raise ValueError("KEEP_SELECTION_CHANGED")
        return selected
    kept = {}
    for row in selected:
        entry = indexed_photo(row)
        if entry.category == "KEEP" and entry.keys.isdisjoint(excluded):
            kept.setdefault(row.asset.asset_id, row)
    if expected_keep_ids is not None and frozenset(kept) != frozenset(expected_keep_ids):
        raise ValueError("Tập ảnh Đạt đã thay đổi. Hãy đóng và mở lại kế hoạch sao chép.")
    return list(kept.values())


class ReviewFilterIndex:
    """Freeze each asset's contribution so in-place edits can subtract its previous counts."""

    def __init__(self):
        self.photos = {}
        self.counts = {category: Counter() for category in ("ALL", *QUICK_FILTERS)}
        self.extra_keys = set()

    def update(self, record):
        entry = indexed_photo(record)
        category, keys, signs = entry
        reason = next(key[4:] for key in keys if key.startswith("why/"))
        asset_id = record.asset.asset_id
        old = self.photos.get(asset_id)
        if entry == old:
            return
        if old:
            self.counts["ALL"].subtract(old.keys)
            if old.category:
                self.counts[old.category].subtract(old.keys)
        self.photos[asset_id] = entry
        self.counts["ALL"].update(keys)
        if category:
            self.counts[category].update(keys)
        if reason not in LABELS:
            self.extra_keys.add("why/" + reason)
        self.extra_keys.update("tag/" + code for code in signs if code not in LABELS)


class UnifiedFilterChoice(NamedTuple):
    key: str
    section: int
    label: str
    count: int
    included: bool


def filter_search_text(value):
    """Match Vietnamese names with or without tone marks, including đ."""
    from unicodedata import normalize, combining
    return "".join(c for c in normalize("NFD", value.casefold().replace("đ", "d"))
                   if not combining(c))


def unified_filter_choices(index, category, excluded_keys=(), selected_key="ANY", query=""):
    """One presentation row per exact key; do not alias different predicates."""
    counts = index.counts[category]
    excluded = frozenset(excluded_keys) - {"ANY"} if category == "KEEP" else frozenset()
    names = {
        "BLUR": (0, "Mờ / rung · nhóm"),
        "EYES_CLOSED": (0, "Mắt · nhóm"),
        "DUPLICATE": (0, "Trùng / cùng khoảnh khắc"),
    }
    for kind, section in (("why", 1), ("tag", 2)):
        for code, label in LABELS.items():
            if code in SIGN_ALIASES or (kind == "tag" and code in HIDDEN_CODES):
                continue
            if code in HIDDEN_GALLERY_SIGNS and (kind == "tag" or code != "REPRESENTATIVE"):
                continue
            if code == "REPRESENTATIVE":
                label = "Chọn từ nhóm trùng"
            names[f"{kind}/{code}"] = (section, label)
    for key in index.extra_keys | excluded | {selected_key}:
        if key not in names and "/" in key:
            kind, code = key.split("/", 1)
            if kind in {"why", "tag"}:
                names[key] = (1 if kind == "why" else 2, LABELS.get(code, code))
    terms = filter_search_text(query).split()
    choices = []
    for key, (section, label) in names.items():
        count = counts[key]
        if count <= 0 and key != selected_key and key not in excluded:
            continue
        # Distinguish exact reasons from similarly named signs and overview groups.
        if section == 1:
            label += " · lý do chính"
        searchable = filter_search_text(f"{label} {key.replace('/', ' ').replace('_', ' ')}")
        if all(term in searchable for term in terms):
            choices.append(UnifiedFilterChoice(key, section, label, count, key not in excluded))
    return tuple(sorted(choices, key=lambda r: (r.section, -r.count, r.label.casefold(), r.key)))


def updated_filter_exclusions(excluded_keys, key, included):
    """An explicit checkbox assignment, not a toggle inferred from stale state."""
    keys = set(excluded_keys) - {"ANY"}
    if key != "ANY":
        if included:
            keys.discard(key)
        else:
            keys.add(key)
    return frozenset(keys)
