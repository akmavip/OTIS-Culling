"""V9_AB_PATCH: display-only reasons and safe per-session checkpoint paths."""
from pathlib import Path
import re

_LABELS = {
    "EYE_UNCERTAIN":"mắt chưa chắc chắn", "FACE_REGION_UNCERTAIN":"vùng mặt chưa chắc chắn",
    "POSSIBLE_OUTSIDER":"người ngoài nhóm chưa xác nhận", "EDGE_INTRUDER":"người ở mép chưa xác nhận",
    "SIMILAR_REVIEW":"ảnh tương tự chưa đủ bằng chứng", "AWAY_FROM_CAMERA":"không nhìn máy",
    "BLUR":"độ nét", "EYES_CLOSED":"nhắm mắt", "MOTION_BLUR":"nhòe chuyển động",
    "HEAD_DOWN_EYE":"cúi đầu", "FACE_NOT_VISIBLE":"mặt bị che",
}

def keep_explanation(policy):
    reasons=[]
    for rule in policy.get("rules", ()):
        if not rule.get("enabled",True) or rule.get("action")!="keep":
            continue
        label=_LABELS.get(rule.get("code"))
        if label and (not rule.get("sufficient",True) or not rule.get("applies",True)):
            reasons.append(label + (" (không áp dụng cho bối cảnh)" if not rule.get("applies",True) else ""))
    return "Chưa đủ bằng chứng loại ảnh: " + "; ".join(dict.fromkeys(reasons)) if reasons else "Chưa đủ bằng chứng xác nhận lỗi; không đồng nghĩa ảnh hoàn hảo."

def fresh_cache_path(root, token=None):
    if token is None:
        return Path(root)/"analysis-checkpoints.db"
    if not isinstance(token,str) or re.fullmatch(r"[0-9a-f]{32}",token) is None:
        raise ValueError("INVALID_FRESH_CACHE_TOKEN")
    return Path(root)/("analysis-fresh-"+token+".db")

def delivery_status(records):
    summary=next((r.quality_evidence.get("delivery_summary_v9") for r in records
                  if r.quality_evidence.get("delivery_summary_v9")),None)
    if not summary:
        return ""
    contexts=summary.get("selected_contexts")
    if contexts is None:
        return "Phase 2: đã chạy (phiên cũ)"
    prefix = {2:"R2",3:"R3",4:"V10"}.get(summary.get("selector_version"),"Phase 2")
    drops=summary.get("active_drops",summary.get("automatic_drops",0))
    return f"{prefix}: {contexts} cụm xét chọn, giảm {drops} ảnh"

def fresh_run_active(window):
    worker=getattr(window,"_analysis_worker",None)
    return bool(getattr(worker,"fresh_cache_token",None)
                and getattr(worker,"run_generation",None)==getattr(window,"_live_generation",None)
                and getattr(window,"_live_run_id",None)
                and getattr(window,"_active_catalog_run_id",None) is None
                and not getattr(window,"analysis_finished",False))

def saved_fresh_token(records):
    tokens=set()
    for r in records:
        token=r.quality_evidence.get("fresh_cache_token_v9")
        if token is not None:
            fresh_cache_path(Path("."),token)
        tokens.add(token)
    if not tokens or tokens=={None}:
        return None
    if len(tokens)!=1 or None in tokens:
        raise ValueError("INCONSISTENT_FRESH_CACHE_TOKEN")
    token=tokens.pop()
    fresh_cache_path(Path("."),token)
    return token
