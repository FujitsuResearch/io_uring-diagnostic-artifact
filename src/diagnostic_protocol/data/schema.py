"""
data/schema.py
--------------
Core data classes representing observations at each diagnostic step.

ConditionKey  -- uniquely identifies a workload+execution-context setting (theta).
RunRecord     -- per-round e2e latency observation for one (theta, mode).
LayerRecord   -- per-round layer-anchored latency observation for one (theta, mode, layer).
                 Used in Step 1.
InterventionRecord -- per-handle-value latency observation for Step 3 / intervention analysis.
"""

from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Dict, Optional


# ---------------------------------------------------------------------------
# Percentile set used throughout the framework
# ---------------------------------------------------------------------------
PERCENTILES = (50, 90, 95, 99, 99.9)

# Layer names (fixed vocabulary: uring / block / nvme)
LAYERS = ("uring", "block", "nvme")

# Execution mode names (io_uring execution modes)
MODES = ("interrupt", "sqpoll", "iopoll", "sqpoll_iopoll")


# ---------------------------------------------------------------------------
# ConditionKey
# ---------------------------------------------------------------------------
@dataclass(frozen=True, order=True)
class ConditionKey:
    """
    Uniquely identifies a workload + execution-context setting theta.

    Fields correspond to the workload + execution-context parameters (op, bs_kb, batch, uthr, sqp).
    sqp=-1 means no sqpoll thread pinning (only meaningful for sqpoll modes).
    """
    op: str            # "read" | "write"
    bs_kb: int         # block size in KB
    batch: int         # batch size (io_depth / number of concurrent IOs)
    uthr: int          # user-thread CPU core
    sqp: int           # sqpoll-thread CPU core (-1 = not used / unpinned)

    def __str__(self) -> str:
        return f"{self.op}_bs{self.bs_kb}k_b{self.batch}_u{self.uthr}_s{self.sqp}"

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict) -> "ConditionKey":
        return cls(**d)


# ---------------------------------------------------------------------------
# RunRecord
# ---------------------------------------------------------------------------
@dataclass
class RunRecord:
    """
    One independent measurement of e2e latency for (theta, mode, run_id).

    latency_us maps percentile (as string "50", "90", ..., "99.9") to latency in μs.
    throughput_mbs is optional metadata.
    source is a free-form tag indicating which data file produced this record.
    """
    theta: ConditionKey
    mode: str
    run_id: int                            # 1-indexed round number
    latency_us: Dict[str, float]           # {str(pct): value_us}
    trace_state: str = "off"               # "off" | "on"
    throughput_mbs: Optional[float] = None
    source: str = ""                       # file path or CSV sweep tag

    def get_latency(self, percentile: float) -> Optional[float]:
        return self.latency_us.get(str(percentile))

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["theta"] = self.theta.to_dict()
        return d


# ---------------------------------------------------------------------------
# LayerRecord
# ---------------------------------------------------------------------------
@dataclass
class LayerRecord:
    """
    Layer-anchored latency observation from ftrace trace-on experiment.

    latency_us maps percentile to value in μs.
    Note: percentile values are approximated from ftrace linear-bucket histograms
    via linear interpolation within each bucket.
    See README for discussion of this approximation vs. per-IO reconstruction.
    """
    theta: ConditionKey
    mode: str
    run_id: int
    layer: str                    # "uring" | "block" | "nvme"
    latency_us: Dict[str, float]  # {str(pct): value_us}
    source: str = ""

    def get_latency(self, percentile: float) -> Optional[float]:
        return self.latency_us.get(str(percentile))

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["theta"] = self.theta.to_dict()
        return d


# ---------------------------------------------------------------------------
# InterventionRecord
# ---------------------------------------------------------------------------
@dataclass
class InterventionRecord:
    """
    Latency observation under a specific intervention handle value (Step 3).

    handle_name  e.g. "min_complete"
    handle_value e.g. 1, 2, 4, 8, ...
    run_id       repeated-measurement index (0 = single-run / not provided by source).
                 Multiple records sharing (theta, mode, handle_value) but with distinct
                run_ids can be used for the Step-3 validity check (K^(3)).
    """
    theta: ConditionKey
    mode: str
    handle_name: str
    handle_value: int
    latency_us: Dict[str, float]
    run_id: int = 0
    throughput_mbs: Optional[float] = None
    source: str = ""

    def get_latency(self, percentile: float) -> Optional[float]:
        return self.latency_us.get(str(percentile))

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["theta"] = self.theta.to_dict()
        return d


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def pct_key(p: float) -> str:
    """Canonical string key for a percentile value (handles 99.9)."""
    return str(p)
