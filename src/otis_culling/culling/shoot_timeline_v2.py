"""R2 candidate episodes; time never certifies content or replacement."""
from __future__ import annotations

from ..domain.settings import validate_shoot_options
from ..sources.capture_timeline import chronological_runs
from ..sources.fingerprints import FingerprintCancelled

MAX_EPISODE = 64


def build_time_episodes(records, options, validated_ids, should_cancel=None):
    """Yield bounded tuples including eligible timeline evidence of every outcome.

    Invalid/stale/conflicting records are boundaries, not links across a gap.
    A trusted clock supplies ordering only, even for MODEL_FOLDER provenance.
    """
    validate_shoot_options(options)
    valid = frozenset(validated_ids)
    for run in chronological_runs(records):
        episode = []
        start = previous = None
        for seconds, record in run:
            if should_cancel and should_cancel():
                raise FingerprintCancelled()
            source_valid = (
                record.asset.asset_id in valid
                and not record.asset.pair_conflict
                and not record.quality_evidence.get("source_requires_reanalysis")
            )
            if not source_valid or seconds is None:
                if episode:
                    yield tuple(episode)
                    episode = []
                if source_valid:
                    yield (record,)
                start = previous = None
                continue
            if episode and (len(episode) >= MAX_EPISODE
                            or seconds - previous > options["context_gap_s"]
                            or seconds - start > options["context_max_span_s"]):
                yield tuple(episode)
                episode = []
            if not episode:
                start = seconds
            episode.append(record)
            previous = seconds
        if episode:
            yield tuple(episode)
