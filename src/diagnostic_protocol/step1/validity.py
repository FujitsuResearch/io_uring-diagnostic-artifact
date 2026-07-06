"""step1/validity.py
Step1 validity check: measures how well the Step0 reproducible pairs hold up
in the case_exp ftrace-off environment.

Key quantities:
  K(theta) = 1 - rho_bar^(1,off)(theta)
    where rho_bar^(1,off) = mean{rho_rep_p^(1)(m,m') : (m,m',p) ∈ U0(theta)}

  is_invalid_off(theta): K(theta) > 1 - tau_rep
    (equivalently: rho_bar^(1,off)(theta) < tau_rep)

  "New pairs": reproducible pairs in step1-off that were NOT in U0(theta)
    are reported in warnings but never adopted into the effective pair set.
"""

from __future__ import annotations

import statistics
from typing import Dict, List, Optional, Set, Tuple

from ..data.schema import RunRecord, ConditionKey
from ..step0.pairwise import compute_pairwise_diffs
from ..step0.reproducibility import compute_reproducibility, compute_U0


def compute_step1_validity(
    u0: Set[Tuple[str, str, str]],
    step1_off_records: List[RunRecord],
    theta: ConditionKey,
    tau_abs: Dict[str, float],
    tau_rep: float,
    diff_metric: str = "abs",
    tau_rel: Optional[Dict[str, float]] = None,
) -> dict:
    """
    Compute K(theta) and validity status for a single theta condition.

    Parameters
    ----------
    u0                : U0(theta) from Step0
    step1_off_records : ftrace-off RunRecords for this theta
    theta             : the condition being evaluated
    tau_abs           : per-percentile absolute threshold (same as Step0)
    tau_rep           : unified reproducibility-frequency threshold; used both as
                        admission gate (rho_rep >= tau_rep) and validity threshold
                        (K <= 1 - tau_rep ⇔ rho_bar1off >= tau_rep)
    diff_metric       : threshold metric; passed through to compute_reproducibility
    tau_rel           : per-percentile relative threshold; passed through

    Returns
    -------
    {
        "K":             float,           # 1 - rho_bar1off
        "rho_bar1off":   float,
        "is_invalid_off": bool,
        "rho_rep1off":   {str(pair): {pct: float}},  # per U0 pair
        "new_pairs":     [(ma, mb, pct)],  # pairs newly admitted in step1-off (reported only)
        "U0":            set of (ma, mb, pct),  # effective pair set (always = U0)
        "warnings":      [str],
    }
    """
    warnings: List[str] = []

    # Compute step1-off pairwise diffs and reproducibility
    pair_diff1 = compute_pairwise_diffs(step1_off_records, theta)
    repro1 = compute_reproducibility(
        pair_diff1, tau_abs, tau_rep,
        diff_metric=diff_metric, tau_rel=tau_rel,
    )
    u1_off = compute_U0(repro1)

    # Collect rho_rep^(1,off) for pairs in U0
    rho_vals: List[float] = []
    rho_rep1off: Dict[str, Dict[str, float]] = {}

    for (ma, mb, pct) in u0:
        pair = (ma, mb)
        pct_stats = repro1.get(pair, {}).get(pct, {})
        rho = pct_stats.get("rho_rep", 0.0)
        rho_vals.append(rho)
        rho_rep1off.setdefault(f"{ma},{mb}", {})[pct] = rho

    rho_bar1off = statistics.mean(rho_vals) if rho_vals else 0.0
    K = 1.0 - rho_bar1off
    k_threshold = 1.0 - tau_rep  # K(theta) > 1 - tau_rep ⇔ rho_bar1off < tau_rep
    invalid = K > k_threshold

    if invalid:
        warnings.append(
            f"K={K:.3f} > 1 - tau_rep = {k_threshold:.3f}: "
            "Step1 reproducibility degraded. Step2 interpretations will be weak."
        )

    # Detect new pairs (in step1-off but not in U0); reported in warnings, never adopted.
    new_pairs = sorted(u1_off - u0)
    u_eff = u0
    if new_pairs:
        warnings.append(
            f"{len(new_pairs)} new (m,m',p) pairs detected in step1-off (not adopted)."
        )

    return {
        "K":            K,
        "rho_bar1off":  rho_bar1off,
        "is_invalid_off": invalid,
        "rho_rep1off":  rho_rep1off,
        "new_pairs":    [list(t) for t in new_pairs],
        "U0":           u_eff,
        "warnings":     warnings,
    }
