"""
step0/reproducibility.py
------------------------
Reproducibility statistics for mode-pair latency differences.

Key quantities (paper notation):
  S*_p_r(m,m') = sign(Δ_abs_p_r(m,m'))  ∈ {-1, 0, +1}
  majority_sign_p(m,m') = mode of {S*_p_r : r=1..R}   (tie → params.tie_handling)
  rho_rep_p(m,m') = |{r : S*_p_r == majority_sign AND |Δ_abs| >= tau_p}| / R
  rho_sign_p(m,m') = |{r : S*_p_r == majority_sign}| / R
  rep_diff_p(m,m') = median(Δ_rel for runs where sign matches majority)
  U0(theta) = {(m,m',p) : rho_rep_p(m,m') >= tau_rep}
"""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Dict, List, Optional, Set, Tuple

from ..data.schema import ConditionKey, PERCENTILES
from .pairwise import PairDiff


def _sign(x: float) -> int:
    if x > 0:
        return 1
    elif x < 0:
        return -1
    return 0


def majority_sign(
    values: List[float],
) -> int:
    """
    Compute the majority sign of a list of Δ values.

    Ties are treated as directionally non-informative (paper design) and
    return 0, which prevents admission to U0.
    """
    signs = [_sign(v) for v in values]
    counts = Counter(signs)
    if not counts:
        return 0
    # Remove zeros from majority vote (exact-zero diffs are non-directional)
    nonzero = {s: c for s, c in counts.items() if s != 0}
    if not nonzero:
        # All diffs are exactly zero → no directional mode effect; not admitted to U0
        return 0
    max_count = max(nonzero.values())
    winners = [s for s, c in nonzero.items() if c == max_count]
    if len(winners) == 1:
        return winners[0]
    # Tie → directionally non-informative; not admitted to U0
    return 0


def compute_reproducibility(
    pair_diff: PairDiff,
    tau_abs: Dict[str, float],
    tau_rep: float,
    diff_metric: str = "abs",
    tau_rel: Optional[Dict[str, float]] = None,
) -> Dict[Tuple[str, str], Dict[str, dict]]:
    """
    Compute reproducibility statistics for all (mode_a, mode_b, pct) triples.

    Parameters
    ----------
    pair_diff    : output of pairwise.compute_pairwise_diffs
    tau_abs      : per-percentile absolute threshold, e.g. {"50":1, "99":5, ...}
                   (comes from config params.tau_p)
    tau_rep      : unified reproducibility-frequency threshold for U0 admission
                   (rho_rep >= tau_rep); replaces per-pct alpha_p
    diff_metric  : threshold metric for the admission gate.
                   "abs"  – |Δ_abs| >= tau_abs  (default, paper primary)
                   "rel"  – |Δ_rel| >= tau_rel  (relative; useful across latency regimes)
                   "both" – both conditions must hold simultaneously
    tau_rel      : per-percentile relative threshold, e.g. {"50":0.02, "99":0.03, ...}
                   (comes from config params.tau_p_rel); required when diff_metric != "abs"

    Returns
    -------
    stats[(mode_a, mode_b)][pct] = {
        "majority_sign":  int,           # -1/0/+1
        "rho_rep":        float,         # ∈ [0,1]; fraction above threshold
        "rho_sign":       float,         # fraction with majority sign (no threshold)
        "rep_diff_rel":   float | None,  # median Δ_rel of conforming runs
        "rep_diff_abs":   float | None,  # median Δ_abs of conforming runs
        "admitted":       bool,          # rho_rep >= tau_rep
        "n_runs":         int,
        "n_conforming":   int,
    }
    """
    result: Dict[Tuple[str, str], Dict[str, dict]] = {}

    if diff_metric != "rel" and tau_abs is None:
        raise ValueError(
            f"tau_abs must be provided when diff_metric={diff_metric!r}. "
            "Pass params['tau_p'] as tau_abs."
        )
    if diff_metric != "abs" and not tau_rel:
        raise ValueError(
            f"tau_rel must be provided (non-empty dict) when diff_metric={diff_metric!r}. "
            "Pass params['tau_p_rel'] as tau_rel."
        )

    for pair, pct_data in pair_diff.items():
        pct_stats: Dict[str, dict] = {}
        for pct, run_data in pct_data.items():
            run_ids = sorted(run_data)
            n = len(run_ids)
            if n == 0:
                continue

            d_abs_arr = [run_data[r][0] for r in run_ids]
            d_rel_arr = [run_data[r][1] for r in run_ids]  # may contain None

            maj = majority_sign(d_abs_arr)
            # tau_a is only used for "abs" and "both"; skip when diff_metric="rel"
            tau_a = tau_abs.get(pct, tau_abs.get("99", 10.0)) if diff_metric != "rel" else None
            tau_r = (tau_rel or {}).get(pct, (tau_rel or {}).get("99", 0.03))

            # Conforming runs: majority sign AND threshold exceedance per diff_metric
            conform_indices = []
            for i, (d_a, d_r) in enumerate(zip(d_abs_arr, d_rel_arr)):
                if _sign(d_a) != maj:
                    continue
                if diff_metric == "rel":
                    if d_r is not None and abs(d_r) >= tau_r:
                        conform_indices.append(i)
                elif diff_metric == "both":
                    if abs(d_a) >= tau_a and d_r is not None and abs(d_r) >= tau_r:
                        conform_indices.append(i)
                else:  # "abs" (default)
                    if abs(d_a) >= tau_a:
                        conform_indices.append(i)

            # Runs matching majority sign only, no threshold (for rho_sign)
            sign_matching_n = sum(1 for d in d_abs_arr if _sign(d) == maj)

            rho_rep = len(conform_indices) / n if n > 0 else 0.0
            rho_sign = sign_matching_n / n if n > 0 else 0.0

            conf_rel = [d_rel_arr[i] for i in conform_indices if d_rel_arr[i] is not None]
            conf_abs_vals = [d_abs_arr[i] for i in conform_indices]

            rep_diff_rel = statistics.median(conf_rel) if conf_rel else None
            rep_diff_abs = statistics.median(conf_abs_vals) if conf_abs_vals else None

            pct_stats[pct] = {
                "majority_sign": maj,
                "rho_rep": rho_rep,
                "rho_sign": rho_sign,
                "rep_diff_rel": rep_diff_rel,
                "rep_diff_abs": rep_diff_abs,
                "admitted": rho_rep >= tau_rep,
                "n_runs": n,
                "n_conforming": len(conform_indices),
            }

        if pct_stats:
            result[pair] = pct_stats

    return result


def compute_U0(
    repro_stats: Dict[Tuple[str, str], Dict[str, dict]],
) -> Set[Tuple[str, str, str]]:
    """
    Compute U0(theta) = {(mode_a, mode_b, pct) : admitted=True}.
    """
    u0: Set[Tuple[str, str, str]] = set()
    for (ma, mb), pct_stats in repro_stats.items():
        for pct, s in pct_stats.items():
            if s.get("admitted"):
                u0.add((ma, mb, pct))
    return u0


def compute_step0_for_theta(
    pair_diff: PairDiff,
    tau_abs: Dict[str, float],
    tau_rep: float,
    diff_metric: str = "abs",
    tau_rel: Optional[Dict[str, float]] = None,
) -> Tuple[Dict, Set]:
    """
    Run the full Step0 reproducibility analysis for one theta.

    Returns:
        (repro_stats, U0_set)
    """
    if diff_metric != "rel" and tau_abs is None:
        raise ValueError(
            f"tau_abs must be provided when diff_metric={diff_metric!r}. "
            "Pass params['tau_p'] as tau_abs."
        )
    if diff_metric != "abs" and not tau_rel:
        raise ValueError(
            f"tau_rel must be provided (non-empty dict) when diff_metric={diff_metric!r}. "
            "Pass params['tau_p_rel'] as tau_rel."
        )
    repro_stats = compute_reproducibility(
        pair_diff, tau_abs, tau_rep,
        diff_metric=diff_metric, tau_rel=tau_rel,
    )
    u0 = compute_U0(repro_stats)
    return repro_stats, u0
