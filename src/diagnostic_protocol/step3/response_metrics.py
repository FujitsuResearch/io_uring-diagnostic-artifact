"""
step3/response_metrics.py
-------------------------
Compute candidate-level intervention response metrics for Step 3.

Paper notation (§4.6.2 and Appendix A.5):

  T_c(θ)
    Candidate-relevant admitted tuple set:
      T_c(θ) = { ((m+,m-), p) ∈ U0(θ) | m+ ∈ M_c+, m- ∈ M_c-, p ∈ P_c^focus }
    where:
      M_c+         = candidate["target_modes"]
      M_c-         = candidate["reference_modes"]
      P_c^focus    = union of percentile sets across all focus tags in
                     candidate["focus_tags"]  (Appendix A.5)
                     (median_focus → {50}; tail_focus → {95, 99, 99.9})
    sign_multiplier: +1 when (m+, m-) = (ma, mb) as stored in U0 (positive Δ = m+ slower),
                     -1 when reversed (canonical pair (ma,mb) has mb = m+)

  Δ̄_c^(v)(θ)  (candidate-level aggregated discrepancy at handle value v)
    Weighted average of signed latency differences Δ(m+,m-) = l(m+) - l(m-) at v,
    aggregated over T_c(θ) with percentile weights ω_p.

  Δ̄_c^{norm,(v)}(θ) = Δ̄_c^(v)(θ) / (Δ̄_c^(v0)(θ) + ε)
                        < 1 ⇒ gap narrowed (positive response)
                        > 1 ⇒ gap widened  (negative response)

  R_c^(v)(θ) = 1 - Δ̄_c^{norm,(v)}(θ)
    > 0 ⇒ reduction of baseline discrepancy
    = 0 ⇒ no change
    < 0 ⇒ worsening

  Summary metrics:
    ΔR_c(θ)     = max_v R - min_v R          (response span)
    R_cov_c(θ)  = fraction of v with R ≥ τ_R (reduction coverage)
    R_c*(θ)     = max_v R                     (best-attained reduction)
    v_c*(θ)     = argmax_v R                  (best-attained handle value)
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from ..data.schema import InterventionRecord, ConditionKey, PERCENTILES

EPS = 1e-9  # small constant added to denominators to prevent division by zero

# Type alias for T_c entry: ((mode_a, mode_b), pct_str, sign_multiplier)
TcEntry = Tuple[Tuple[str, str], str, int]

# Focus tag → relevant percentile set (paper §4.3.3 and §4.5)
FOCUS_TO_PCTS: Dict[str, FrozenSet[str]] = {
    "median_focus": frozenset({"50"}),
    "tail_focus":   frozenset({"95", "99", "99.9"}),
}
_ALL_PCTS: FrozenSet[str] = frozenset(str(p) for p in PERCENTILES)


# ---------------------------------------------------------------------------
# T_c construction
# ---------------------------------------------------------------------------

def _all_modes_from_u0(u0: Set[Tuple[str, str, str]]) -> List[str]:
    """Return sorted list of all mode names appearing in U0."""
    modes: Set[str] = set()
    for (ma, mb, _) in u0:
        modes.add(ma)
        modes.add(mb)
    return sorted(modes)


def build_Tc(
    candidate: dict,
    u0: Set[Tuple[str, str, str]],
) -> List[TcEntry]:
    """
    Build the candidate-relevant admitted tuple set T_c(θ).  (Appendix A.5)

    See also build_Tc_local() for the target-local subset T_c_local.

    Parameters
    ----------
    candidate : Step-2 candidate dict.  Must contain:
                  "target_modes"    (M_c+),
                  "reference_modes" (M_c-, or falls back to U0 complement),
                  "focus_tags"      (list; union gives P_c^focus).
    u0        : U0(θ) — set of (mode_a, mode_b, pct) admitted triples

    Returns
    -------
    List of TcEntry = ((mode_a, mode_b), pct_str, sign_multiplier)

    sign_multiplier is +1 when mode_a ∈ M_c+ (so Δ_canonical = l(m+)-l(m-)),
    or -1 when mode_b ∈ M_c+ (so Δ_canonical = l(m-)-l(m+), must negate).
    """
    M_plus: Set[str] = set(candidate.get("target_modes", []))
    # Prefer explicit reference_modes from candidate; fall back to U0 complement
    explicit_minus = candidate.get("reference_modes")
    if explicit_minus:
        M_minus: Set[str] = set(explicit_minus)
    else:
        all_modes = _all_modes_from_u0(u0)
        M_minus = set(all_modes) - M_plus

    # P_c^focus = union of percentile sets for all focus tags (Appendix A.5)
    raw_focus_tags: List[str] = candidate.get("focus_tags", [])
    P_focus: FrozenSet[str] = frozenset(
        pct
        for ft in raw_focus_tags
        for pct in FOCUS_TO_PCTS.get(ft, _ALL_PCTS)
    ) or _ALL_PCTS

    Tc: List[TcEntry] = []
    seen: Set[Tuple[Tuple[str, str], str]] = set()

    for (ma, mb, pct) in u0:
        if pct not in P_focus:
            continue
        key = ((ma, mb), pct)
        if key in seen:
            continue

        if ma in M_plus and mb in M_minus:
            # Canonical pair: Δ_canonical = l(ma) - l(mb) = l(m+) - l(m-)  → sign +1
            Tc.append(((ma, mb), pct, +1))
            seen.add(key)
        elif mb in M_plus and ma in M_minus:
            # Reversed pair: Δ_canonical = l(ma) - l(mb) = l(m-) - l(m+)  → sign -1
            Tc.append(((ma, mb), pct, -1))
            seen.add(key)

    return Tc


def build_Tc_local(
    candidate: dict,
    Tc: List[TcEntry],
) -> List[TcEntry]:
    """
    Build the target-local tuple set T_c_local(θ) ⊆ T_c(θ).  (Appendix A.5)

    Filters Tc to entries where m+ ∈ M_c,act+ (the directly actuated subset of
    the affected side M_c+).  candidate["actuated_modes"] must be set and must be
    a proper subset of candidate["target_modes"] for the result to differ from Tc.

    Returns an empty list when actuated_modes is absent, empty, or equal to
    target_modes (no proper-subset filtering applies).
    """
    actuated: Set[str] = set(candidate.get("actuated_modes") or [])
    if not actuated:
        return []
    target: Set[str] = set(candidate.get("target_modes") or [])
    if actuated >= target:
        return []  # not a proper subset — local readout identical to global

    result: List[TcEntry] = []
    for (ma, mb), pct, sign in Tc:
        m_plus = ma if sign == +1 else mb
        if m_plus in actuated:
            result.append(((ma, mb), pct, sign))
    return result


# ---------------------------------------------------------------------------
# Latency lookup helper
# ---------------------------------------------------------------------------

def _get_median_latency(
    by_mode: Dict[str, List[InterventionRecord]],
    mode: str,
    handle_value: int,
    pct: str,
    fallback_handle_value: Optional[int] = None,
) -> Optional[float]:
    """
    Get the median latency for (mode, handle_value) at percentile pct.

    ``by_mode`` is pre-built as {mode: [InterventionRecord, ...]} for the
    relevant theta.  Multiple records at the same handle_value but different
    run_ids are aggregated by their median.

    If no records are found at ``handle_value`` and ``fallback_handle_value`` is
    provided, the fallback value is tried instead.  This handles asymmetric
    intervention designs where reference modes are only measured at v0
    (since the handle does not affect them).
    """
    lats = [
        rec.latency_us[pct]
        for rec in by_mode.get(mode, [])
        if rec.handle_value == handle_value and pct in rec.latency_us
    ]
    if lats:
        return statistics.median(lats)
    if fallback_handle_value is not None and fallback_handle_value != handle_value:
        lats = [
            rec.latency_us[pct]
            for rec in by_mode.get(mode, [])
            if rec.handle_value == fallback_handle_value and pct in rec.latency_us
        ]
        return statistics.median(lats) if lats else None
    return None


# ---------------------------------------------------------------------------
# Δ̄_c^(v) and response profile
# ---------------------------------------------------------------------------

def _compute_gap_elim_frac(
    Tc: List[TcEntry],
    by_mode: Dict[str, List[InterventionRecord]],
    handle_value: int,
    tau_p: Dict[str, float],
    target_modes: Optional[Set[str]] = None,
    v0: Optional[int] = None,
) -> Tuple[Optional[float], int]:
    """
    Compute the fraction of T_c tuples for which the residual gap is eliminated
    at handle value v, i.e. Δ_canonical^(v)(m+,m-;p) < τ_p^eff(p).  (Appendix A.5)

    A tuple is "eliminated" when the signed gap drops strictly below the
    per-percentile threshold τ_p^eff — covering both disappearance of the
    original positive gap and reversal of that gap.

    Asymmetric fallback (reference modes measured at v0 only) is applied using
    the same logic as compute_delta_bar.

    Returns
    -------
    (frac, n_valid)  where frac is None if no tuples had complete latency data.
    """
    n_valid = 0
    n_elim = 0
    for (ma, mb), pct, sign in Tc:
        tau = tau_p.get(pct, 0.0)
        fb_ma = v0 if (target_modes is not None and ma not in target_modes) else None
        fb_mb = v0 if (target_modes is not None and mb not in target_modes) else None
        lat_ma = _get_median_latency(by_mode, ma, handle_value, pct, fallback_handle_value=fb_ma)
        lat_mb = _get_median_latency(by_mode, mb, handle_value, pct, fallback_handle_value=fb_mb)
        if lat_ma is None or lat_mb is None:
            continue
        delta = sign * (lat_ma - lat_mb)
        n_valid += 1
        if delta < tau:
            n_elim += 1
    if n_valid == 0:
        return None, 0
    return n_elim / n_valid, n_valid


def compute_delta_bar(
    Tc: List[TcEntry],
    by_mode: Dict[str, List[InterventionRecord]],
    handle_value: int,
    pct_weights: Dict[str, float],
    target_modes: Optional[Set[str]] = None,
    v0: Optional[int] = None,
) -> Tuple[Optional[float], int]:
    """
    Compute Δ̄_c^(v)(θ) = Σ ω_p · Δ(m+,m-;v) / Σ ω_p

    where Δ(m+,m-;v) = sign_mult * (l(ma;v) - l(mb;v)).

    For asymmetric intervention designs (e.g. min_complete only affects iopoll
    while reference modes are measured at v0 only), pass ``target_modes`` and
    ``v0``.  Reference modes (those not in ``target_modes``) will fall back to
    ``v0`` data when no records at ``handle_value`` are found.  This preserves the
    paper semantics: Δ̄_c^(v) measures how the gap between target and reference
    changes as the handle varies, with reference held at its baseline level.

    Returns
    -------
    (delta_bar, n_pairs_used)
    delta_bar is None if no (pair, pct) had complete data.
    """
    weighted_sum = 0.0
    weight_sum = 0.0
    n_pairs = 0

    for (ma, mb), pct, sign in Tc:
        w = pct_weights.get(pct, 1.0)
        # For reference modes without data at v, fall back to v0
        fb_ma = v0 if (target_modes is not None and ma not in target_modes) else None
        fb_mb = v0 if (target_modes is not None and mb not in target_modes) else None
        lat_ma = _get_median_latency(by_mode, ma, handle_value, pct, fallback_handle_value=fb_ma)
        lat_mb = _get_median_latency(by_mode, mb, handle_value, pct, fallback_handle_value=fb_mb)
        if lat_ma is None or lat_mb is None:
            continue
        delta = sign * (lat_ma - lat_mb)
        weighted_sum += w * delta
        weight_sum += w
        n_pairs += 1

    if weight_sum < EPS:
        return None, 0
    return weighted_sum / weight_sum, n_pairs


def compute_response_profile(
    Tc: List[TcEntry],
    interv_records: List[InterventionRecord],
    theta: ConditionKey,
    v0: int,
    pct_weights: Dict[str, float],
    tau_p: Optional[Dict[str, float]] = None,
) -> Tuple[Dict[int, dict], Optional[Dict[int, Optional[float]]]]:
    """
    Compute the full intervention response profile R_c^(v)(θ) for all tested
    handle values in the intervention sweep.

    Parameters
    ----------
    Tc              : candidate-relevant admitted tuple set (from build_Tc)
    interv_records  : all InterventionRecords for this handle (filtered to theta)
    theta           : the condition being evaluated
    v0              : baseline handle value (used to normalise discrepancies)
    pct_weights     : per-percentile ω_p weights
    tau_p           : optional per-percentile τ_p^eff thresholds (Appendix A.5);
                      when provided, gap elimination fracs are computed and returned
                      as the second element of the return tuple for use in R_cov
                      counting.  They are NOT stored in the profile dict itself.

    Returns
    -------
    (profile, gap_fracs)

    profile : dict keyed by handle value v:
      {
        v: {
          "delta_bar":      float | None,  # Δ̄_c^(v)(θ)
          "delta_bar_norm": float | None,  # Δ̄_c^{norm,(v)}
          "R":              float | None,  # R_c^(v) = 1 - delta_bar_norm
          "n_pairs":        int,           # number of (pair, pct) entries with data
        }
      }
    gap_fracs : {v: frac} where frac = fraction of T_c tuples with Δ^(v) < τ_p^eff,
                or None when tau_p is not provided.

    Returns ({}, None) if no handle values have complete data.
    """
    # Index records by mode (already filtered to theta by caller)
    by_mode: Dict[str, List[InterventionRecord]] = defaultdict(list)
    for rec in interv_records:
        if rec.theta == theta:
            by_mode[rec.mode].append(rec)

    # Collect all tested handle values
    handle_values = sorted({rec.handle_value for rec in interv_records if rec.theta == theta})
    if not handle_values:
        return {}

    # Derive target_modes from intervention data: modes that actually have data
    # at any handle value other than v0.  Only these modes should skip the v0
    # fallback in compute_delta_bar; all others (including M_c+ modes that were
    # not actually varied) fall back to v0, which is the correct asymmetric
    # intervention semantics.
    target_modes_in_Tc: Set[str] = set()
    for rec in interv_records:
        if rec.theta == theta and rec.handle_value != v0:
            target_modes_in_Tc.add(rec.mode)
    # Fallback: if no v != v0 data found at all, derive from T_c structure
    if not target_modes_in_Tc:
        for (ma, mb), _pct, sign in Tc:
            if sign == +1:
                target_modes_in_Tc.add(ma)
            else:
                target_modes_in_Tc.add(mb)

    # Ensure v0 is present (or we can't normalise)
    delta_bar_v0, n_v0 = compute_delta_bar(
        Tc, by_mode, v0, pct_weights,
        target_modes=target_modes_in_Tc, v0=v0,
    )
    if delta_bar_v0 is None:
        # No data at v0 for this candidate
        return {}, None

    profile: Dict[int, dict] = {}
    gap_fracs: Optional[Dict[int, Optional[float]]] = {} if tau_p is not None else None
    for v in handle_values:
        delta_bar_v, n_v = compute_delta_bar(
            Tc, by_mode, v, pct_weights,
            target_modes=target_modes_in_Tc, v0=v0,
        )
        if delta_bar_v is None:
            profile[v] = {
                "delta_bar":      None,
                "delta_bar_norm": None,
                "R":              None,
                "n_pairs":        0,
            }
            if gap_fracs is not None:
                gap_fracs[v] = None
            continue
        norm = delta_bar_v / (delta_bar_v0 + EPS)
        R = 1.0 - norm
        profile[v] = {
            "delta_bar":      delta_bar_v,
            "delta_bar_norm": norm,
            "R":              R,
            "n_pairs":        n_v,
        }
        if gap_fracs is not None:
            gef, _ = _compute_gap_elim_frac(
                Tc, by_mode, v, tau_p,
                target_modes=target_modes_in_Tc, v0=v0,
            )
            gap_fracs[v] = gef

    return profile, gap_fracs


# ---------------------------------------------------------------------------
# Summary metrics
# ---------------------------------------------------------------------------

def summarize_response(
    profile: Dict[int, dict],
    tau_R: float,
    tau_cov_gap: Optional[float] = None,
    gap_elim_fracs: Optional[Dict[int, Optional[float]]] = None,
) -> dict:
    """
    Compute ΔR_c, R_cov_c, R_c*, v_c* from the response profile.

    Parameters
    ----------
    profile        : output of compute_response_profile (first element of tuple)
    tau_R          : minimum R for a setting to count toward R_cov
    tau_cov_gap    : when provided together with gap_elim_fracs, a sweep value v
                     counts toward R_cov only when R_c^(v) >= tau_R AND
                     gap_elim_fracs[v] >= tau_cov_gap.  Implements the Appendix A.5
                     joint criterion: normalized response must be accompanied by
                     threshold-level residual-gap elimination for at least a
                     tau_cov-fraction of the candidate-relevant tuples.
                     When None, only the tau_R condition applies.
    gap_elim_fracs : second element of compute_response_profile return tuple;
                     {v: fraction_of_Tc_tuples_with_gap_eliminated}.  When None,
                     the gap-elimination condition is not applied (backward-compat).

    Returns
    -------
    {
        "delta_R":  float,         # response span (max R - min R)
        "R_cov":    float,         # reduction coverage ∈ [0,1] (joint criterion)
        "R_star":   float,         # best-attained reduction
        "v_star":   int,           # handle value achieving R*
        "profile":  {v: R_c^(v)}, # R values only (for reporting)
    }
    Returns all None/0 if no valid R values.
    """
    valid = {v: d["R"] for v, d in profile.items() if d["R"] is not None}
    if not valid:
        return {
            "delta_R": 0.0,
            "R_cov":   0.0,
            "R_star":  None,
            "v_star":  None,
            "profile": {},
        }

    R_values = list(valid.values())
    V = list(valid.keys())

    delta_R = max(R_values) - min(R_values)

    def _counts_for_rcov(v: int, r: float) -> bool:
        if r < tau_R:
            return False
        if tau_cov_gap is not None and gap_elim_fracs is not None:
            gef = gap_elim_fracs.get(v)
            if gef is not None and gef < tau_cov_gap:
                return False
        return True

    n_above = sum(1 for v, r in zip(V, R_values) if _counts_for_rcov(v, r))
    R_cov = n_above / len(V)
    R_star = max(R_values)
    v_star = V[R_values.index(R_star)]

    return {
        "delta_R": delta_R,
        "R_cov":   R_cov,
        "R_star":  R_star,
        "v_star":  v_star,
        "profile": valid,
    }
