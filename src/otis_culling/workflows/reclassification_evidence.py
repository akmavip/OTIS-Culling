"""Read-only validation of the source and model inputs behind saved metrics."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..core import CullingSettings
from ..models.pilot_assets import blink_signature as verified_blink_signature
from ..models.manifest import verify_model_manifest
from ..sources.compat import to_legacy_assets
from ..sources.scanner import ScanOptions, SourceScanner
from ..sources.fingerprints import FingerprintCancelled, capture_source_fingerprints
from ..storage.observation_cache import SAVED_MEASUREMENT_SIGNATURE, production_measurement_signature
from .reclassify import EvidenceContext
from .stream_analysis import source_roots


def _verified_signature(path: Path | None) -> tuple[str, str] | None:
    if path is None:
        return None
    authorization = verify_model_manifest(path)
    if not authorization.approved or authorization.manifest is None:
        return None
    manifest = authorization.manifest
    return manifest.sha256.casefold(), manifest.preprocess_version


def _saved_signature(evidence, hash_key, version_key):
    digest, version = evidence.get(hash_key), evidence.get(version_key)
    if isinstance(digest, str) and digest and isinstance(version, str) and version:
        return digest.casefold(), version
    return None


def _model_matches(record, face_signature, blink_signature):
    evidence = record.face_evidence
    observations = evidence.get("face_observations") or ()
    saved_face = _saved_signature(evidence, "model_sha256", "preprocess_version")
    has_face = (
        bool(observations or record.face_regions)
        or record.eye_status in {"OPEN", "CLOSED", "HEAD_DOWN", "NO_FACE"}
        or bool(evidence.get("model_sha256") or evidence.get("preprocess_version"))
    )
    if has_face and (saved_face is None or saved_face != face_signature):
        return False

    saved_blink = _saved_signature(evidence, "blink_model_sha256", "blink_preprocess_version")
    has_blink = (
        bool(evidence.get("blink_model_sha256") or evidence.get("blink_preprocess_version"))
        or any(isinstance(item, dict) and item.get("blink_score") is not None for item in observations)
    )
    return not has_blink or (saved_blink is not None and saved_blink == blink_signature)


@dataclass(frozen=True)
class SourceFamilyScope:
    jpg_folder: Path | None
    raw_folder: Path | None
    mode: str
    recursive: bool

    def matches(self, records, *, cancel) -> bool:
        """Discover current families once for the saved rows being accepted."""
        try:
            roots = source_roots(self.jpg_folder, self.raw_folder, self.mode)
            options = ScanOptions(recursive=self.recursive, exact_case_ids=True)
            report = SourceScanner().scan(roots, options, cancel)
        except (OSError, ValueError):
            return False
        if cancel.is_cancelled():
            raise FingerprintCancelled()
        if any(message.startswith(("SOURCE_SCAN_IO:", "SOURCE_ENTRY_IO:"))
               for message in report.diagnostics):
            return False
        # History can retain older asset IDs across a relink. Exact physical
        # paths identify the primary without folding case-sensitive NTFS names.
        current = {str(asset.path): asset for asset in to_legacy_assets(report, roots)}
        for record in records:
            saved = record.asset
            found = current.get(str(saved.path))
            if (found is None or found.pair_conflict != saved.pair_conflict
                    or set(map(str, found.companions)) != set(map(str, saved.companions))):
                return False
        return True


def source_matches_saved(record, *, should_cancel=None, purpose="verify") -> bool:
    """Verify the saved SHA-256 and metadata for every recorded physical member."""
    paths = (record.asset.path, *record.asset.companions)
    saved = record.source_fingerprints
    if not saved or set(saved) != {str(path) for path in paths}:
        return False
    try:
        current = capture_source_fingerprints(paths, should_cancel=should_cancel, purpose=purpose)
    except OSError:
        # Missing, replaced or reparse source paths need new analysis.
        return False
    return current == saved


def verified_source_preview(record, decode, *, should_cancel=None) -> tuple[bool, bytes | None]:
    """Decode identity-verified source and recheck its full family after decoding.

    The decoder receives the saved primary SHA-256 for its cache key.
    This function performs file IO and belongs on a worker thread.
    """
    if not source_matches_saved(record, should_cancel=should_cancel):
        return False, None
    path = record.asset.path
    original = record.source_fingerprints[str(path)]
    if should_cancel is not None and should_cancel():
        raise FingerprintCancelled()
    png = decode(original["sha256"])
    if not png:
        return True, None
    if not source_matches_saved(record, should_cancel=should_cancel):
        return False, None
    return True, png


def build_reclassification_contexts(
    records, *, face_path: Path | None, blink_path: Path | None = None, should_cancel=None,
) -> dict[str, EvidenceContext]:
    """Hash complete source families and verify manifests without decoding images.

    Run this on a worker. Successful validation does not replace the original
    fingerprints, which remain the source identity of the saved measurements.
    """
    if should_cancel is not None and should_cancel():
        raise FingerprintCancelled()
    face_signature = _verified_signature(face_path)
    blink_signature = verified_blink_signature(blink_path)
    measurement_signature = None
    if (face_signature and blink_signature
            and any(SAVED_MEASUREMENT_SIGNATURE in record.quality_evidence for record in records)):
        from ..models.health import check_model_health

        # Validation hashes installed bytes without loading any native provider.
        health = check_model_health(CullingSettings(workflow_version=3, duplicate_sensitivity=0), probe=False)
        measurement_signature = production_measurement_signature(
            health, face_identity=":".join(face_signature), blink_identity=blink_signature, require_probe=False,
        )
    locator_identity = None
    if any(record.face_evidence.get("locator_sha256") for record in records):
        from ..models.pilot_assets import pilot_path, verified_pilot_file, REFERENCE_FILES
        if verified_pilot_file(pilot_path("yunet"), "yunet"):
            locator_identity = REFERENCE_FILES["yunet"][1]
    from ..models.body_edge_mask import VERSION as BODY_EDGE_MASK_VERSION

    def body_mask(record):
        return record.quality_evidence.get("variant_observation", {}).get("body_edge_mask")

    parser_digest = None
    if (any(body_mask(record) is not None for record in records)
            or any(f.get("parser_sha256") for r in records for f in r.face_evidence.get("face_observations", ()))):
        from ..models.face_parsing import model_fingerprint
        parser_digest = model_fingerprint()
    contexts = {}
    for record in records:
        if should_cancel is not None and should_cancel():
            raise FingerprintCancelled()
        mask = body_mask(record)
        mask_matches = (mask is None or (isinstance(mask, dict) and parser_digest is not None
                                         and type(mask.get("version")) is int
                                         and mask["version"] == BODY_EDGE_MASK_VERSION
                                         and mask.get("model_sha256") == parser_digest))
        contexts[record.asset.asset_id] = EvidenceContext(
            source_valid=source_matches_saved(record, should_cancel=should_cancel),
            measurement_valid=(SAVED_MEASUREMENT_SIGNATURE not in record.quality_evidence
                               or measurement_signature is not None and
                               measurement_signature == record.quality_evidence[SAVED_MEASUREMENT_SIGNATURE]),
            model_valid=(mask_matches and _model_matches(record, face_signature, blink_signature)
                         and record.face_evidence.get("locator_sha256") in (None, locator_identity)
                         and all(f.get("parser_sha256") in (None, parser_digest)
                                 for f in record.face_evidence.get("face_observations", ()))),
        )
    return contexts
