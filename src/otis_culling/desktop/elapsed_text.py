"""Elapsed-time wording for the progress clock and the bell (v11.18 PD-07/PD-08)."""


def _seconds(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def format_clock(seconds):
    """Running clock: ``mm:ss`` under an hour, otherwise ``h:mm:ss``."""
    total = _seconds(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def format_elapsed(seconds):
    """Readable total: ``45 giây``, ``19 phút 12 giây``, ``1 giờ 2 phút``."""
    total = _seconds(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} giờ {minutes} phút" if minutes else f"{hours} giờ"
    if minutes:
        return f"{minutes} phút {secs} giây" if secs else f"{minutes} phút"
    return f"{secs} giây"
