"""
step1/support.py
----------------
Layer-level support analysis using per-round ftrace-on trace data.

Key quantities (paper notation, Step-1 layer support scoring):
  rho_sign_pa(m,m',a,p)  = fraction of trace-on rounds where sign(Δ^(1,on)_{r,p,a}) == majority_sign^(0)_{m,m',p}
  M_pa(m,m',a,p)         = min(1, median_r( |Δ^(1,on)_{r,p,a}| / (|Δ^(1,off)_{r,p}| + ε) ))   (absolute-value layer fraction)
  g_pa                   = 1[rho_rep_on >= tau_rep] * 1[rho_sign_pa >= tau_rep] * M_pa   (0.0 – 1.0)
  G_{p,a}(theta)         = (1/|U_{0,p}|) * sum_{(m,m') ∈ U_{0,p}(theta)} g_pa(m,m')
                           where U_{0,p} = {(m,m') : (m,m',p) ∈ U0(theta)}
                           Pairs with no evaluable trace data contribute g_pa=0 and still
                           count in the denominator |U_{0,p}|.
  G_a(theta)             = sum_p omega_p * G_{p,a}(theta) / sum_p omega_p

  rho_rep_on(m,m',p)     = trace-on e2e reproducibility for (m,m',p) under case_exp conditions.
                           Acts as a per-pair prerequisite gate: if the e2e latency difference
                           is not reproducible under tracing, that pair is excluded from the
                           numerator (g_pa=0) but still counted in the denominator.

Key changes from prior draft:
  - Layer index variable renamed c → a (set A = {uring, block, nvme})
  - M_pa uses absolute values on both Δ^(1,on) and Δ^(1,off), fused into one step
  - sigma threshold replaced by unified tau_rep

The fallback path (when per-round trace data is absent) uses the
statistical CSV layer medians directly as M_pa surrogates.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Dict, List, Optional, Set, Tuple

from ..data.schema import RunRecord, LayerRecord, ConditionKey, PERCENTILES, LAYERS

EPS = 1e-9  # small constant added to denominators to prevent division by zero

_SIGN = lambda x: (1 if x > 0 else (-1 if x < 0 else 0))


def _get_majority_sign_cache(
    repro_stats: Dict,
) -> Dict[Tuple[str, str, str], int]:
    """Build {(ma, mb, pct): majority_sign} from Step0 repro_stats."""
    cache: Dict[Tuple[str, str, str], int] = {}
    for (ma, mb), pct_stats in repro_stats.items():
        for pct, s in pct_stats.items():
            maj = s.get("majority_sign", 0)
            if maj is not None:
                cache[(ma, mb, pct)] = maj
    return cache


def compute_layer_support(
    u0: Set[Tuple[str, str, str]],
    theta: ConditionKey,
    step1_off_records: List[RunRecord],
    layer_records: List[LayerRecord],
    step1_on_records: List[RunRecord],
    repro_stats: Dict,
    tau_rep: float,
    pct_weights: Dict[str, float],
    step1_on_repro: Optional[Dict] = None,
) -> Dict[str, Dict]:
    """
    Compute per-layer support scores G_a(theta) for all layers.

    Parameters
    ----------
    u0                : U0(theta) — set of (ma, mb, pct) triples admitted in Step 0
    theta             : condition key
    step1_off_records : ftrace-off RunRecords (for Δ^(1,off) denominator)
    layer_records     : LayerRecords from per-round trace dirs (Δ^(1,on) layer)
    step1_on_records  : ftrace-on e2e RunRecords (for Δ^(1,on) e2e; same rounds as layer_records)
    repro_stats       : Step0 reproducibility stats (for majority_sign reference)
    tau_rep           : unified reproducibility-frequency threshold; used as rho_sign_pa gate
                        and (when step1_on_repro is provided) as trace-on e2e prerequisite gate
    pct_weights       : omega_p weights by pct string
    step1_on_repro    : Optional pre-computed trace-on e2e reproducibility dict
                        {(ma, mb): {pct: {'rho_rep': float, ...}}} from compute_reproducibility.
                        When provided, a pair (ma, mb, pct) is excluded from G_a computation
                        if its trace-on e2e rho_rep < tau_rep (preservation gate not satisfied).

    Returns
    -------
    {
      layer: {
        "G_a":         float,        # final layer score ∈ [0,1]
        "G_p_a":       {pct: float}, # per-percentile score
        "g_pa":        {(ma,mb,pct): float},
        "rho_sign_pa": {(ma,mb,pct): float},
        "M_pa":        {(ma,mb,pct): float},
        "rho_on_e2e":  {(ma,mb,pct): float},  # trace-on e2e rho_rep (0.0 if not available)
      }
    }
    """
    # Index by mode × run_id
    def _by_mode_run(records, filt_theta):
        idx = defaultdict(dict)
        for rec in records:
            if rec.theta == filt_theta:
                idx[rec.mode][rec.run_id] = rec
        return idx

    off_idx = _by_mode_run(step1_off_records, theta)
    on_idx = _by_mode_run(step1_on_records, theta)

    # Layer records indexed by (mode, run_id, layer)
    layer_idx: Dict[Tuple[str, int, str], LayerRecord] = {}
    for lr in layer_records:
        if lr.theta == theta:
            layer_idx[(lr.mode, lr.run_id, lr.layer)] = lr

    maj_sign_cache = _get_majority_sign_cache(repro_stats)

    # Collect admitted pairs
    u0_pairs = {(ma, mb) for (ma, mb, _) in u0}

    results: Dict[str, Dict] = {}

    for layer in LAYERS:
        g_pa: Dict[Tuple[str, str, str], float] = {}
        rho_sign_pa: Dict[Tuple[str, str, str], float] = {}
        M_pa_pc: Dict[Tuple[str, str, str], float] = {}
        rho_on_e2e_pc: Dict[Tuple[str, str, str], float] = {}

        for (ma, mb) in u0_pairs:
            pcts_for_pair = [pct for (a, b, pct) in u0 if a == ma and b == mb]

            for pct in pcts_for_pair:
                key = (ma, mb, pct)
                ref_sign = maj_sign_cache.get(key, 0)
                if ref_sign == 0:
                    continue

                # Trace-on e2e prerequisite gate:
                # If the e2e latency difference is not reproducible under trace-on,
                # the layer observation for this pair is not interpretable.
                if step1_on_repro is not None:
                    rho_e2e = step1_on_repro.get((ma, mb), {}).get(pct, {}).get('rho_rep', 0.0)
                    rho_on_e2e_pc[key] = rho_e2e
                    if rho_e2e < tau_rep:
                        continue

                # Find common trace-on runs that have layer data
                runs_a_on = set(on_idx.get(ma, {}).keys())
                runs_b_on = set(on_idx.get(mb, {}).keys())
                # Restrict to runs where both modes have layer data
                runs_a_layer = {r for (m, r, l) in layer_idx if m == ma and l == layer}
                runs_b_layer = {r for (m, r, l) in layer_idx if m == mb and l == layer}
                common_on = sorted(runs_a_on & runs_b_on & runs_a_layer & runs_b_layer)

                if not common_on:
                    continue

                # Also get off runs (for denominator Δ^(1,off))
                runs_a_off = set(off_idx.get(ma, {}).keys())
                runs_b_off = set(off_idx.get(mb, {}).keys())
                common_off = sorted(runs_a_off & runs_b_off)

                # Δ^(1,off) denominator (median over off runs)
                d_off_vals = []
                for r in common_off:
                    lat_a_off = off_idx[ma][r].latency_us.get(pct)
                    lat_b_off = off_idx[mb][r].latency_us.get(pct)
                    if lat_a_off is not None and lat_b_off is not None:
                        d_off_vals.append(lat_a_off - lat_b_off)
                d_off_median = statistics.median(d_off_vals) if d_off_vals else None

                # Per-run layer differences Δ^(1,on)_{r,p,c}
                sign_votes = []
                ratio_vals = []

                for r in common_on:
                    lr_a = layer_idx.get((ma, r, layer))
                    lr_b = layer_idx.get((mb, r, layer))
                    if lr_a is None or lr_b is None:
                        continue
                    lat_a_l = lr_a.latency_us.get(pct)
                    lat_b_l = lr_b.latency_us.get(pct)
                    if lat_a_l is None or lat_b_l is None:
                        continue

                    d_layer = lat_a_l - lat_b_l
                    sign_votes.append(_SIGN(d_layer) == ref_sign)

                    # M_pa = min(1, median_r(|Δ_on| / (|Δ_off| + ε)))  (abs on both)
                    if d_off_median is not None:
                        ratio_vals.append(abs(d_layer) / (abs(d_off_median) + EPS))

                if not sign_votes:
                    continue

                rho = sum(sign_votes) / len(sign_votes)
                rho_sign_pa[key] = rho

                M_pa = min(1.0, statistics.median(ratio_vals)) if ratio_vals else 0.0
                M_pa_pc[key] = M_pa

                g = (1.0 if rho >= tau_rep else 0.0) * M_pa
                g_pa[key] = g

        # Aggregate G_{p,a} per percentile, then G_a
        # Denominator = |U_{0,p}| — ALL pairs admitted at this percentile in U0.
        # Pairs that could not be evaluated (no trace data / e2e gate failed)
        # contribute g_{p,a}=0 to the numerator and still count in the denominator.
        G_p_a: Dict[str, float] = {}
        for pct in [str(p) for p in PERCENTILES]:
            all_pairs_at_pct = [(ma, mb) for (ma, mb, p) in u0 if p == pct]
            if all_pairs_at_pct:
                G_p_a[pct] = (
                    sum(g_pa.get((ma, mb, pct), 0.0) for (ma, mb) in all_pairs_at_pct)
                    / len(all_pairs_at_pct)
                )

        total_w = sum(pct_weights.get(pct, 0.5) for pct in G_p_a)
        G_a = (
            sum(pct_weights.get(pct, 0.5) * G_p_a[pct] for pct in G_p_a) / total_w
            if total_w > 0
            else 0.0
        )

        n_supporting_pairs = sum(1 for v in g_pa.values() if v > 0)

        results[layer] = {
            "G_a":                 G_a,
            "G_p_a":               G_p_a,
            "n_supporting_pairs":  n_supporting_pairs,
            "n_total_pairs":       len(g_pa),
            "g_pa":                {f"{k[0]},{k[1]},{k[2]}": v for k, v in g_pa.items()},
            "rho_sign_pa":         {f"{k[0]},{k[1]},{k[2]}": v for k, v in rho_sign_pa.items()},
            "M_pa":                {f"{k[0]},{k[1]},{k[2]}": v for k, v in M_pa_pc.items()},
            "rho_on_e2e":          {f"{k[0]},{k[1]},{k[2]}": v for k, v in rho_on_e2e_pc.items()},
        }

    return results


def compute_layer_support_from_csv(
    u0: Set[Tuple[str, str, str]],
    theta: ConditionKey,
    e2e_records: List[RunRecord],
    layer_records: List[LayerRecord],
    repro_stats: Dict,
    tau_rep: float,
    pct_weights: Dict[str, float],
) -> Dict[str, Dict]:
    """
    Fallback: compute layer support using aggregate statistical CSV records
    (each RunRecord is a row-level aggregate, not a per-round raw obs).

    Uses the same g_pa formula but treats each CSV row as a single run.
    Note: rho_sign_pa will be 0 or 1 per row (not a continuous fraction).
    """
    return compute_layer_support(
        u0=u0,
        theta=theta,
        step1_off_records=e2e_records,
        layer_records=layer_records,
        step1_on_records=e2e_records,  # same source for fallback
        repro_stats=repro_stats,
        tau_rep=tau_rep,
        pct_weights=pct_weights,
    )
