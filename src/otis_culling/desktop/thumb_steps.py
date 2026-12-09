"""Grid thumbnail zoom steps (v11.18 PD-04); pure Python, no Qt."""

THUMB_STEPS = (130, 188, 246, 304, 362, 420)
DEFAULT_THUMB_WIDTH = 194


def snap_thumbnail_width(width):
    """Nearest step; ties pick the smaller step. Invalid input uses the default."""
    try:
        value = int(width)
    except (TypeError, ValueError, OverflowError):
        value = DEFAULT_THUMB_WIDTH
    return min(THUMB_STEPS, key=lambda step: (abs(step - value), step))
