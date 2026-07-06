"""
step0/pairwise.py
-----------------
Compute per-run pairwise latency differences for all mode pairs and percentiles.

Outputs raw Δ matrices needed by reproducibility.py.

Notation (paper):
  Δ_abs_p_r(m, m') = lat(m, r, p) - lat(m', r, p)
  Δ_rel_p_r(m, m') = Δ_abs / lat(m', r, p)   (undefined when denominator=0)
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
from typing import Dict, List, Optional, Tuple

from ..data.schema import RunRecord, ConditionKey, PERCENTILES, MODES

# (mode_a, mode_b) → percentile → run_id → Δ_abs, Δ_rel
PairDiff = Dict[Tuple[str, str], Dict[str, Dict[int, Tuple[float, Optional[float]]]]]


def compute_pairwise_diffs(
    records: List[RunRecord],
    theta: ConditionKey,
) -> PairDiff:
    """
    Compute Δ_abs and Δ_rel for every (mode_a, mode_b) ordered pair,
    every percentile, and every run_id, using only records matching `theta`.

    Returns:
        diff[(mode_a, mode_b)][pct_str][run_id] = (Δ_abs, Δ_rel or None)

    Only run_ids present in *both* modes are included.
    """
    # Index records by (mode, run_id)
    by_mode_run: Dict[str, Dict[int, RunRecord]] = defaultdict(dict)
    for rec in records:
        if rec.theta == theta:
            by_mode_run[rec.mode][rec.run_id] = rec

    present_modes = list(by_mode_run.keys())
    diff: PairDiff = {}

    for mode_a, mode_b in _ordered_pairs(present_modes):
        runs_a = by_mode_run[mode_a]
        runs_b = by_mode_run[mode_b]
        common_runs = sorted(set(runs_a) & set(runs_b))

        pct_diff: Dict[str, Dict[int, Tuple[float, Optional[float]]]] = {}
        for pct in [str(p) for p in PERCENTILES]:
            run_diff: Dict[int, Tuple[float, Optional[float]]] = {}
            for r in common_runs:
                lat_a = runs_a[r].latency_us.get(pct)
                lat_b = runs_b[r].latency_us.get(pct)
                if lat_a is None or lat_b is None:
                    continue
                d_abs = lat_a - lat_b
                d_rel = (d_abs / lat_b) if lat_b != 0 else None
                run_diff[r] = (d_abs, d_rel)
            if run_diff:
                pct_diff[pct] = run_diff
        if pct_diff:
            diff[(mode_a, mode_b)] = pct_diff

    return diff


def _ordered_pairs(modes: List[str]) -> List[Tuple[str, str]]:
    """
    Return all ordered (a, b) pairs where a < b lexicographically
    so that results are deterministic.
    """
    unique = sorted(set(modes))
    return [(a, b) for a, b in combinations(unique, 2)]


def all_mode_pairs(modes=None) -> List[Tuple[str, str]]:
    """Return all canonical mode pairs from the standard MODES list."""
    source = sorted(modes or MODES)
    return [(a, b) for a, b in combinations(source, 2)]


def compute_all_thetas_pairwise(
    records: List[RunRecord],
) -> Dict[ConditionKey, PairDiff]:
    """
    Convenience: compute pairwise diffs for every distinct theta in `records`.
    """
    thetas = sorted({r.theta for r in records})
    return {theta: compute_pairwise_diffs(records, theta) for theta in thetas}
