"""
step0/tau_estimator.py
----------------------
Effective admissibility threshold estimation for Step0.

Paper notation  (effective admissibility threshold τ_p^{eff}):

  τ_p^{eff}(θ) = max( τ_p^{base},  b_p(θ),  τ_p^{res} )

where
  τ_p^{base}  — practical floor for diagnostically meaningful differences
                (comes from params["tau_p"]; always abs-based [μs])
  b_p(θ)      — variability-aware uncertainty term derived from repeated-run
                 same-condition spread under condition θ
  τ_p^{res}   — measurement-resolution / rounding floor
                (comes from params["tau_resolution_floor"])

Implementation approximation
------------------------------
b_p(θ) is approximated as the **IQR across runs** of within-mode latencies
(Q3 - Q1 per mode, then the maximum across modes present in pair_diff).
This is a conservative, robust proxy for bootstrap-CI width and avoids the
instability of small-sample bootstrap estimates.  The IQR is always available
when at least two runs exist per mode.

Relationship to the paper formula:
  - In the paper, b_p(θ) is described as "a bootstrap/variability-aware
    uncertainty term"; the IQR approximation is equivalent conceptually but
    computationally simpler.

Fallback hierarchy (per percentile p):
  Level 1 — local bootstrap (IQR-based): used when n_runs >= tau_min_runs_for_local
  Level 2 — pooled baseline:             used when Level 1 is unavailable
  Level 3 — template default:            always available (params["tau_p"])

low_confidence_flag is set when n_runs < tau_min_runs_for_local * 2, even if
Level 1 estimation succeeds, to signal that the estimate may be noisy.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..data.schema import RunRecord, ConditionKey, PERCENTILES
from .pairwise import PairDiff

# Sentinel: a fallback uncertainty term that is effectively zero
_ZERO = 0.0


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class TauEstimate:
    """
    Effective τ_p estimate for one (theta, diff_metric) combination.

    Attributes
    ----------
    tau_eff : Dict[str, float]
        Effective threshold keyed by percentile string (e.g. "50", "99.9").
        Corresponds to τ_p^{eff}(θ) (effective admissibility threshold).
    meta : Dict[str, dict]
        Per-percentile metadata for traceability:
          tau_source         : "local_iqr" | "pooled_baseline" | "template"
          tau_base           : τ_p^{base}  (from params)
          tau_uncertainty    : b_p(θ)      (IQR-based approximation)
          tau_res            : τ_p^{res}   (resolution floor)
          tau_eff            : final effective value (= max of the three)
          n_runs             : number of run_ids available for local estimation
          low_confidence_flag: True when n_runs < tau_min_runs_for_local * 2
    """
    tau_eff: Dict[str, float] = field(default_factory=dict)
    meta: Dict[str, dict] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _pct_str(p) -> str:
    return str(p)


def _compute_mode_iqr(
    records: List[RunRecord],
    theta: ConditionKey,
    pct: str,
) -> Dict[str, float]:
    """
    Compute the IQR (Q3 – Q1) of per-run latencies for each mode under `theta`
    at a given percentile.

    Returns {mode: iqr_value}.  Modes with fewer than 2 runs are omitted.
    """
    by_mode: Dict[str, List[float]] = defaultdict(list)
    for rec in records:
        if rec.theta != theta:
            continue
        lat = rec.latency_us.get(pct)
        if lat is not None:
            by_mode[rec.mode].append(lat)

    result: Dict[str, float] = {}
    for mode, lats in by_mode.items():
        if len(lats) < 2:
            continue
        lats_sorted = sorted(lats)
        n = len(lats_sorted)
        q1 = statistics.median(lats_sorted[: n // 2])
        q3 = statistics.median(lats_sorted[(n + 1) // 2 :])
        result[mode] = max(q3 - q1, 0.0)
    return result


def _n_runs_for_theta(pair_diff: PairDiff, pct: str) -> int:
    """
    Return the maximum number of common runs available across all pairs at `pct`.
    Used to decide whether local IQR estimation is safe.
    """
    max_n = 0
    for pct_data in pair_diff.values():
        run_data = pct_data.get(pct, {})
        max_n = max(max_n, len(run_data))
    return max_n


# ---------------------------------------------------------------------------
# Pooled baseline estimator
# ---------------------------------------------------------------------------

def estimate_pooled_baseline(
    all_records: List[RunRecord],
    params: dict,
) -> Dict[str, float]:
    """
    Estimate a pooled noise baseline per percentile by aggregating IQRs across
    all thetas sharing the same operation type.

    Grouping is controlled by params["tau_pooled_grouping"]:
      "op_pct"  (default) — pool within same op × pct
      "global"            — pool across all thetas × pct

    The pooled baseline is the 75th percentile of the collected per-mode IQR
    values (conservative upper estimate of typical same-condition spread).

    This function is called once before the per-theta loop in run_diagnostic.py.

    Returns {pct_str: pooled_baseline_value_us}.
    """
    grouping = params.get("tau_pooled_grouping", "op_pct")

    # Collect all (op, pct, iqr) tuples
    by_group: Dict[str, List[float]] = defaultdict(list)
    thetas = {r.theta for r in all_records}

    for theta in thetas:
        for p in PERCENTILES:
            pct = _pct_str(p)
            mode_iqrs = _compute_mode_iqr(all_records, theta, pct)
            for mode_iqr in mode_iqrs.values():
                if mode_iqr > 0.0:
                    if grouping == "op_pct":
                        key = f"{theta.op}_{pct}"
                    else:
                        key = pct
                    by_group[key].append(mode_iqr)

    # 75th-percentile of collected IQRs as conservative pooled estimate
    pooled: Dict[str, float] = {}
    for p in PERCENTILES:
        pct = _pct_str(p)
        # Gather values for this pct across all matching groups
        vals: List[float] = []
        for key, iqr_list in by_group.items():
            if key.endswith(f"_{pct}") or key == pct:
                vals.extend(iqr_list)

        if vals:
            vals_sorted = sorted(vals)
            idx = int(len(vals_sorted) * 0.75)
            pooled[pct] = vals_sorted[min(idx, len(vals_sorted) - 1)]
        else:
            pooled[pct] = 0.0

    return pooled


# ---------------------------------------------------------------------------
# Main public function
# ---------------------------------------------------------------------------

def estimate_tau_eff(
    pair_diff: PairDiff,
    all_records: List[RunRecord],
    theta: ConditionKey,
    params: dict,
    pooled_baseline: Optional[Dict[str, float]] = None,
) -> TauEstimate:
    """
    Estimate τ_p^{eff}(θ) = max(τ_p^{base}, b_p(θ), τ_p^{res}) for every
    percentile, using the three-level fallback hierarchy:

      Level 1 (local_iqr)      : n_runs >= tau_min_runs_for_local
      Level 2 (pooled_baseline) : pooled_baseline is available
      Level 3 (template)        : always available via params["tau_p"]

    Parameters
    ----------
    pair_diff       : pairwise diff dict for this theta (used for n_runs count)
    all_records     : all RunRecords (used for local IQR computation)
    theta           : the θ being evaluated
    params          : loaded params dict (must contain tau_p, tau_resolution_floor, etc.)
    pooled_baseline : pre-computed pooled noise baseline (from estimate_pooled_baseline)

    Returns
    -------
    TauEstimate with tau_eff and per-pct meta fields.
    """
    min_runs = int(params.get("tau_min_runs_for_local", 5))
    diff_metric = params.get("diff_metric", "abs")
    resolution_floor_cfg = params.get("tau_resolution_floor", {})

    # tau_eff estimation is always abs-based: tau_base uses tau_p [μs] and the
    # uncertainty term b_p(θ) is an IQR of latency_us [μs].  Mixing abs and rel
    # units in the max() is not meaningful, so the rel-side is excluded here.
    # When diff_metric is "rel" or "both", tau_rel remains fixed at the config
    # value (tau_p_rel) and is NOT adaptively estimated.
    # The reported evaluation uses diff_metric="abs" exclusively.
    base_tau_cfg = {str(k): v for k, v in params.get("tau_p", {}).items()}
    fallback_base = 1.0

    result = TauEstimate()

    for p in PERCENTILES:
        pct = _pct_str(p)

        # τ_p^{base} — practical floor (from config)
        tau_base = float(base_tau_cfg.get(pct, base_tau_cfg.get("99", fallback_base)))

        # τ_p^{res} — resolution floor (from config, or zero if unset)
        tau_res = float(resolution_floor_cfg.get(pct, resolution_floor_cfg.get("99", 0.0)))

        # Number of runs available for this pct
        n_runs = _n_runs_for_theta(pair_diff, pct)
        low_confidence = n_runs < min_runs * 2

        # --- Level 1: local IQR ---
        if n_runs >= min_runs:
            mode_iqrs = _compute_mode_iqr(all_records, theta, pct)
            if mode_iqrs:
                b_p = max(mode_iqrs.values())
                tau_uncertainty = b_p
                tau_source = "local_iqr"
            else:
                # IQR dict empty (e.g., only one mode or all single-run)
                tau_uncertainty = _ZERO
                tau_source = "template"
        # --- Level 2: pooled baseline ---
        elif pooled_baseline and pooled_baseline.get(pct, 0.0) > 0.0:
            tau_uncertainty = pooled_baseline[pct]
            tau_source = "pooled_baseline"
        # --- Level 3: template default ---
        else:
            tau_uncertainty = _ZERO
            tau_source = "template"

        tau_eff_val = max(tau_base, tau_uncertainty, tau_res)

        result.tau_eff[pct] = tau_eff_val
        result.meta[pct] = {
            "tau_source":          tau_source,
            "tau_base":            tau_base,
            "tau_uncertainty":     tau_uncertainty,
            "tau_res":             tau_res,
            "tau_eff":             tau_eff_val,
            "n_runs":              n_runs,
            "low_confidence_flag": low_confidence,
        }

    return result
