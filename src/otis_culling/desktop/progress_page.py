"""Run-scoped progress derived from terminal photos and active time."""
from __future__ import annotations

from bisect import bisect_left, insort
from math import ceil, isfinite
from time import monotonic

from ..workflows.events import RunPhase


def progress_value(percent):
    return round(max(0., min(100., percent)) * 10)


def percent_text(percent):
    return f"{progress_value(percent) / 10:.1f}%".replace(".", ",")


def measurement_text(rate, eta, origin, *, approximate_eta=False):
    if rate is None:
        speed = "--"
    else:
        value, unit = (rate, "ảnh/giây") if rate >= 1 else (1 / rate, "giây/ảnh")
        speed = f"{value:.1f}".replace(".", ",") + f" {unit}"
        source = {"INFERENCE": "đo mới", "CACHE": "dữ liệu đã lưu", "MIXED": "mẫu hỗn hợp"}.get(origin, "chưa rõ loại mẫu")
        speed += f" ({source})"
    remaining = "--"
    if eta is not None:
        remaining = f"{max(1, round(eta))} giây" if eta < 60 else f"{round(eta / 60)} phút"
        if approximate_eta:
            remaining = "khoảng " + remaining
    return f"Tốc độ {speed} · Phân tích còn {remaining}"


class ProgressCadence:
    """Coalesce progress and statistics independently, without a polling scan."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.intervals = (2., 5.)
        self.reset()

    def reset(self):
        self.last = [self.clock()] * 2
        self.dirty = [False, False]

    def mark_dirty(self):
        self.dirty[:] = (True, True)

    def delay_ms(self):
        due = [last + interval for last, interval, dirty in zip(self.last, self.intervals, self.dirty) if dirty]
        return max(1, ceil((min(due) - self.clock()) * 1000)) if due else None

    def take(self, *, force=False):
        now = self.clock()
        due = tuple(force or (dirty and now - last >= interval)
                    for last, interval, dirty in zip(self.last, self.intervals, self.dirty))
        for i, ready in enumerate(due):
            if ready:
                self.last[i] = now
                self.dirty[i] = False
        return due


class LiveProgressController:
    def __init__(self):
        self.selected_lane = "ANY"
        self.allow_eta_forecast = False
        self.phase(RunPhase.SCANNING)

    @property
    def analyzed(self):
        if self._manifest_pending is not None:
            return self.total - len(self._manifest_pending)
        return max(len(self._samples), self._legacy_completed)

    @property
    def successful(self):
        return len(self._valid_by_completion)

    @property
    def label(self):
        if self.current_phase == RunPhase.ANALYZING:
            if self.total is None:
                return f"Đã phân tích {self.analyzed} · đang xác định tổng"
            return f"Phân tích ảnh {self.analyzed}/{self.total}"
        if self.current_phase == RunPhase.GROUPING:
            return (f"Dựng kết quả {self.grouped}/{self.group_total} cảnh"
                    if self.group_total else "Dựng kết quả")
        return {
            RunPhase.INITIALIZING: "Khởi tạo và kiểm tra mô hình",
            RunPhase.SCANNING: "Quét thư mục",
            RunPhase.SAVING: "Lưu kết quả",
            RunPhase.COMPLETE: "Đã lưu kết quả",
            RunPhase.FAILED: "Chưa hoàn tất",
            RunPhase.STOPPED: "Đã dừng",
        }[self.current_phase]

    def phase(self, phase: RunPhase, *, total: int | None = None):
        self.current_phase = RunPhase(phase)
        if self.current_phase in (RunPhase.INITIALIZING, RunPhase.SCANNING):
            self._samples = {}
            self._valid_by_completion = []
            self._legacy_completed = 0
            self._manifest_pending = None
            self.total = None
            self.grouped = self.group_total = 0
            self.percent = 0.
            self.remaining_origin = "UNKNOWN"
        elif self.current_phase == RunPhase.ANALYZING:
            if total is not None:
                self.set_total(total)
            self._analysis_percent()
        elif self.current_phase == RunPhase.GROUPING:
            self.percent = 85.
            self.grouped = self.group_total = 0
        elif self.current_phase != RunPhase.COMPLETE:
            self.percent = min(self.percent, 99.)

    def _analysis_percent(self):
        if self.current_phase == RunPhase.ANALYZING:
            self.percent = 5. + (80. * min(self.analyzed, self.total) / self.total if self.total else 0.)

    def set_total(self, total: int | None):
        if total is not None and total < 0:
            raise ValueError("INVALID_PROGRESS_TOTAL")
        self.total = total
        self._analysis_percent()

    def set_remaining_origin(self, origin: str):
        self.remaining_origin = origin

    def _remove_valid(self, asset_id, sample):
        if sample[2] == "VALID":
            pos = bisect_left(self._valid_by_completion, (sample[1], asset_id))
            self._valid_by_completion.pop(pos)

    def confirm_manifest(self, asset_ids):
        canonical = set(asset_ids)
        self._manifest_pending = canonical.difference(self._samples)
        self.set_total(len(canonical))

    def reconcile_manifest(self, asset_ids):
        canonical = set(asset_ids)
        for key in self._samples.keys() - canonical:
            self._remove_valid(key, self._samples.pop(key))
        self._manifest_pending = None
        self.set_total(len(canonical))

    def record_sample(self, asset_id: str, started_active_s: float, finished_active_s: float,
                      outcome: str, origin: str) -> None:
        if (outcome not in ("VALID", "TECHNICAL", "SOURCE_ERROR")
                or origin not in ("INFERENCE", "CACHE", "UNKNOWN")
                or not isfinite(started_active_s) or not isfinite(finished_active_s)
                or finished_active_s < started_active_s):
            raise ValueError("INVALID_PROGRESS_SAMPLE")
        old = self._samples.get(asset_id)
        if old and old[2] == outcome:
            return
        if old is not None:
            self._remove_valid(asset_id, old)
        self._samples[asset_id] = (started_active_s, finished_active_s, outcome, origin)
        if self._manifest_pending is not None:
            self._manifest_pending.discard(asset_id)
        if outcome == "VALID":
            insort(self._valid_by_completion, (finished_active_s, asset_id))
        self._analysis_percent()

    @property
    def sample_origin(self):
        if self.current_phase != RunPhase.ANALYZING or not self._valid_by_completion:
            return "UNKNOWN"
        origins = {self._samples[key][3] for _, key in self._valid_by_completion[-20:]}
        return next(iter(origins)) if len(origins) == 1 else "MIXED"

    @property
    def speed_per_second(self):
        if self.current_phase != RunPhase.ANALYZING or not self._valid_by_completion:
            return None
        tail = self._valid_by_completion[-20:]
        boundary = (self._valid_by_completion[-21][0] if len(self._valid_by_completion) > 20
                    else min(self._samples[key][0] for _, key in tail))
        elapsed = tail[-1][0] - boundary
        return len(tail) / elapsed if elapsed > 0 else None

    @property
    def eta_seconds(self):
        rate = self.speed_per_second
        if (self.total is None or rate is None or self.sample_origin not in ("INFERENCE", "CACHE")
                or self.sample_origin != self.remaining_origin or self.analyzed >= self.total):
            return None
        return (self.total - self.analyzed) / rate

    def analysis_eta(self) -> tuple[float | None, bool]:
        """Return the analysis ETA and whether it is a workload estimate."""
        eta = self.eta_seconds
        if eta is not None:
            return eta, False
        if (not self.allow_eta_forecast or self.current_phase != RunPhase.ANALYZING
                or self.total is None or self.analyzed >= self.total or self.successful < 3):
            return None, False
        # Use measured throughput since the first valid completion. Its origin
        # can be mixed, so label the extrapolation as an estimate.
        elapsed = self._valid_by_completion[-1][0] - self._valid_by_completion[0][0]
        if elapsed <= 0:
            return None, False
        return (self.total - self.analyzed) * elapsed / (self.successful - 1), True

    def advance(self, completed: int, total: int):
        if self.current_phase != RunPhase.ANALYZING:
            return
        if not 0 <= completed <= total:
            raise ValueError("INVALID_PROGRESS")
        self._legacy_completed = completed
        self.set_total(total)

    def group_advance(self, done: int, total: int):
        if not 0 <= done <= total:
            raise ValueError("INVALID_GROUP_PROGRESS")
        if self.current_phase != RunPhase.GROUPING:
            self.phase(RunPhase.GROUPING)
        self.grouped, self.group_total = done, total
        self.percent = 85. + (14. * done / total if total else 0.)

    def complete(self):
        self.current_phase = RunPhase.COMPLETE
        self.percent = 100.

    def select_lane(self,issue_code:str):
        if issue_code not in (
            "ANY","BLUR","EYES_CLOSED","DUPLICATE","HEAD_DOWN_EYE","SAME_MOMENT"
        ):
            raise ValueError("INVALID_ISSUE_LANE")
        self.selected_lane=issue_code
