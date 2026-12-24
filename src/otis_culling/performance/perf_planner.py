"""Pure resource admission. A plan is a cap, never a promise of throughput."""
from __future__ import annotations
from dataclasses import dataclass
import math
GIB=1024**3

@dataclass(frozen=True)
class AnalysisPlan:
    workers: int
    reserve_bytes: int
    budget_bytes: int
    per_worker_bytes: int
    reason: str


def plan_analysis(total,available,cores,peak_worker,extra_bytes=0):
    if not all(type(v) is int and v>0 for v in (total,available,cores,peak_worker)) or available>total:
        return AnalysisPlan(1,0,0,0,"UNKNOWN_RESOURCES")
    reserve=max(int(2.5*GIB),math.ceil(.15*total))
    budget=max(0,available-reserve-max(0,extra_bytes))
    count=min(16,max(1,cores-2),budget//peak_worker)
    return AnalysisPlan(max(1,count),reserve,budget,peak_worker,
                        "ADAPTIVE" if count>0 else "SERIAL_MEMORY")


@dataclass(frozen=True)
class LanePlan:
    workers: int
    reserve_bytes: int
    budget_bytes: int
    limit: str      # CPU / RAM / CAP
    reason: str     # ADAPTIVE / SERIAL_MEMORY / UNKNOWN_RESOURCES


MAX_LANES=16


def plan_lanes(total,available,cores,typical,spike,k=2):
    """v11.9 PD-02: lanes from measured per-asset RSS.

    n lanes cost n*typical plus at most k concurrent transient spikes
    (spike-typical each). OS reserve and CPU cap are unchanged from plan_analysis.
    """
    if (not all(type(v) is int and v>0 for v in (total,available,cores,typical,spike,k))
            or available>total):
        return LanePlan(1,0,0,"RAM","UNKNOWN_RESOURCES")
    spike=max(spike,typical)
    reserve=max(int(2.5*GIB),math.ceil(.15*total))
    budget=max(0,available-reserve)
    extra=spike-typical
    if budget<k*(typical+extra):
        n_ram=budget//spike          # within the first k lanes every lane may spike
    else:
        n_ram=k+(budget-k*spike)//typical
    cpu=max(1,cores-2)
    workers=min(MAX_LANES,cpu,n_ram)
    limit="RAM" if n_ram<=min(MAX_LANES,cpu) else ("CAP" if MAX_LANES<cpu else "CPU")
    if n_ram<1:
        return LanePlan(1,reserve,budget,"RAM","SERIAL_MEMORY")
    return LanePlan(workers,reserve,budget,limit,"ADAPTIVE")


def batch_limit(available,measured_bytes,supported_batches):
    allowed=[b for b in supported_batches if type(b) is int and 1<=b<=64]
    if not allowed or type(available) is not int or type(measured_bytes) is not int or measured_bytes<=0:
        return 1
    limit=max(1,int(max(0,available)*.6)//measured_bytes)
    return max([1]+[b for b in allowed if b<=limit])


def io_workers_for(cores):
    """PR-02: initial concurrent full-file read budget for one run.

    Conservative while source media class (SSD/HDD/removable/network) is
    unknown: 2 readers on small/unknown machines, 4 otherwise. This caps
    one run's lane hash reads, not the whole machine; raising it needs
    observed source throughput, not a guess.
    """
    if type(cores) is not int or cores < 1:
        return 2
    return 2 if cores <= 4 else 4


class ThroughputWindows:
    """Compare only sustained, naturally observed worker counts in this run."""
    def __init__(self):
        self.start = None
        self.rates = {}

    def observe(self, lanes, completed, now, *, busy):
        if not busy or lanes < 2:
            self.start = None
            return
        if self.start is None or lanes != self.start[0]:
            self.start = lanes, completed, now
            return
        _, previous, started = self.start
        if completed - previous >= 24 and now > started:
            rates = self.rates.setdefault(lanes, [])
            rates.append((completed - previous) / (now - started))
            del rates[:-3]
            self.start = lanes, completed, now

    def limit(self, safe_target):
        from statistics import median
        observed = {n: median(rates) for n, rates in self.rates.items()
                    if n <= safe_target and len(rates) == 3}
        if safe_target not in observed or len(observed) < 2:
            return safe_target
        threshold = .95 * max(observed.values())
        return min(n for n in observed if observed[n] >= threshold)
