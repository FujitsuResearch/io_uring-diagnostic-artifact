"""
step0/attention.py
------------------
Per-pair attention analysis: computes group-admission indicators I_med / I_tail,
the group direction S*_g, and the pair focus label.

Paper notation (revised draft §4.3.3 / Step-0 focus label):
  P_med = {50},  P_tail = {95, 99, 99.9}
  I_med(m,m') = 1 if any p ∈ P_med is admitted in U0
  I_tail(m,m') = 1 if any p ∈ P_tail is admitted in U0
  S*_g(m,m') = sign( Σ_{p ∈ P_g ∩ U0}  ω_p · ρ_rep,p · S*_p )

Pair focus label (per (m,m') pair):
  "Sign-flip"    — I_med=1 AND I_tail=1 AND S*_med ≠ S*_tail  (S*_tail non-zero)
  "uniform"      — I_med=1 AND I_tail=1 AND same group direction
  "Median-only"  — I_med=1 AND I_tail=0
  "Tail-only"    — I_med=0 AND I_tail=1
  "None"         — neither group admitted (or only p90 admitted)

Theta-level focus label: fraction-based majority over cross-boundary admitted pairs.
"""

from __future__ import annotations

from typing import Dict, Optional, Set, Tuple

from ..data.schema import PERCENTILES

EPS = 1e-9  # small constant added to denominators to prevent division by zero

# Percentiles classified as "tail" (paper: p99 as tail representative; implementation
# extends to {p95, p99, p99.9} to cover the full tail regime)
TAIL_PCTS = {"95", "99", "99.9"}
MEDIAN_PCTS = {"50"}
ALL_PCTS = {str(p) for p in PERCENTILES}


def compute_pair_attention_label(
    pair: Tuple[str, str],
    repro_stats_for_pair: Dict[str, dict],
    u0: Set[Tuple[str, str, str]],
    pct_weights: Optional[Dict[str, float]] = None,
) -> str:
    """
    Compute the focus label for a single mode pair.

    Implements paper §4.3.3 (revised): group-admission indicators I_med / I_tail
    and group directions S*_g via reproducibility-weighted majority:

      S*_g = sign( Σ_{p ∈ P_g ∩ U0}  ω_p · ρ_rep,p · S*_p )

      1. Sign-flip:   I_med=1 AND I_tail=1 AND S*_med ≠ S*_tail (both non-zero)
      2. uniform:     I_med=1 AND I_tail=1 AND S*_med == S*_tail
      3. Median-only: I_med=1 AND I_tail=0
      4. Tail-only:   I_med=0 AND I_tail=1
      5. None:        neither group admitted

    Parameters
    ----------
    pair                  : (mode_a, mode_b)
    repro_stats_for_pair  : pct → stat dict (from reproducibility.py)
    u0                    : U0 set of (mode_a, mode_b, pct) admitted triples
    pct_weights           : ω_p per percentile string; defaults to equal weights (1.0)

    Returns one of: "Median-only", "Tail-only", "uniform", "Sign-flip", "None"
    """
    _weights = pct_weights or {}
    ma, mb = pair
    admitted_pcts = {pct for (a, b, pct) in u0 if a == ma and b == mb}

    if not admitted_pcts:
        return "None"

    # I_med indicator: any p ∈ P_med admitted
    i_med = bool(admitted_pcts & MEDIAN_PCTS)
    # I_tail indicator: any p ∈ P_tail admitted
    i_tail = bool(admitted_pcts & TAIL_PCTS)

    # Compute group direction S*_g for each group that is admitted
    # S*_g = sign( Σ_{p ∈ P_g ∩ U0}  ω_p · ρ_rep,p · S*_p )
    def _group_sign(group: set) -> int:
        """Reproducibility-weighted majority direction for a percentile group."""
        wsum = 0.0
        for pct in group:
            if pct not in admitted_pcts:
                continue
            stat = repro_stats_for_pair.get(pct, {})
            s_p = stat.get("majority_sign") or 0
            rho_p = stat.get("rho_rep", 0.0)
            w = _weights.get(pct, 1.0)
            wsum += w * rho_p * s_p
        if wsum > 0:
            return 1
        elif wsum < 0:
            return -1
        return 0

    # Sign-flip / uniform require both groups admitted
    if i_med and i_tail:
        s_med = _group_sign(MEDIAN_PCTS)
        s_tail = _group_sign(TAIL_PCTS)
        if s_med != 0 and s_tail != 0 and s_med != s_tail:
            return "Sign-flip"
        if s_med != 0 and s_tail != 0:
            return "uniform"
        # one or both group directions indeterminate → fall to single-group
        if s_med != 0:
            return "Median-only"
        if s_tail != 0:
            return "Tail-only"
        return "None"

    # Single-group labels
    if i_med:
        return "Median-only"
    if i_tail:
        return "Tail-only"
    return "None"


def compute_all_pair_attention(
    repro_stats: Dict[Tuple[str, str], Dict[str, dict]],
    u0: Set[Tuple[str, str, str]],
    pct_weights: Optional[Dict[str, float]] = None,
) -> Dict[Tuple[str, str], dict]:
    """
    Compute focus labels for every (mode_a, mode_b) pair.

    Parameters
    ----------
    repro_stats  : pair → pct → stat dict (from reproducibility.py)
    u0           : admitted (mode_a, mode_b, pct) triples
    pct_weights  : ω_p per percentile string (from params["omega_p"]); used in S*_g

    Returns:
        {(mode_a, mode_b): {"label": str, "admitted_pcts": [...]}}
    """
    result = {}
    for pair, pct_stats in repro_stats.items():
        label = compute_pair_attention_label(pair, pct_stats, u0, pct_weights=pct_weights)
        admitted = sorted({pct for (a, b, pct) in u0 if (a, b) == pair})
        result[pair] = {
            "label": label,
            "admitted_pcts": admitted,
        }
    return result


def compute_theta_attention_label(
    pair_attention: dict,
    u0: Set[Tuple[str, str, str]],
    reference_modes: Optional[Set[str]] = None,
) -> str:
    """
    Aggregate per-pair attention labels into a single theta-level label.

    When ``reference_modes`` is provided (derived from the Step 0 structure
    M_plus — the slow/deviating mode set — its complement), only pairs that
    cross the reference/target boundary are considered.  This ensures the
    attention label reflects the nature of the anomaly between the fast
    reference and the slow targets, rather than secondary within-slow-group
    differences.

    Uses a fraction-based majority rule:
      Let n = number of admitted cross-boundary labeled pairs,
          I_50   = fraction with p50 ∈ U0 (median admitted),
          I_tail = fraction with any p ∈ TAIL_PCTS in U0.

      "Sign-flip"  — majority of cross-boundary pairs have opposing p50/tail signs
      "uniform"    — I_50 > 0.5  AND  I_tail > 0.5
      "Tail-only"  — I_50 ≤ 0.5  AND  I_tail > 0.5
      "Median-only"— I_50 > 0.5  AND  I_tail ≤ 0.5
      "None"       — no admitted labeled pairs, or neither indicator > 0.5
    """
    admitted_pairs = {(a, b) for (a, b, _) in u0}

    # Filter to cross-boundary pairs: exactly one of (a, b) is in reference_modes.
    # Falls back to all pairs if reference_modes is empty or not provided.
    if reference_modes:
        cross_pairs = {
            (a, b) for (a, b) in admitted_pairs
            if (a in reference_modes) != (b in reference_modes)
        }
        if cross_pairs:
            admitted_pairs = cross_pairs
        # else: no cross-boundary pairs found — fall back silently to all pairs
    labeled_pairs = [
        p for p in admitted_pairs
        if p in pair_attention and pair_attention[p]["label"] != "None"
    ]
    n = len(labeled_pairs)
    if n == 0:
        return "None"

    # Sign-flip takes precedence when it is itself the majority pattern.
    n_signflip = sum(1 for p in labeled_pairs if pair_attention[p]["label"] == "Sign-flip")
    if n_signflip / n > 0.5:
        return "Sign-flip"

    # Fraction-based majority for p50 and tail admission.
    n_p50 = sum(1 for (a, b) in labeled_pairs if (a, b, "50") in u0)
    n_tail = sum(
        1 for (a, b) in labeled_pairs
        if any((a, b, pct) in u0 for pct in TAIL_PCTS)
    )

    i_50  = (n_p50  / n) > 0.5
    i_tail = (n_tail / n) > 0.5

    if i_50 and i_tail:
        return "uniform"
    elif i_tail:
        return "Tail-only"
    elif i_50:
        return "Median-only"
    return "None"
