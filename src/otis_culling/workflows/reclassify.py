"""CM10: reclassify measured cached inputs without decoding or model reload."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Mapping, Sequence
from ..core import CullingSettings, update_face_check_issue
from ..engine import PhotoAnalysis
from ..sources.fingerprints import FingerprintCancelled
from ..culling.groups import DuplicateService
from ..media.global_blur import GlobalBlurObservation, classify_global_blur
from ..media.pose_warning import classify_tilt
from ..models.face_observations import classify_face_observations

@dataclass(frozen=True)
class EvidenceContext:
    """Expected identity from the current source/model configuration."""
    model_sha256: str | None = None
    preprocess_version: str | None = None
    source_fingerprints: dict | None = None
    source_valid: bool = True
    model_valid: bool = True
    measurement_valid: bool = True

    def model_matches(self, record: PhotoAnalysis) -> bool:
        evidence = record.face_evidence
        return self.model_valid and self.measurement_valid and (
            self.model_sha256 is None or self.model_sha256 == evidence.get("model_sha256")
        ) and (
            self.preprocess_version is None or self.preprocess_version == evidence.get("preprocess_version")
        )

    def source_matches(self, record: PhotoAnalysis) -> bool:
        return self.source_valid and (
            self.source_fingerprints is None or self.source_fingerprints == record.source_fingerprints
        )

    def matches(self, record: PhotoAnalysis) -> bool:
        return self.source_matches(record) and self.model_matches(record)

class CachedReclassifier:
    HARD_ISSUES=frozenset({"BLUR","EYES_CLOSED","UNREADABLE"})
    FACE_ISSUES = frozenset({"BLUR", "EYES_CLOSED", "HEAD_DOWN_EYE", "EYE_UNCERTAIN",
                             "AWAY_FROM_CAMERA", "FACE_REGION_UNCERTAIN", "FACE_NOT_VISIBLE", "POSSIBLE_OUTSIDER"})
    IMAGE_ISSUES = frozenset({"BLUR_SUSPECTED_GLOBAL", "DARK_IMAGE", "MOTION_BLUR"})

    def reclassify(self,cached:Sequence[PhotoAnalysis],settings:CullingSettings,
                   *,contexts:Mapping[str,EvidenceContext]|None=None, should_cancel=None,
                   identity_cache_path=None)->list[PhotoAnalysis]:
        updated=deepcopy(list(cached))
        from ..otis_profiles import delivery_enabled
        for record in updated:
            if should_cancel and should_cancel():
                raise FingerprintCancelled()
            record.workflow_version = settings.workflow_version
            record.quality_evidence.pop("policy_result", None)
            # A new technical decision below supersedes the old pre-group decision.
            record.quality_evidence.pop("burst_v3", None)
            for key in ("delivery_v9", "delivery_roster_v9", "delivery_summary_v9"):
                record.quality_evidence.pop(key, None)
            record.decision.issues.discard("DUPLICATE")
            record.decision.reason_codes=[
                code for code in record.decision.reason_codes
                if not (code in {"GROUP_NOT_SELECTED", "GROUP_WAS_KEPT"} or
                        code.startswith("DUPLICATE_GROUP_") or
                        code.startswith("MACHINE_SELECTED_RANK_"))
            ]
            record.decision.group_id=None
            record.decision.machine_rank=None
            context = (contexts or {}).get(record.asset.asset_id)
            source_changed = context is not None and not context.source_matches(record)
            model_changed = context is not None and not context.model_matches(record)
            # V9_AB_PATCH: a verified saved JPEG may recover missing clock metadata
            # without rerunning any model. Never rewrite source or old raw cache.
            if (delivery_enabled(settings) and context is not None and context.matches(record)
                    and record.asset.capture_clock is None and (record.asset.media_type!="RAW" or (settings.decision_policy or {}).get("delivery_selector_version")==4)):
                from dataclasses import replace
                from ..sources.exif import inspect_jpeg,inspect_raw_capture
                try:
                    fp=record.source_fingerprints[str(record.asset.path)]
                    reader=inspect_raw_capture if record.asset.media_type=="RAW" else inspect_jpeg
                    header=reader(record.asset.path,fp["mtime_ns"]/1e9)
                    from .reclassification_evidence import source_matches_saved
                    if header is not None and header.capture_clock and source_matches_saved(record,should_cancel=should_cancel):
                        updates={"capture_clock":header.capture_clock}
                        if record.asset.media_type=="RAW" and header.width>0 and header.height>0:
                            from ..sources.exif import upright_size
                            width,height=upright_size(header.width,header.height,header.orientation)
                            updates.update(width=width,height=height,source_dimensions_known=True,
                                           captured_at=header.captured_at_utc.timestamp(),
                                           timestamp_confidence=header.timestamp_confidence)
                        record.asset=replace(record.asset,**updates)
                        record.quality_evidence["capture_clock_recovered_v9"]=True
                except (OSError,ValueError,KeyError,SyntaxError):
                    pass
            if source_changed or model_changed:
                record.quality_evidence.get("variant_observation", {}).pop("body_edge_mask", None)
                if context is not None and not context.measurement_valid:
                    from ..domain.evidence_v5 import VERSION

                    for key in ("variant_observation", "subject_quality_raw_v5", "subject_quality_v5",
                                "subject_context", "subject_roles_v5", "edge_regions"):
                        record.quality_evidence.pop(key, None)
                    record.decision.issues.discard("EDGE_INTRUDER")
                    record.quality_evidence["raw_evidence_v5"] = dict(
                        version=VERSION, state="FAILED", measurements={},
                        diagnostics=["METRICS_CACHE_STALE_REANALYZE"],
                    )
                record.decision.issues.difference_update(self.FACE_ISSUES)
                record.eye_status = "UNKNOWN"
                record.face_count = 0
                record.face_regions = []
                record.face_evidence = {}
                if "METRICS_CACHE_STALE_REANALYZE" not in record.diagnostics:
                    record.diagnostics.append("METRICS_CACHE_STALE_REANALYZE")
            elif record.face_evidence.get("schema_version") == "face-observations-v1":
                record.decision.issues.difference_update(self.FACE_ISSUES)
                observations = record.face_evidence["face_observations"]
                if getattr(settings, "workflow_version", 2) < 3:
                    observations = [dict(face) for face in observations]
                classified = classify_face_observations(observations, settings)
                if getattr(settings, "workflow_version", 2) >= 3:
                    record.face_evidence.update(classified)
                record.eye_status = classified["eye_status"]
                record.decision.issues.update(classified["issues"])

            if source_changed:
                record.decision.issues.difference_update(self.IMAGE_ISSUES)
                record.phash = None
                record.color_signature = None
                record.sharpness = None
                record.thumbnail_png = b""
                fresh_token=record.quality_evidence.get("fresh_cache_token_v9")
                record.quality_evidence = {}
                if fresh_token:
                    record.quality_evidence["fresh_cache_token_v9"]=fresh_token
                if settings.decision_policy and settings.workflow_version == 3:
                    record.quality_evidence["source_requires_reanalysis"] = True
            else:
                quality=record.quality_evidence
                if quality.get("global_blur") is not None:
                    measured=GlobalBlurObservation(**quality["global_blur"])
                    classified=classify_global_blur(measured,settings.blur_sensitivity)
                    record.decision.issues.discard("BLUR_SUSPECTED_GLOBAL")
                    if classified.issue_code:
                        record.decision.issues.add(classified.issue_code)
                if quality.get("motion_blur") is not None:
                    from ..media.motion_blur import is_motion_blur
                    record.decision.issues.discard("MOTION_BLUR")
                    if settings.blur_sensitivity and is_motion_blur(quality["motion_blur"]):
                        record.decision.issues.add("MOTION_BLUR")
                if quality.get("exposure") is not None:
                    record.decision.issues.discard("DARK_IMAGE")
                    if (settings.dark_warning_enabled and
                            quality["exposure"].get("low_luma_fraction", 0)>=0.85):
                        record.decision.issues.add("DARK_IMAGE")
            # Frame geometry remains independent of a changed face model.
            record.decision.issues.discard("TILT_WARNING")
            tilt = record.quality_evidence.get("frame_tilt")
            if not source_changed and isinstance(tilt, dict):
                warning = classify_tilt(
                    tilt.get("measured_degrees"),
                    enabled=settings.tilt_enabled,
                    threshold_deg=settings.intentional_tilt_deg,
                )
                if warning.issue_code:
                    record.decision.issues.add(warning.issue_code)
            if settings.blur_sensitivity==0:
                record.decision.issues.difference_update({"BLUR","BLUR_SUSPECTED_GLOBAL","MOTION_BLUR"})
            if settings.eye_sensitivity==0:
                record.decision.issues.difference_update({"EYES_CLOSED","HEAD_DOWN_EYE","EYE_UNCERTAIN"})
                record.eye_status="UNKNOWN"
            if not settings.dark_warning_enabled:
                record.decision.issues.discard("DARK_IMAGE")
            update_face_check_issue(record.decision, record.diagnostics, record.quality_evidence,
                                    settings.workflow_version, settings.eye_sensitivity or settings.blur_sensitivity,
                                    record.face_evidence)
            review_only = bool(record.face_evidence.get("review_only")) or any(
                diagnostic.startswith(("MODEL_REVIEW_ONLY", "MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY",
                                       "OFFICIAL_MODEL_RESEARCH_ONLY"))
                for diagnostic in record.diagnostics
            )
            hard_issues={"UNREADABLE"} if review_only else self.HARD_ISSUES
            record.decision.auto_keep=(
                record.status=="OK" and not bool(
                    hard_issues.intersection(record.decision.issues)))
        from ..models.embeddings import CandidateVerifier
        verifier = (CandidateVerifier.configured(cached_only=True)
                    if any(r.quality_evidence.get("group_embedding") for r in updated) else None)
        from ..otis_profiles import delivery_enabled
        if delivery_enabled(settings):
            import sqlite3
            from pathlib import Path
            from types import SimpleNamespace
            from ..models.face_identity import IdentityRun
            db = None
            try:
                if identity_cache_path is not None and Path(identity_cache_path).is_file():
                    try:
                        db = sqlite3.connect(Path(identity_cache_path).resolve().as_uri()+"?mode=ro",
                                             uri=True, timeout=2)
                    except sqlite3.Error:
                        pass
                # V9_PHASE2: no SFace inference or cache writes while refiltering.
                identity = IdentityRun(SimpleNamespace(connection=db), cached_only=True, should_cancel=should_cancel)
                identity.validated_ids = {r.asset.asset_id for r in updated
                    if (context := (contexts or {}).get(r.asset.asset_id)) is not None and context.matches(r)}
                DuplicateService(verifier, should_cancel=should_cancel, identity_run=identity).apply_groups(updated, settings)
            finally:
                if db is not None:
                    db.close()
        else:
            DuplicateService(verifier, should_cancel=should_cancel).apply_groups(updated, settings)
        return updated
