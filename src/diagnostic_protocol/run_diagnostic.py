#!/usr/bin/env python3
"""
run_diagnostic.py
-----------------
CLI entry point for the io_uring latency diagnostic protocol (Step0 → Step3).

Usage examples:
  # Step0 only (base_exp sweep)
  python run_diagnostic.py \\
    --step0-dir logs/base_exp/sweep_20260221_135538 \\
    --steps 0 --output-dir analysis/diagnostic_protocol/intermediate

  # Step0 + Step1 + Step2 for Case1; Step3 requires --interv-dir/--interv-csv
  python run_diagnostic.py \\
    --step0-dir logs/base_exp/sweep_20260221_135538 \\
    --step1-dir logs/case_exp/sweep_20260228_000935/case1 \\
    --steps 0,1,2 --output-dir analysis/diagnostic_protocol/intermediate

  # Step0–Step3 with intervention log directory (Case1 iopoll, min_complete sweep)
  python run_diagnostic.py \\
    --step0-dir logs/base_exp/sweep_20260221_135538 \\
    --step1-dir logs/case_exp/sweep_20260228_000935/case1 \\
    --interv-dir min_complete:1:logs/case1_interv/sweep_20260301_000000/case1_iopoll_interv \\
    --steps 0,1,2,3 --output-dir analysis/diagnostic_protocol/intermediate

  # Step0–Step3 with intervention CSV (Case2 sqpoll, sq_thread_cpu sweep; fixed_sqp=2)
  python run_diagnostic.py \\
    --step0-dir logs/base_exp/sweep_20260221_135538 \\
    --step1-dir logs/case_exp/sweep_20260228_000935/case2 \\
    --interv-dir sq_thread_cpu:2:logs/case2_interv/sweep_20260301_000000/case2_sqpoll_interv:2 \\
    --steps 0,1,2,3 --output-dir analysis/diagnostic_protocol/intermediate

  # Filter to specific theta (e.g. Case1 only)
  python run_diagnostic.py \\
    --step0-dir logs/base_exp/sweep_20260221_135538 \\
    --theta "write:128:4:1:2" \\
    --steps 0 --output-dir analysis/diagnostic_protocol/intermediate
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Ensure artifact/src is on sys.path when running as a script
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent          # artifact/src/diagnostic_protocol/
_SRC = _HERE.parent                               # artifact/src/
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from diagnostic_protocol.data.loader import (  # noqa: E402
    load_raw_logs_from_dir,
    load_case_exp_e2e,
    load_case_exp_layer_records,
    load_intervention_csv,
    load_interv_logs_from_dir,
)
from diagnostic_protocol.data.schema import ConditionKey  # noqa: E402
from diagnostic_protocol.step0.pairwise import (  # noqa: E402
    compute_pairwise_diffs,
)
from diagnostic_protocol.step0.reproducibility import (  # noqa: E402
    compute_step0_for_theta,
    compute_reproducibility,
)
from diagnostic_protocol.step0.tau_estimator import (  # noqa: E402
    estimate_tau_eff,
    estimate_pooled_baseline,
)
from diagnostic_protocol.step0.structure import find_best_structure  # noqa: E402
from diagnostic_protocol.step0.attention import (  # noqa: E402
    compute_all_pair_attention,
    compute_theta_attention_label,
)
from diagnostic_protocol.step1.validity import compute_step1_validity  # noqa: E402
from diagnostic_protocol.step1.support import compute_layer_support  # noqa: E402
from diagnostic_protocol.step1.structure import classify_layer_support  # noqa: E402
from diagnostic_protocol.step1.association_quality import (  # noqa: E402
    compute_step1_association_quality,
)
from diagnostic_protocol.step2.scope import compute_scope  # noqa: E402
from diagnostic_protocol.step2.focus import compute_focus  # noqa: E402
from diagnostic_protocol.step2.search_layer import compute_search_layers  # noqa: E402
from diagnostic_protocol.step2.candidates import generate_candidates  # noqa: E402
from diagnostic_protocol.report.markdown import (  # noqa: E402
    build_theta_report,
    build_full_report,
)
from diagnostic_protocol.report.json_export import (  # noqa: E402
    build_theta_json,
    export_json,
    export_step0_compare_csv,
)
from diagnostic_protocol.step3.validity import compute_step3_validity  # noqa: E402
from diagnostic_protocol.step3.response_metrics import (  # noqa: E402
    build_Tc,
    build_Tc_local,
    compute_response_profile,
    summarize_response,
)
from diagnostic_protocol.step3.classification import assign_response_label  # noqa: E402


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------
def _scalar(v):
    """Extract scalar from params.json values that may be `{"value": X, "_comment": ...}`."""
    if isinstance(v, dict):
        return v.get("value", v)
    return v


def _str_policy(v, key: str = "policy") -> str:
    if isinstance(v, dict):
        return str(v.get(key, v.get("default", "non_reproducible")))
    return str(v)


def _clean_dict(d: dict) -> dict:
    """Remove _comment keys from a per-percentile dict."""
    return {k: v for k, v in d.items() if not k.startswith("_")}


def load_params(config_path: Optional[str] = None) -> dict:
    default_config = _HERE / "config" / "params.json"
    path = Path(config_path) if config_path else default_config
    with open(path) as f:
        raw = json.load(f)

    # Load Appendix A parameters from params_appendix.json (same directory as params.json).
    # Falls back to hardcoded defaults when the file is absent.
    appendix_path = path.parent / "params_appendix.json"
    if appendix_path.exists():
        with open(appendix_path) as f:
            raw_app = json.load(f)
    else:
        raw_app = {}

    # --- Tier 1: paper §4 primary thresholds (params.json) ---
    p = {}
    p["tau_p"]     = _clean_dict(raw.get("tau_p", {}))
    p["tau_p_rel"] = _clean_dict(raw.get("tau_p_rel", {}))
    tau_rep_raw    = raw.get("tau_rep", 0.6)
    p["tau_rep"]   = float(_scalar(tau_rep_raw))
    p["omega_p"]   = _clean_dict(raw.get("omega_p", {}))
    # diff_metric controls how pairwise latency differences are expressed in Step 0.
    #
    # Scope and limitations of each option:
    #   "abs"  (default) — absolute gap |Δ_abs| [μs].  All reported evaluation results
    #                      are produced with this setting.  The variability-aware
    #                      threshold τ_p^{eff} (tau_policy=uncertainty_aware) is
    #                      calibrated in absolute units [μs] and applies correctly.
    #   "rel"  — relative gap |Δ_rel| = |Δ_abs| / lat_b.  The per-run admission gate
    #            in compute_reproducibility() is implemented and unit-correct.  However,
    #            the variability-aware τ_p^{eff} estimator (tau_estimator.py) operates
    #            in absolute units [μs] only; rel-side tau_eff is NOT adaptively
    #            estimated and falls back to the fixed tau_p_rel value from params.json.
    #            Use for exploratory analysis only — not for reproducing reported results.
    #   "both" — both abs and rel criteria must be satisfied simultaneously.  The abs
    #            side uses tau_eff; the rel side falls back to fixed tau_p_rel (same
    #            caveat as "rel" above).
    p["diff_metric"] = _str_policy(raw.get("diff_metric", "abs"))
    p["tau_G"]       = float(_scalar(raw.get("tau_G", 0.5)))
    p["tau_delta_G"] = float(_scalar(raw.get("tau_delta_G", 0.2)))

    # Step 3 intervention thresholds
    p["tau_R"]       = float(_scalar(raw.get("tau_R",       0.10)))
    p["tau_delta_R"] = float(_scalar(raw.get("tau_delta_R", 0.15)))
    p["tau_cov"]     = float(_scalar(raw.get("tau_cov",     0.30)))

    # --- Appendix A.1.4: uncertainty-aware τ_p estimation (params_appendix.json) ---
    p["tau_policy"]           = _str_policy(raw_app.get("tau_policy", "fixed"), key="policy")
    p["tau_min_runs_for_local"] = 5  # implementation constant; not a diagnostic threshold
    p["tau_resolution_floor"] = _clean_dict(raw_app.get("tau_resolution_floor", {}))
    p["tau_pooled_grouping"]  = _str_policy(raw_app.get("tau_pooled_grouping", "op_pct"), key="policy")

    # --- Appendix A.2.3: null-permutation threshold calibration (params_appendix.json) ---
    p["phi_null_B"]                     = int(_scalar(raw_app.get("phi_null_B", 1000)))
    p["phi_null_quantile_beta"]         = float(_scalar(raw_app.get("phi_null_quantile_beta", 0.95)))
    p["delta_null_quantile_beta_delta"] = float(_scalar(raw_app.get("delta_null_quantile_beta_delta", 0.90)))
    p["phi_floor"]                      = float(_scalar(raw_app.get("phi_floor", 0.0)))
    p["delta_floor"]                    = float(_scalar(raw_app.get("delta_floor", 0.0)))
    seed_raw = raw_app.get("phi_random_seed")
    p["phi_random_seed"] = seed_raw.get("value") if isinstance(seed_raw, dict) else seed_raw

    return p


# ---------------------------------------------------------------------------
# Theta filter
# ---------------------------------------------------------------------------
def parse_theta_filter(s: str) -> ConditionKey:
    """
    Parse "op:bs_kb:batch:uthr:sqp" → ConditionKey.
    Example: "write:128:4:1:2"
    """
    parts = s.strip().split(":")
    if len(parts) != 5:
        raise argparse.ArgumentTypeError(
            f"--theta must be 'op:bs_kb:batch:uthr:sqp', got: {s!r}"
        )
    op, bs_kb, batch, uthr, sqp = parts
    return ConditionKey(
        op=op,
        bs_kb=int(bs_kb),
        batch=int(batch),
        uthr=int(uthr),
        sqp=int(sqp),
    )


# ---------------------------------------------------------------------------
# Core per-theta Step0 runner
# ---------------------------------------------------------------------------
def _run_step0_with_tau(
    pair_diff,
    tau_abs: dict,
    tau_rel,
    params: dict,
) -> dict:
    """Internal: run Step0 reproducibility + structure for a given tau_abs/tau_rel.

    ``pair_diff`` must already be projected to a single theta condition via
    ``compute_pairwise_diffs(all_records, theta)`` before this function is called.
    θ-filtering is performed upstream in ``run_step0``; this function has no
    awareness of theta itself.
    """
    tau_rep = params["tau_rep"]
    pct_weights = {str(k): v for k, v in params["omega_p"].items()}
    diff_metric = params.get("diff_metric", "abs")

    repro_stats, u0 = compute_step0_for_theta(
        pair_diff, tau_abs, tau_rep,
        diff_metric=diff_metric, tau_rel=tau_rel,
    )
    structure_result = find_best_structure(
        repro_stats, pct_weights,
        pair_diff=pair_diff,
        params=params,
    )
    attention_result = compute_all_pair_attention(repro_stats, u0, pct_weights=pct_weights)
    # Derive reference_modes from structure: M_plus is the slow/deviating set;
    # its complement is the reference (fast) side — used to filter attention
    # to cross-boundary pairs only, ignoring within-slow-group differences.
    m_plus = set(structure_result.get("M_plus") or [])
    all_in_structure = set(structure_result.get("modes") or [])
    reference_modes_for_attn = (all_in_structure - m_plus) if m_plus else None
    theta_attention_label = compute_theta_attention_label(
        attention_result, u0, reference_modes=reference_modes_for_attn
    )
    return {
        "repro_stats":           repro_stats,
        "u0":                    u0,
        "structure_result":      structure_result,
        "attention_result":      attention_result,
        "theta_attention_label": theta_attention_label,
        "tau_rep":               tau_rep,
    }


def run_step0(
    theta: ConditionKey,
    all_records,
    params: dict,
    pooled_baseline: Optional[dict] = None,
) -> dict:
    """
    Run Step0 for a single theta condition, respecting params["tau_policy"]:

      "fixed"             — use params["tau_p"] as-is
      "uncertainty_aware" — use τ_p^{eff}(θ) = max(τ_base, b_p, τ_res)
      "compare"           — run both policies; main result is uncertainty_aware,
                            fixed result stored in out["compare"]["fixed"]

    The effective-threshold computation uses τ_p^{eff}(θ) = max(τ_base, b_p, τ_res).
    """
    tau_policy = params.get("tau_policy", "fixed")
    diff_metric = params.get("diff_metric", "abs")
    tau_abs_fixed = {str(k): v for k, v in params["tau_p"].items()}
    tau_rel_fixed = (
        {str(k): v for k, v in params["tau_p_rel"].items()} if diff_metric != "abs" else None
    )

    pair_diff = compute_pairwise_diffs(all_records, theta)

    # ---- fixed tau ----
    # pair_diff is already filtered to this theta by compute_pairwise_diffs() above.
    if tau_policy == "fixed":
        out = _run_step0_with_tau(pair_diff, tau_abs_fixed, tau_rel_fixed, params)
        out["pair_diff"] = pair_diff
        out["tau_meta"] = {
            pct: {
                "tau_source": "template",
                "tau_base": tau_abs_fixed.get(pct, 0.0),
                "tau_uncertainty": 0.0,
                "tau_res": 0.0,
                "tau_eff": tau_abs_fixed.get(pct, 0.0),
                "n_runs": 0,
                "low_confidence_flag": False,
            }
            for pct in tau_abs_fixed
        }
        out["tau_policy_used"] = "fixed"
        return out

    # ---- uncertainty_aware tau (τ_p^{eff}) ----
    tau_est = estimate_tau_eff(pair_diff, all_records, theta, params, pooled_baseline)
    tau_abs_eff = tau_est.tau_eff
    # tau_eff is always abs-based (IQR of latency_us [μs]); mixing abs and rel
    # units in the max() is not meaningful.  For diff_metric="rel" or "both",
    # tau_rel is NOT adaptively estimated and remains fixed at the config value
    # (tau_p_rel).  The reported evaluation uses diff_metric="abs" exclusively.
    tau_rel_eff = tau_rel_fixed

    out = _run_step0_with_tau(pair_diff, tau_abs_eff, tau_rel_eff, params)
    out["pair_diff"] = pair_diff
    out["tau_meta"] = tau_est.meta
    out["tau_policy_used"] = "uncertainty_aware"

    if tau_policy == "compare":
        fixed_out = _run_step0_with_tau(
            pair_diff, tau_abs_fixed, tau_rel_fixed, params
        )
        out["compare"] = {
            "fixed": {
                "u0":                    fixed_out["u0"],
                "u0_size":               len(fixed_out["u0"]),
                "structure_label":       fixed_out["structure_result"].get("label", "—"),
                "theta_attention_label": fixed_out["theta_attention_label"],
            },
            "uncertainty_aware": {
                "u0_size":               len(out["u0"]),
                "structure_label":       out["structure_result"].get("label", "—"),
                "theta_attention_label": out["theta_attention_label"],
            },
        }
        # Newly admitted / dropped vs fixed
        u0_fixed = fixed_out["u0"]
        u0_eff = out["u0"]
        out["compare"]["newly_admitted"] = sorted(u0_eff - u0_fixed)
        out["compare"]["dropped"]        = sorted(u0_fixed - u0_eff)

    return out


# ---------------------------------------------------------------------------
# Core per-theta Step1 runner
# ---------------------------------------------------------------------------
def run_step1(
    theta: ConditionKey,
    step0_data: dict,
    step1_off_records,
    layer_records,
    step1_on_records,
    params: dict,
) -> dict:
    tau_abs = {str(k): v for k, v in params["tau_p"].items()}
    tau_rep = params["tau_rep"]
    tau_G = params["tau_G"]
    tau_delta_G = params["tau_delta_G"]
    pct_weights = {str(k): v for k, v in params["omega_p"].items()}
    diff_metric = params.get("diff_metric", "abs")
    tau_rel = {str(k): v for k, v in params["tau_p_rel"].items()} if diff_metric != "abs" else None

    # Use tau_eff from Step 0 (max(tau_base, b_p(theta), tau_res)).
    # Falls back to tau_abs (= tau_base) when tau_meta is unavailable.
    tau_meta = step0_data.get("tau_meta", {})
    tau_eff = {
        pct: meta.get("tau_eff", tau_abs.get(pct, 0.0))
        for pct, meta in tau_meta.items()
    } if tau_meta else tau_abs

    u0 = step0_data["u0"]
    repro_stats = step0_data["repro_stats"]

    # --- Trace-off preservation check (existing) ---
    validity_result = compute_step1_validity(
        u0=u0,
        step1_off_records=step1_off_records,
        theta=theta,
        tau_abs=tau_eff,          # use tau_eff, consistent with Step 0
        tau_rep=tau_rep,
        diff_metric=diff_metric,
        tau_rel=tau_rel,
    )
    u0 = validity_result["U0"]

    # --- Trace-on e2e preservation check ---
    # Evaluates whether the Step-0 admitted end-to-end mode relations remain
    # reproducible under trace-on conditions.  Failure → Invalid.
    # Uses tau_eff (same basis as Step 0 and trace-off check).
    on_pair_diff = compute_pairwise_diffs(step1_on_records, theta)
    step1_on_repro = compute_reproducibility(
        on_pair_diff, tau_eff, tau_rep,
        diff_metric=diff_metric, tau_rel=tau_rel,
    )
    rho_on_vals = [
        step1_on_repro.get((ma, mb), {}).get(pct, {}).get("rho_rep", 0.0)
        for (ma, mb, pct) in u0
    ]
    rho_bar_on = statistics.mean(rho_on_vals) if rho_on_vals else 0.0
    K_on = 1.0 - rho_bar_on
    is_invalid_on = K_on > (1.0 - tau_rep)

    # Augment validity_result with trace-on stats
    validity_result["rho_bar1on"] = rho_bar_on
    validity_result["K_on"] = K_on
    validity_result["is_invalid_on"] = is_invalid_on
    validity_result["k_threshold"] = 1.0 - tau_rep
    if is_invalid_on:
        validity_result["warnings"].append(
            f"K_on={K_on:.3f} > 1 - tau_rep = {1.0 - tau_rep:.3f}: "
            "trace-on e2e preservation check failed. Step1 labeled Invalid."
        )

    # --- Layer support (per-pair gate also uses step1_on_repro) ---
    layer_support = compute_layer_support(
        u0=u0,
        theta=theta,
        step1_off_records=step1_off_records,
        layer_records=layer_records,
        step1_on_records=step1_on_records,
        repro_stats=repro_stats,
        tau_rep=tau_rep,
        pct_weights=pct_weights,
        step1_on_repro=step1_on_repro,
    )

    # --- Layer structure classification ---
    G_c = {layer: data["G_a"] for layer, data in layer_support.items()}
    support_structure = classify_layer_support(
        G_c=G_c,
        tau_G=tau_G,
        tau_delta_G=tau_delta_G,
        is_invalid_off=validity_result["is_invalid_off"],
        is_invalid_on=is_invalid_on,
    )

    return {
        "validity_result":   validity_result,
        "layer_support":     layer_support,
        "support_structure": support_structure,
        "u0":                u0,
        "association_quality": None,  # populated by caller after run_step1()
    }


# ---------------------------------------------------------------------------
# Core per-theta Step3 runner
# ---------------------------------------------------------------------------
def run_step3(
    theta: ConditionKey,
    step0_data: dict,
    step2_data: dict,
    interv_by_handle: Dict[str, Tuple[int, List]],
    params: dict,
) -> dict:
    """
    Run Step3 for a single theta condition.

    For every Step-2 candidate whose handle appears in ``interv_by_handle``:
      1. Build T_c(θ)
      2. Validate at v0
      3. Compute response profile R_c^(v) over all tested handle values
      4. Summarise (ΔR_c, R_cov_c, R_c*, v_c*)
      5. Assign label (Supported / Partially supported / Refuted / Inconclusive)

    Parameters
    ----------
    interv_by_handle : {handle_name: (v0, List[InterventionRecord])}
                     As produced by the --interv-csv CLI parsing in main().

    Returns
    -------
    {
        "candidate_results": [
            {
                "candidate":        dict,
                "handle":             str,
                "v0":               int | None,
                "T_c":              list | None,
                "validity":         dict | None,
                "response_profile": {v: dict} | None,
                "summary":          {delta_R, R_cov, R_star, v_star} | None,
                "outcome":          {v_star, R_star, label},
                "skipped":          bool,
                "skip_reason":      str | None,
            },
            ...
        ]
    }
    """
    u0 = step0_data["u0"]
    pct_weights = {str(k): v for k, v in params["omega_p"].items()}
    tau_abs   = {str(k): v for k, v in params["tau_p"].items()}
    tau_rep   = params["tau_rep"]
    tau_R       = params.get("tau_R",       0.10)
    tau_delta_R = params.get("tau_delta_R", 0.15)
    tau_cov     = params.get("tau_cov",     0.30)

    # Use tau_eff from Step 0 for gap-elimination check (R_cov gate).
    # Falls back to tau_abs (= tau_base) when tau_meta is unavailable.
    tau_meta = step0_data.get("tau_meta", {})
    tau_eff: Dict[str, float] = (
        {pct: meta.get("tau_eff", tau_abs.get(pct, 0.0))
         for pct, meta in tau_meta.items()}
        if tau_meta else tau_abs
    )

    candidates = step2_data.get("candidates", [])
    candidate_results = []

    for cand in candidates:
        handle = cand.get("handle", "")
        interv_info = interv_by_handle.get(handle)

        if interv_info is None:
            candidate_results.append({
                "candidate":  cand,
                "handle":     handle,
                "v0":         None,
                "T_c":        None,
                "validity":   None,
                "response_profile": None,
                "summary":    None,
                "outcome":    {"v_star": None, "R_star": None, "label": "Inconclusive"},
                "skipped":    True,
                "skip_reason": f"No intervention data provided for handle '{handle}'",
            })
            continue

        v0, records = interv_info
        theta_records = [r for r in records if r.theta == theta]

        if not theta_records:
            candidate_results.append({
                "candidate":  cand,
                "handle":     handle,
                "v0":         v0,
                "T_c":        None,
                "validity":   None,
                "response_profile": None,
                "summary":    None,
                "outcome":    {"v_star": None, "R_star": None, "label": "Inconclusive"},
                "skipped":    True,
                "skip_reason": f"No intervention records for theta {theta}",
            })
            continue

        # Build T_c
        Tc = build_Tc(cand, u0)
        if not Tc:
            candidate_results.append({
                "candidate":  cand,
                "handle":     handle,
                "v0":         v0,
                "T_c":        [],
                "validity":   None,
                "response_profile": None,
                "summary":    None,
                "outcome":    {"v_star": None, "R_star": None, "label": "Inconclusive"},
                "skipped":    True,
                "skip_reason": "T_c is empty: no U0 pairs match candidate target_modes + focus_tags",
            })
            continue

        # Validity check at v0
        v0_records = [r for r in theta_records if r.handle_value == v0]
        validity = compute_step3_validity(
            Tc=Tc,
            v0_records=v0_records,
            theta=theta,
            tau_abs=tau_eff,
            tau_rep=tau_rep,
        )

        if validity["is_invalid"]:
            candidate_results.append({
                "candidate":  cand,
                "handle":     handle,
                "v0":         v0,
                "T_c":        [[list(pair), pct, sign] for (pair, pct, sign) in Tc],
                "validity":   validity,
                "response_profile": None,
                "summary":    None,
                "outcome":    {"v_star": None, "R_star": None, "label": "Invalid"},
                "skipped":    False,
                "skip_reason": None,
            })
            continue

        # Compute response profile
        response_profile, gap_fracs = compute_response_profile(
            Tc=Tc,
            interv_records=theta_records,
            theta=theta,
            v0=v0,
            pct_weights=pct_weights,
            tau_p=tau_eff,
        )

        if not response_profile:
            candidate_results.append({
                "candidate":  cand,
                "handle":     handle,
                "v0":         v0,
                "T_c":        [[list(pair), pct, sign] for (pair, pct, sign) in Tc],
                "validity":   validity,
                "response_profile": {},
                "summary":    None,
                "local_readout": None,
                "outcome":    {"v_star": None, "R_star": None, "label": "Inconclusive"},
                "skipped":    True,
                "skip_reason": "Response profile empty: no handle value had complete data for T_c",
            })
            continue

        # Summarise (with gap-elimination gate on R_cov)
        summary = summarize_response(response_profile, tau_R, tau_cov_gap=tau_cov,
                                     gap_elim_fracs=gap_fracs)

        # Classify
        label = assign_response_label(
            delta_R=summary["delta_R"],
            R_cov=summary["R_cov"],
            R_star=summary["R_star"],
            tau_delta_R=tau_delta_R,
            tau_cov=tau_cov,
            tau_R=tau_R,
        )

        # Optional target-local readout
        local_readout: Optional[dict] = None
        Tc_local = build_Tc_local(cand, Tc)
        if Tc_local:
            local_profile, local_gap_fracs = compute_response_profile(
                Tc=Tc_local,
                interv_records=theta_records,
                theta=theta,
                v0=v0,
                pct_weights=pct_weights,
                tau_p=tau_eff,
            )
            if local_profile:
                local_summary = summarize_response(local_profile, tau_R, tau_cov_gap=tau_cov,
                                                   gap_elim_fracs=local_gap_fracs)
                local_readout = {
                    "actuated_modes": cand.get("actuated_modes", []),
                    "T_c_local": [[list(pair), pct, sign] for (pair, pct, sign) in Tc_local],
                    "response_profile": {v: entry for v, entry in local_profile.items()},
                    "summary": {
                        "delta_R": local_summary["delta_R"],
                        "R_cov":   local_summary["R_cov"],
                        "R_star":  local_summary["R_star"],
                        "v_star":  local_summary["v_star"],
                    },
                }

        candidate_results.append({
            "candidate":  cand,
            "handle":     handle,
            "v0":         v0,
            "T_c":        [[list(pair), pct, sign] for (pair, pct, sign) in Tc],
            "validity":   validity,
            "response_profile": {
                v: entry for v, entry in response_profile.items()
            },
            "summary": {
                "delta_R": summary["delta_R"],
                "R_cov":   summary["R_cov"],
                "R_star":  summary["R_star"],
                "v_star":  summary["v_star"],
            },
            "local_readout": local_readout,
            "outcome": {
                "v_star": summary["v_star"],
                "R_star": summary["R_star"],
                "label":  label,
            },
            "skipped":    False,
            "skip_reason": None,
        })

    return {
        "candidate_results": candidate_results,
        "k_threshold":  1.0 - tau_rep,
        "tau_delta_R":  tau_delta_R,
        "tau_R":        tau_R,
        "tau_cov":      tau_cov,
    }


# ---------------------------------------------------------------------------
# Core per-theta Step2 runner
# ---------------------------------------------------------------------------
def run_step2(
    theta: ConditionKey,
    step0_data: dict,
    step1_data: dict,
) -> dict:
    structure = step0_data["structure_result"]
    support_struct = step1_data["support_structure"]
    theta_attention_label = step0_data["theta_attention_label"]

    # Derive observed mode set from U0 up-front (needed by both compute_scope
    # and generate_candidates; must be computed before either call).
    u0_modes: list = sorted({
        m
        for (a, b, _) in step0_data.get("u0", set())
        for m in (a, b)
    }) or None

    # Scope
    # Pass u0_modes so fast-dominant complement is bounded to observed modes only
    scope_result = compute_scope(
        M_plus=structure.get("M_plus", []),
        mode_structure_label=structure.get("label", "mixed/weak"),
        polarity=structure.get("polarity", "mixed-polarity"),
        all_modes=u0_modes,
    )

    # Focus
    focus_tags, focus_warnings = compute_focus(theta_attention_label)

    # Search layers
    search_layers, search_layer_warnings = compute_search_layers(
        support_label=support_struct.get("label", "Unresolved"),
        dominant_layer=support_struct.get("dominant_layer"),
        top_layers=support_struct.get("top_layers", []),
    )

    # Generate candidates
    theta_label = (
        f"{theta.op}_{theta.bs_kb}KB_batch{theta.batch}_uthr{theta.uthr}_sqp{theta.sqp}"
    )
    candidates = generate_candidates(
        families=scope_result["families"],
        focus_tags=focus_tags,
        search_layers=search_layers,
        target_modes=scope_result["target_modes"],
        all_modes=u0_modes,
        theta_label=theta_label,
        shared_families=scope_result.get("shared_families", []),
    )

    return {
        "scope_result":          scope_result,
        "focus_tags":            focus_tags,
        "search_layers":         search_layers,
        "candidates":            candidates,
        "focus_warnings":        focus_warnings,
        "search_layer_warnings": search_layer_warnings,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="io_uring latency diagnostic protocol (Step0→Step3)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--step0-dir", required=True,
        help="Path to base_exp sweep directory containing round_N_*.log files.",
    )
    parser.add_argument(
        "--step1-dir", default=None,
        help="Path to case_exp case directory (containing ftrace_off/on logs + .trace dirs).",
    )
    parser.add_argument(
        "--interv-csv",
        action="append",
        default=[],
        metavar="HANDLE:V0:CSV_PATH",
        dest="interv_csvs",
        help=(
            "Intervention sweep CSV for one handle (Step 3). "
            "Format: handle_name:v0_value:csv_path  "
            "e.g. --interv-csv min_complete:4:/path/sweep.csv  "
            "Repeat this flag for each handle to be evaluated."
        ),
    )
    parser.add_argument(
        "--interv-dir",
        action="append",
        default=[],
        metavar="HANDLE:V0:DIR_PATH[:FIXED_SQP]",
        dest="interv_dirs",
        help=(
            "Intervention sweep log directory for one handle (Step 3). "
            "Format: handle_name:v0_value:dir_path[:fixed_sqp]  "
            "e.g. --interv-dir min_complete:1:logs/.../case1_iopoll_interv2  "
            "     --interv-dir sq_thread_cpu:2:logs/.../case2_sqpoll_interv:2  "
            "fixed_sqp overrides theta.sqp for all records (use for sq_thread_cpu sweeps). "
            "Repeat this flag for each handle to be evaluated."
        ),
    )
    parser.add_argument(
        "--config", default=None,
        help="Path to params.json config file. Defaults to config/params.json.",
    )
    parser.add_argument(
        "--output-dir", default="analysis/diagnostic_protocol/intermediate",
        help="Directory to write output files.",
    )
    parser.add_argument(
        "--steps", default="0",
        help="Comma-separated steps to run: e.g. '0', '0,1', '0,1,2'.",
    )
    parser.add_argument(
        "--theta",
        type=parse_theta_filter, default=None,
        help="Filter to single theta: 'op:bs_kb:batch:uthr:sqp' e.g. 'write:128:4:1:2'.",
    )
    parser.add_argument(
        "--report-title", default="io_uring Diagnostic Protocol Report",
    )
    parser.add_argument(
        "--diff-metric", default=None, choices=["abs", "rel", "both"],
        help="Override diff_metric from params.json. "
             "'abs' (paper primary, |Δ_abs| >= tau_p [us]): all reported results use this. "
             "'rel' / 'both': admission gate is implemented but tau_eff remains fixed at "
             "tau_p_rel (abs-based adaptive estimation not applied); exploratory use only.",
    )
    parser.add_argument(
        "--tau-policy", default=None, choices=["fixed", "uncertainty_aware", "compare"],
        help="τ_p estimation policy for Step0 admission (overrides params.json tau_policy). "
             "'fixed': use params.json tau_p as-is. "
             "'uncertainty_aware': use τ_p^{eff}=max(τ_base, b_p, τ_res). "
             "'compare': run both and output comparison summary.",
    )
    parser.add_argument(
        "--tau-rep", default=None, type=float,
        help="Override tau_rep from params.json (Step0 U0 gate, Step1 validity, Step3 validity).",
    )
    parser.add_argument(
        "--tau-G", dest="tau_G", default=None, type=float,
        help="Override tau_G from params.json (Step1 layer support: minimum G_a for 'strong' layer).",
    )
    parser.add_argument(
        "--tau-delta-G", dest="tau_delta_G", default=None, type=float,
        help="Override tau_delta_G from params.json (Step1 layer support: minimum gap for Single-dominant).",
    )
    parser.add_argument(
        "--tau-R", dest="tau_R", default=None, type=float,
        help="Override tau_R from params.json (Step3: minimum R_c^(v) for meaningful reduction).",
    )
    parser.add_argument(
        "--tau-delta-R", dest="tau_delta_R", default=None, type=float,
        help="Override tau_delta_R from params.json (Step3: minimum ΔR_c for diagnostic activity).",
    )
    parser.add_argument(
        "--tau-cov", dest="tau_cov", default=None, type=float,
        help="Override tau_cov from params.json (Step3: minimum R_cov_c for Supported label).",
    )
    parser.add_argument(
        "--omega-p-profile", dest="omega_p_profile", default=None,
        choices=["uniform", "default", "tail-heavy"],
        help="Sensitivity analysis shortcut: override the omega_p weight profile from params.json "
             "without editing the config file. "
             "'uniform'=all 1.0, 'tail-heavy'=p99×2 p99.9×2, 'default'=no change. "
             "Paper primary setting uses the values in params.json directly.",
    )

    args = parser.parse_args(argv)

    steps_to_run = {int(s.strip()) for s in args.steps.split(",")}

    # Validate step dependencies upfront and warn before doing any work.
    # Step N requires all steps 0..N-1 to also be in steps_to_run because
    # each step feeds its output into the next as a prerequisite.
    for step, prereq in [(1, 0), (2, 1), (3, 2)]:
        if step in steps_to_run and prereq not in steps_to_run:
            print(
                f"WARNING: --steps includes {step} but not {prereq}. "
                f"Step {step} requires Step {prereq} output and will be skipped.",
                file=sys.stderr,
            )
            steps_to_run.discard(step)

    params = load_params(args.config)
    if args.diff_metric is not None:
        params["diff_metric"] = args.diff_metric
    if args.tau_policy is not None:
        params["tau_policy"] = args.tau_policy
    if args.tau_rep is not None:
        params["tau_rep"] = args.tau_rep
    if args.tau_G is not None:
        params["tau_G"] = args.tau_G
    if args.tau_delta_G is not None:
        params["tau_delta_G"] = args.tau_delta_G
    if args.tau_R is not None:
        params["tau_R"] = args.tau_R
    if args.tau_delta_R is not None:
        params["tau_delta_R"] = args.tau_delta_R
    if args.tau_cov is not None:
        params["tau_cov"] = args.tau_cov
    if args.omega_p_profile == "uniform":
        params["omega_p"] = {k: 1.0 for k in params["omega_p"]}
    elif args.omega_p_profile == "tail-heavy":
        params["omega_p"] = {
            k: v * 2.0 if k in ("99", "99.9") else v
            for k, v in params["omega_p"].items()
        }
    tau_policy = params["tau_policy"]
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[step0] Loading raw logs from {args.step0_dir} ...")
    all_records = load_raw_logs_from_dir(args.step0_dir, pattern="round_*.log")
    print(f"        Loaded {len(all_records)} RunRecords.")

    if not all_records:
        print("ERROR: No records loaded. Check --step0-dir and log file naming.", file=sys.stderr)
        sys.exit(1)

    thetas = sorted({r.theta for r in all_records})
    if args.theta:
        thetas = [t for t in thetas if t == args.theta]
        if not thetas:
            print(f"ERROR: --theta {args.theta} not found in loaded records.", file=sys.stderr)
            sys.exit(1)
    print(f"        Distinct theta conditions: {len(thetas)}")

    # Pre-compute pooled baseline once before the per-theta loop (Level 2 fallback
    # for uncertainty-aware τ_p estimation when local run count is insufficient).
    # Computing it here avoids re-scanning all_records on every theta iteration (O(N) vs O(N²)).
    pooled_baseline: Optional[dict] = None
    if tau_policy in ("uncertainty_aware", "compare"):
        print(f"[step0] Estimating pooled noise baseline (tau_policy={tau_policy}) ...")
        pooled_baseline = estimate_pooled_baseline(all_records, params)
        print(f"        Done. Pooled baseline pcts: { {k: round(v,2) for k,v in pooled_baseline.items()} }")
    step1_off_records = []
    step1_on_records = []
    layer_records = []

    # Association quality (always computed when step1_dir is given)
    association_quality: Optional[dict] = None

    if 1 in steps_to_run or 2 in steps_to_run:
        if args.step1_dir:
            print(f"[step1] Loading case_exp data from {args.step1_dir} ...")
            step1_off_records = load_case_exp_e2e(args.step1_dir, trace_state="off")
            step1_on_records = load_case_exp_e2e(args.step1_dir, trace_state="on")
            layer_records = load_case_exp_layer_records(args.step1_dir)
            print(
                f"        off={len(step1_off_records)}, on={len(step1_on_records)}, "
                f"layer={len(layer_records)} records."
            )
            print("[step1] Computing association quality ...")
            association_quality = compute_step1_association_quality(args.step1_dir)
            n_scanned = association_quality["n_dirs_scanned"]
            uring_aq = association_quality["layers"].get("uring", {})
            mean_u = uring_aq.get("mean_unmatched")
            total_drop = uring_aq.get("total_dropped", 0)
            print(
                f"        association_quality: {n_scanned} .trace dirs scanned, "
                f"uring mean_unmatched={mean_u:.4%} total_dropped={total_drop}"
                if mean_u is not None
                else f"        association_quality: {n_scanned} .trace dirs scanned "
                     f"(uring: no data)"
            )
        else:
            print(
                "WARNING: --step1-dir not provided. "
                "Step1/2 will be skipped.", file=sys.stderr
            )
            steps_to_run.discard(1)
            steps_to_run.discard(2)

    # ── Step 3 intervention data loading ──────────────────────────────────
    # interv_by_handle: {handle_name: (v0, List[InterventionRecord])}
    interv_by_handle: Dict[str, Tuple[int, List]] = {}
    if 3 in steps_to_run or args.interv_csvs:
        for spec in args.interv_csvs:
            try:
                handle, v0_str, csv_path = spec.split(":", 2)
                v0 = int(v0_str)
            except ValueError:
                print(
                    f"ERROR: --interv-csv must be 'handle_name:v0_value:csv_path', got: {spec!r}",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(f"[step3] Loading intervention CSV for handle '{handle}' (v0={v0}): {csv_path}")
            recs = load_intervention_csv(csv_path, handle_col=handle)
            interv_by_handle[handle] = (v0, recs)
            print(f"        Loaded {len(recs)} InterventionRecord(s).")

    if 3 in steps_to_run or args.interv_dirs:
        for spec in args.interv_dirs:
            parts = spec.split(":")
            # Minimum: HANDLE:V0:DIR (3 parts); optional 4th part is FIXED_SQP.
            # DIR_PATH itself may be an absolute path starting with '/', so we
            # split on the first two colons and treat the remainder (minus an
            # optional trailing :FIXED_SQP integer) as the directory path.
            try:
                if len(parts) >= 4 and parts[-1].lstrip("-").isdigit():
                    # Last token is FIXED_SQP
                    fixed_sqp: Optional[int] = int(parts[-1])
                    handle = parts[0]
                    v0 = int(parts[1])
                    dir_path = ":".join(parts[2:-1])
                elif len(parts) >= 3:
                    fixed_sqp = None
                    handle = parts[0]
                    v0 = int(parts[1])
                    dir_path = ":".join(parts[2:])
                else:
                    raise ValueError("expected at least 3 colon-separated fields")
            except (ValueError, IndexError) as exc:
                print(
                    f"ERROR: --interv-dir must be 'handle:v0:dir_path[:fixed_sqp]', "
                    f"got: {spec!r}: {exc}",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(f"[step3] Loading intervention log dir for handle '{handle}' (v0={v0}): {dir_path}")
            recs = load_interv_logs_from_dir(dir_path, handle_name=handle, v0=v0, fixed_sqp=fixed_sqp)
            if handle in interv_by_handle:
                existing_v0, existing_recs = interv_by_handle[handle]
                interv_by_handle[handle] = (existing_v0, existing_recs + recs)
            else:
                interv_by_handle[handle] = (v0, recs)
            print(f"        Loaded {len(recs)} InterventionRecord(s).")

        if not interv_by_handle and 3 in steps_to_run:
            print(
                "WARNING: --steps includes 3 but no --interv-csv or --interv-dir provided. "
                "Step3 will be skipped.", file=sys.stderr
            )
            steps_to_run.discard(3)

    # Per-theta processing
    theta_results_json = []
    theta_report_sections = []

    for theta in thetas:
        print(f"\n[theta] {theta}")

        step0_data = step1_data = step2_data = step3_data = None

        if 0 in steps_to_run:
            step0_data = run_step0(theta, all_records, params, pooled_baseline)
            u0_size = len(step0_data["u0"])
            struct_label = step0_data["structure_result"]["label"]
            attn_label = step0_data["theta_attention_label"]
            low_conf = any(
                m["low_confidence_flag"]
                for m in step0_data.get("tau_meta", {}).values()
            )
            print(
                f"        Step0: U0={u0_size}, structure={struct_label}, "
                f"attention={attn_label}, tau={step0_data['tau_policy_used']}"
                + (" [LOW CONF]" if low_conf else "")
            )

        if 1 in steps_to_run and step0_data:
            step1_data = run_step1(
                theta=theta,
                step0_data=step0_data,
                step1_off_records=step1_off_records,
                layer_records=layer_records,
                step1_on_records=step1_on_records,
                params=params,
            )
            # Attach association quality (computed once per step1_dir, shared across thetas)
            step1_data["association_quality"] = association_quality
            support_label = step1_data["support_structure"]["label"]
            dominant = step1_data["support_structure"].get("dominant_layer", "—")
            K = step1_data["validity_result"]["K"]
            print(f"        Step1: K={K:.3f}, support={support_label}, dominant={dominant}")

        if 2 in steps_to_run and step0_data and step1_data:
            step2_data = run_step2(theta, step0_data, step1_data)
            n_cands = len(step2_data["candidates"])
            print(f"        Step2: {n_cands} candidate(s) generated.")

        if 3 in steps_to_run and step0_data and step2_data and interv_by_handle:
            step3_data = run_step3(
                theta=theta,
                step0_data=step0_data,
                step2_data=step2_data,
                interv_by_handle=interv_by_handle,
                params=params,
            )
            results = step3_data["candidate_results"]
            n_eval = sum(1 for r in results if not r["skipped"])
            n_skip = sum(1 for r in results if r["skipped"])
            labels = [r["outcome"]["label"] for r in results if not r["skipped"]]
            print(
                f"        Step3: {n_eval} evaluated, {n_skip} skipped. "
                f"Labels: {labels}"
            )

        # Build report sections
        if step0_data:
            section = build_theta_report(
                theta=theta,
                step0_data=step0_data,
                step1_data=step1_data,
                step2_data=step2_data,
                step3_data=step3_data,
            )
            theta_report_sections.append(section)

            theta_json = build_theta_json(
                theta=theta,
                step0_data=step0_data,
                step1_data=step1_data,
                step2_data=step2_data,
                step3_data=step3_data,
            )
            theta_results_json.append(theta_json)

    # Write outputs
    if theta_results_json:
        json_path = out_dir / "diagnostic_results.json"
        json_path.write_text(
            export_json(theta_results_json), encoding="utf-8"
        )
        print(f"\n[output] JSON  → {json_path}")

        report_path = out_dir / "diagnostic_report.md"
        report_path.write_text(
            build_full_report(theta_report_sections, title=args.report_title),
            encoding="utf-8",
        )
        print(f"[output] Report → {report_path}")

        # Step0 compare (only when tau_policy=compare)
        if tau_policy == "compare":
            cmp_csv_path = out_dir / "step0_compare.csv"
            cmp_csv_path.write_text(
                export_step0_compare_csv(theta_results_json), encoding="utf-8"
            )
            print(f"[output] Step0 compare CSV  → {cmp_csv_path}")

    print("\nDone.")


if __name__ == "__main__":
    main()
