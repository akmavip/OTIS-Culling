"""Analyze-button gate while a stopped analysis winds down (v11.18 PD-12); no Qt."""


def can_queue_analysis(active_workers, stopping_worker, *, has_sources, busy=False):
    """True only when the sole active worker is the analysis worker asked to stop.

    Any other worker (preview, settings, history, transfer, detail prefetch) keeps
    the button closed, so two analyses or an analysis plus a write never overlap.
    """
    workers = list(active_workers)
    return bool(has_sources and not busy and stopping_worker is not None
                and len(workers) == 1 and workers[0] is stopping_worker)
