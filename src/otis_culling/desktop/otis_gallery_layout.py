"""Justified photo rows measured from already loaded preview geometry."""
from bisect import bisect_right
from struct import unpack_from


# The delegate reserves nine pixels on either side for focus rings and controls.
HORIZONTAL_INSET = 18
VERTICAL_INSET = 50
MIN_IMAGE_WIDTH = 96


def preview_ratio(record):
    """The rendered preview includes the actual rotation applied by its decoder."""
    data = record.thumbnail_png
    if data and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = unpack_from(">II", data, 16)
        if width and height:
            return width / height
    asset = record.asset
    return asset.width / asset.height if asset.width > 0 and asset.height > 0 else 1.0


class GalleryRows:
    """Cache numeric cell sizes only. Append and edit operations reflow the affected suffix."""

    def __init__(self, ratio_at, minimum_height_at):
        self.ratio_at = ratio_at
        self.minimum_height_at = minimum_height_at
        self.key = None
        self.reset()

    def reset(self):
        self.starts = []
        self.sizes = []
        self.inputs = []

    def invalidate(self, index):
        if not self.starts or index > len(self.sizes):
            return
        # The prior row may have ended because the next image was too wide.
        row = max(0, bisect_right(self.starts, index) - 2)
        start = self.starts[row]
        del self.starts[row:]
        del self.sizes[start:]
        del self.inputs[start:]

    def changed(self, first, last):
        for i in range(first, min(last + 1, len(self.sizes))):
            width = self.sizes[i][0] - HORIZONTAL_INSET
            metadata = (self.ratio_at(i), self.minimum_height_at(i, width))
            if self.inputs[i] != metadata:
                self.invalidate(i)
                return True
        return False

    def size(self, index, count, width, target):
        width, target = max(1, width), max(1, target)
        if self.key != (width, target):
            self.reset()
            self.key = (width, target)
        while len(self.sizes) <= index < count:
            self._add_row(count, width, target)
        return self.sizes[index] if 0 <= index < len(self.sizes) else (width, target + VERTICAL_INSET)

    def _add_row(self, count, width, target):
        start = len(self.sizes)
        ratios = []
        total = 0.0
        height = target
        for i in range(start, count):
            observed = self.ratio_at(i)
            # Extreme panoramas and narrow strips still need space for rank,
            # selection and evidence controls. Painting preserves their aspect.
            ratio = min(5.0, max(MIN_IMAGE_WIDTH / target, observed))
            available = width - (len(ratios) + 1) * HORIZONTAL_INSET
            trial = available / (total + ratio)
            if ratios and (available < (len(ratios) + 1) * MIN_IMAGE_WIDTH
                           or trial < target and abs(height - target) < target - trial):
                break
            ratios.append((observed, ratio))
            total += ratio
            height = trial
            if height <= target:
                break

        last = start + len(ratios) == count
        height = max(1, min(height, target if last else target * 1.25))
        available = max(1, width - len(ratios) * HORIZONTAL_INSET)
        floor = min(MIN_IMAGE_WIDTH, available / len(ratios))
        desired = [max(floor, ratio * height) for _, ratio in ratios]
        excess = sum(desired) - available
        if excess > 0:
            flexible = sum(number - floor for number in desired)
            desired = [number - (number - floor) * excess / flexible if flexible else floor
                       for number in desired]
        widths = []
        summed = 0.0
        for number in desired:
            previous = round(summed)
            summed += number
            widths.append(max(1, round(summed) - previous))
        constraints = [self.minimum_height_at(start + i, size) for i, size in enumerate(widths)]
        row_height = max(1, round(height), *constraints) + VERTICAL_INSET
        self.starts.append(start)
        for i, (observed, _) in enumerate(ratios):
            self.inputs.append((observed, constraints[i]))
            self.sizes.append((min(width, widths[i] + HORIZONTAL_INSET), row_height))
