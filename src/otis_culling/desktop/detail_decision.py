"""A short decision for the current photo and its directly linked comparison."""
from ..core import disposition, policy_disposition, record_outcome
from ..media.face_evidence import FaceRegion, project_roi
from .issue_presentation import dominant_issue, issue_badges


def display_name(record):
    return record.quality_evidence.get("burst_v3", {}).get("display_name") or record.asset.path.name


def _visibility_witness(record, issue, lookup):
    quality = record.quality_evidence
    context = quality.get("subject_context") or {}
    if issue == "FACE_NOT_VISIBLE":
        people = quality.get("unlocated_faces", ())
        selected = context.get("body_ids")
    else:
        people = record.face_evidence.get("face_observations", ())
        selected = context.get("face_ids")
    for person in people:
        if person.get("significance") == "BACKGROUND" or (
                selected is not None and person.get("face_id") not in selected):
            continue
        if issue == "FACE_REGION_UNCERTAIN" and not any(
                region.get("code") == issue for region in person.get("review_regions", ())):
            continue
        peer_id = person.get("comparison_asset_id")
        if peer_id and peer_id != record.asset.asset_id:
            if witness := lookup(peer_id):
                return witness
    return None


def comparison_record(record, lookup, records, focus_issue=None):
    if record.quality_evidence.get("merge_protected"):
        from ..culling.merge_review import merge_partners
        partners = merge_partners(list(records), record)
        if partners:
            return lookup(partners[0].asset.asset_id) or partners[0]
    rel = record.quality_evidence.get("burst_v3", {})
    if rel.get("state") == "PROVISIONAL":
        return None
    delivery=record.quality_evidence.get("delivery_v9",{})
    if not delivery.get("suspended") and delivery.get("replacement_asset_id") and disposition(record)=="reject":
        target=lookup(delivery["replacement_asset_id"])
        if target is not None and disposition(target)=="keep":
            return target
    replacement = rel.get("replacement_asset_id")
    if rel.get("compact_rejected") and replacement:
        target = lookup(replacement)
        if target is not None and disposition(target) == "keep":
            return target
    rep = rel.get("representative_id")
    if rel.get("set_id") and rep and rep != record.asset.asset_id:
        if target := lookup(rep):
            return target
    issue = focus_issue
    if record.quality_evidence.get("policy_result"):
        action, reason = policy_disposition(record.status, record.decision, record.quality_evidence)
        if action == "review":
            issue = issue or reason
            if reason == "SIMILAR_REVIEW" and issue in _EYE | {"SIMILAR_REVIEW"}:
                alternative = record.quality_evidence.get("subject_context", {}).get("eye_alternative") or {}
                peer_id = alternative.get("asset_id")
                if peer_id and peer_id != record.asset.asset_id:
                    return lookup(peer_id)
    if issue in {"FACE_NOT_VISIBLE", "FACE_REGION_UNCERTAIN"}:
        return _visibility_witness(record, issue, lookup)
    current = record.asset.asset_id
    rep = rel.get("representative_id")
    if rep and rep != current:
        if target := lookup(rep):
            return target
    if rep == current and rel.get("set_id"):
        for member in records:
            other = member.quality_evidence.get("burst_v3", {})
            if (member.asset.asset_id != current and other.get("set_id") == rel["set_id"]
                    and other.get("representative_id") == current):
                return member
    if record.quality_evidence.get("merge_protected"):
        for row in records:
            plan = row.quality_evidence.get("merge_plan_v3") or {}
            base = plan.get("base")
            for pair in plan.get("assignments", ()):
                donor = pair.get("donor")
                if base and donor and base != donor and current in (base, donor):
                    if other := lookup(donor if current == base else base):
                        return other
    peer = rel.get("peer_id")
    if peer and peer != current:
        return lookup(peer)
    return None


_EYE = {"EYE_UNCERTAIN", "EYES_CLOSED", "HEAD_DOWN_EYE"}
_QUESTIONS = {
    "EYE_UNCERTAIN": "Biểu cảm và độ mở mắt của chủ thể có phù hợp?",
    "EYES_CLOSED": "Chủ thể có nhắm mắt ngoài ý muốn?",
    "HEAD_DOWN_EYE": "Dáng cúi đầu có thuộc khoảnh khắc cần giữ?",
    "BLUR": "Vùng mặt chủ thể có đủ nét để giao?",
    "BLUR_SUSPECTED_GLOBAL": "Chủ thể có đủ nét để giao?",
    "FACE_NOT_VISIBLE": "Cử chỉ của chủ thể có đủ để giữ khoảnh khắc này?",
    "FACE_REGION_UNCERTAIN": "Mặt chủ thể có bị che mất biểu cảm?",
    "AWAY_FROM_CAMERA": "Hướng nhìn có phù hợp với cảnh chụp?",
    "DARK_IMAGE": "Chủ thể có đủ sáng để giao?",
    "TILT_WARNING": "Góc nghiêng có phù hợp với bố cục?",
    "POSSIBLE_OUTSIDER": "Người tách khỏi nhóm có thuộc cảnh chụp?",
    "EDGE_INTRUDER": "Người hoặc tay lọt mép khung có làm hỏng ảnh?",
    "MOTION_BLUR": "Ảnh có rung / nhòe quá mức để giao?",
    "CAUTIOUS_POSE_REVIEW": "Cùng tư thế với ảnh đã giữ nhưng khác khoảnh khắc. Có giữ thêm tấm này?",
}


def measured_subjects(record, code):
    """Named upright regions behind a decision; old catalogs have no such field."""
    if code not in {"BLUR", "EYES_CLOSED"}:
        return None
    saved = record.quality_evidence.get("policy_result", {}).get("subject_regions")
    if not isinstance(saved, list):
        return None
    faces = record.face_evidence.get("face_observations", ())
    numbers = {f.get("face_id", f"face-{i}"): str(i + 1)
               for i, f in enumerate(faces) if isinstance(f, dict)}
    subjects = []
    for entry in saved:
        if not isinstance(entry, dict) or entry.get("code") != code:
            continue
        identifier = entry.get("face_id")
        if not isinstance(identifier, str):
            continue
        box = FaceRegion(record.asset.asset_id, identifier, entry.get("box"))
        if project_roi(box, display_size=(1, 1)) is not None:
            subjects.append((numbers.get(identifier), box))
    return subjects


def detail_summary(record, peer):
    if record.status == "PENDING":
        return {None: "Đang chờ phân tích.", True: "Giữ theo lựa chọn của bạn.",
                False: "Bỏ theo lựa chọn của bạn."}[record.decision.override]
    quality = record.quality_evidence
    rel = quality.get("burst_v3", {})
    if quality.get("policy_result"):
        action, reason = policy_disposition(record.status, record.decision, quality)
    else:
        action = disposition(record)
        reason = dominant_issue(record.decision.issues)
    if action == "source":
        return "Vấn đề nguồn · Kiểm tra các tệp trùng tên."
    if record.status not in ("OK", "PENDING"):
        return {"UNREADABLE": "Không đọc được tệp nguồn.", "UNSUPPORTED": "Định dạng chưa được hỗ trợ."}.get(
            record.status, "Chưa có kết quả phân tích.")
    if action == "technical":
        return "Chưa đủ phép đo · Phân tích lại nguồn."
    from ..core import visible_override
    if visible_override(record) is not None:
        return "Giữ theo lựa chọn của bạn." if record.decision.override else "Bỏ theo lựa chọn của bạn."
    if quality.get("merge_protected"):
        return "Giữ làm nguồn ghép ảnh."
    if action == "review":
        question = _QUESTIONS.get(reason)
        alternative = quality.get("subject_context", {}).get("eye_alternative") or {}
        if reason == "SIMILAR_REVIEW" and peer and peer.asset.asset_id == alternative.get("asset_id"):
            question = alternative.get("prompt")
        if not question:
            question = ("Hai tấm có biểu cảm hoặc cử chỉ nào cần giữ riêng?" if peer else
                        "Bạn có muốn giữ khoảnh khắc này?")
        return "Cần duyệt · " + question
    if action == "reject":
        if reason == "KEEP_BUDGET_RESERVE":
            new = (quality.get("keep_budget_v6") or quality.get("keep_budget_v5") or quality.get("keep_budget_v3")
                   or quality.get("keep_budget_v2") or {})
            # v11.16 PD-09: pose pass reason.
            if new.get("cause") == "POSE" and new.get("anchor_name"):
                return f"Dự phòng · Cùng tư thế, cùng khung hình với {new['anchor_name']}. Bấm Giữ để đưa về Đạt."
            # v11.15 PD-08: series pass reasons.
            if new.get("cause") == "MOMENT" and new.get("anchor_name"):
                return f"Dự phòng · Cùng khoảnh khắc với {new['anchor_name']}. Bấm Giữ để đưa về Đạt."
            if new.get("cause") == "SERIES" and new.get("anchor_name"):
                return (f"Dự phòng · Cùng người, cùng cảnh với {new['anchor_name']}; series này đã đủ ảnh. "
                        "Bấm Giữ để đưa về Đạt.")
            if new.get("cause") == "SESSION" and new.get("anchor_name"):
                return (f"Dự phòng · Cùng phiên chụp với {new['anchor_name']}, cảnh này đã đủ ảnh. "
                        "Bấm Giữ để đưa về Đạt.")
            if new.get("cause") == "SIMILAR" and new.get("anchor_name"):
                return f"Dự phòng · Trùng với {new['anchor_name']}. Bấm Giữ để đưa về Đạt."
            if new.get("cause") == "FIT":   # v11.19 T1
                return "Dự phòng · Bớt cho đúng số ảnh Đạt mục tiêu. Bấm Giữ để đưa về Đạt."
            if new.get("cause") == "CEILING":
                return "Dự phòng · Cắt theo trần đầu ra (đoạn nhiều ảnh Đạt). Bấm Giữ để đưa về Đạt."
            marker = quality.get("keep_budget_v1", {})
            kept = marker.get("anchor_name")
            return "Dự phòng · Dư so với ngân sách giữ ảnh." + (f" Đã giữ {kept}." if kept else "") + " Bấm Giữ để đưa về Đạt."
        if reason in {"SMALL_POSE_VARIANT","CONTEXT_CAP","DELIVERY_BUDGET","SHOOT_CONTEXT_REDUNDANT"}:
            from .issue_presentation import DELIVERY_LABELS
            return "Bỏ · " + DELIVERY_LABELS[reason] + ". Đã giữ " + quality.get("delivery_v9",{}).get("replacement_name","")
        delivery=quality.get("delivery_v9",{})
        if reason in {"CONFIRMED_DUPLICATE","SAME_MOMENT"} and not delivery.get("suspended") and delivery.get("legacy_representative_id"):
            return "Bỏ ảnh dư · Đã giữ " + delivery.get("replacement_name","")
        if reason == "COMPACT_SHOOT":
            return "Bỏ · Thu gọn cùng lượt chụp. Đã giữ " + rel.get("replacement_name","")
        kept_peer = (rel.get("state") in ("CONFIRMED", "MOMENT") and peer is not None
                     and peer.asset.asset_id == rel.get("representative_id") and record_outcome(peer) is True)
        if reason in {"BLUR", "EYES_CLOSED"}:
            numbers = [n for n, _ in measured_subjects(record, reason) or () if n]
            subject = "người " + ", ".join(numbers) if numbers else "chủ thể"
            return ("Bỏ · Mặt " + subject + " bị mờ." if reason == "BLUR"
                    else "Bỏ · " + subject.capitalize() + " nhắm mắt.") + (" Đã giữ " + display_name(peer) if kept_peer else "")
        if kept_peer:
            return "Bỏ ảnh dư · Đã giữ " + display_name(peer)
        labels = issue_badges({reason}) if reason and reason in record.decision.issues else ()
        return "Bỏ · " + labels[0].label if labels else "Bỏ theo kết quả lọc."
    if reason == "COORDINATED_POSE":
        return "Giữ động tác đồng loạt của nhóm."
    if rel.get("state") == "VARIANT":
        from ..culling.scenes import relation_label
        return "Giữ lại · " + relation_label(record)
    if (rel.get("state") in ("CONFIRMED", "MOMENT")
            and rel.get("representative_id") == record.asset.asset_id):
        return "Giữ làm ảnh đại diện."
    if reason == "NO_CONFIRMED_DEFECT":
        from ..diagnostics.delivery_patch import keep_explanation
        return "Giữ lại · " + keep_explanation(quality.get("policy_result",{}))
    if reason in _EYE:
        return "Giữ lại · Gu lọc cho phép biểu cảm mắt này."
    return "Giữ lại theo gu lọc."


def review_shortcut_allowed(widget):
    """Limit photo decisions to the current review surface and non-editing focus."""
    from PySide6.QtWidgets import (
        QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QPlainTextEdit, QTextEdit,
    )

    if not widget.isEnabled() or not widget.window().isActiveWindow() or QApplication.activePopupWidget():
        return False
    modal = QApplication.activeModalWidget()
    if modal is not None and modal is not widget.window():
        return False
    focus = QApplication.focusWidget()
    while focus is not None and focus is not widget:
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox)):
            return False
        focus = focus.parentWidget()
    return focus is widget


def bind_review_shortcuts(widget, choose):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence, QShortcut

    for key, keep in ((Qt.Key.Key_Space, True), (Qt.Key.Key_Delete, False),
                      (Qt.KeyboardModifier.KeypadModifier | Qt.Key.Key_Delete, False)):
        shortcut = QShortcut(QKeySequence(key), widget)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.setAutoRepeat(False)
        shortcut.activated.connect(lambda value=keep: choose(value) if review_shortcut_allowed(widget) else None)
