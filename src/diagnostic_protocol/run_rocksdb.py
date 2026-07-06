#!/usr/bin/env python3
"""
run_rocksdb_fresh_full.py
--------------------------
RocksDB WAL diagnostic protocol runner (Step0 + Step1 + Step2 + Step3).

Execution flow:
  [Step0-all-theta] Run Step 0 over all 36 conditions × 4 modes sweep data and
                    print a summary table (Phi_max, dPhi, U0, structure label
                    distribution, one-vs-all list) reproducing paper §1.1.
  [Step0-TARGET]    Print detailed Step 0 for bs=16, th=8, vs=16KB (TARGET_THETA).
  [Step1]           Evaluate layer support (G_a) from ftrace data.
  [Step2]           Generate the intervention candidate set.
  [Step3]           Analyse min_complete / taskrun_policy intervention experiments.

Output: printed to stdout (artifact reproduction results).

Key design notes:
  - local_rid: run_idx in the RocksDB sweep CSV is a global sequence number;
    use the within-group appearance order (1-based) as run_id per (mode, theta).
  - attention label: pass the complement of M_plus as reference_modes.
  - Step3: reuses occurrence_counter logic from rocksdb_interv_analysis.py.
  - In the all-theta Step 0, estimate_tau_eff is called individually per condition.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR   = Path(__file__).parent
ARTIFACT_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR.parent))

from diagnostic_protocol.data.schema import (
    ConditionKey, RunRecord,
)
from diagnostic_protocol.step0.pairwise import (
    compute_all_thetas_pairwise, compute_pairwise_diffs,
)
from diagnostic_protocol.step0.reproducibility import compute_reproducibility, compute_U0
from diagnostic_protocol.step0.tau_estimator import estimate_tau_eff, estimate_pooled_baseline
from diagnostic_protocol.step0.structure import find_best_structure
from diagnostic_protocol.step0.attention import (
    compute_all_pair_attention,
    compute_theta_attention_label,
)
from diagnostic_protocol.step1.validity import compute_step1_validity
from diagnostic_protocol.step1.structure import classify_layer_support
from diagnostic_protocol.step1.association_quality import compute_step1_association_quality
from diagnostic_protocol.step2.scope import compute_scope
from diagnostic_protocol.step2.focus import compute_focus
from diagnostic_protocol.step2.search_layer import compute_search_layers
from diagnostic_protocol.step2.candidates import generate_candidates
from diagnostic_protocol.step3.response_metrics import (
    build_Tc, build_Tc_local, compute_response_profile, summarize_response,
)
from diagnostic_protocol.step3.validity import compute_step3_validity
from diagnostic_protocol.step3.classification import assign_response_label
from diagnostic_protocol.report.json_export import (
    build_theta_json,
    export_json,
)
from diagnostic_protocol.report.markdown import (
    build_theta_report,
    build_full_report,
)
from diagnostic_protocol.data.rocksdb_loader import (
    load_sweep_records,
    load_ftrace_records,
    load_min_complete_records,
    load_taskrun_policy_records,
)
from run_diagnostic import load_params

# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------
SWEEP_CSV               = ARTIFACT_DIR / "data" / "rocksdb" / "step0_step1_sweep" / "merged.csv"
FTRACE_DIR              = ARTIFACT_DIR / "data" / "rocksdb" / "step1"
INTERV_MIN_COMPLETE_CSV = ARTIFACT_DIR / "data" / "rocksdb" / "step3_min_complete" / "merged.csv"
INTERV_TASKRUN_POLICY_CSV = ARTIFACT_DIR / "data" / "rocksdb" / "step3_taskrun_policy" / "merged.csv"

# ---------------------------------------------------------------------------
# Target condition
# ---------------------------------------------------------------------------
TARGET_THETA = ConditionKey(op="write", bs_kb=4, batch=16, uthr=8, sqp=16)
URING_MODES  = ["uring", "uring_iopoll", "uring_sqpoll", "uring_sqpoll_iopoll"]

# ---------------------------------------------------------------------------
# Diagnostic parameters
# ---------------------------------------------------------------------------
PERCENTILE_COLS = {
    "50": "p50_us", "90": "p90_us", "95": "p95_us", "99": "p99_us", "99.9": "p999_us"
}
# ---------------------------------------------------------------------------
# RocksDB-specific base thresholds (different scale from microbench params.json)
# ---------------------------------------------------------------------------
TAU_ABS   = {"50": 100.0, "90": 150.0, "95": 200.0, "99": 200.0, "99.9": 300.0}
# All other parameters are loaded from params.json in main().
V0_MIN_COMPLETE   = 0
V0_TASKRUN_POLICY = 0

# Step2 mode aliases
ROCKSDB_TO_CANONICAL = {
    "uring":              "interrupt",
    "uring_iopoll":       "iopoll",
    "uring_sqpoll":       "sqpoll",
    "uring_sqpoll_iopoll": "sqpoll_iopoll",
}
CANONICAL_TO_ROCKSDB = {v: k for k, v in ROCKSDB_TO_CANONICAL.items()}

AVAIL_PCTS = ["50", "90", "95", "99", "99.9"]
EPS = 1e-9  # small constant added to denominators to prevent division by zero

# ---------------------------------------------------------------------------
# Step2: generate candidates with RocksDB mode aliases
# ---------------------------------------------------------------------------
def run_step2_rocksdb(struct_result, support_struct, theta_attention_label, u0=None):
    M_plus_rocksdb = struct_result.get("M_plus", [])
    polarity = struct_result.get("polarity", "mixed-polarity")
    label    = struct_result.get("label", "mixed/weak")

    all_canonical   = [ROCKSDB_TO_CANONICAL[m] for m in URING_MODES if m in ROCKSDB_TO_CANONICAL]
    M_plus_canonical = [ROCKSDB_TO_CANONICAL[m] for m in M_plus_rocksdb if m in ROCKSDB_TO_CANONICAL]

    # all_modes must be the observed mode set from U0 (not all defined modes), so that
    # the fast-dominant complement (slow side = M_c^+) is bounded to observed modes only.
    # This matches run_diagnostic.py which derives u0_modes from step0_data["u0"].
    u0_modes_canonical = sorted({
        ROCKSDB_TO_CANONICAL[m]
        for (a, b, _) in (u0 or set())
        for m in (a, b)
        if m in ROCKSDB_TO_CANONICAL
    }) or all_canonical

    scope_result = compute_scope(
        M_plus=M_plus_canonical,
        mode_structure_label=label,
        polarity=polarity,
        all_modes=u0_modes_canonical,
    )
    focus_tags, focus_warnings = compute_focus(theta_attention_label)
    search_layers, layer_warnings = compute_search_layers(
        support_label=support_struct.get("label", "Unresolved"),
        dominant_layer=support_struct.get("dominant_layer"),
        top_layers=support_struct.get("top_layers", []),
    )
    candidates = generate_candidates(
        families=scope_result["families"],
        focus_tags=focus_tags,
        search_layers=search_layers,
        target_modes=scope_result["target_modes"],
        all_modes=u0_modes_canonical,
        shared_families=scope_result.get("shared_families", []),
    )
    for c in candidates:
        c["target_modes_rocksdb"] = [
            CANONICAL_TO_ROCKSDB.get(m, m) for m in c.get("target_modes", [])
        ]
        c["reference_modes_rocksdb"] = [
            CANONICAL_TO_ROCKSDB.get(m, m) for m in c.get("reference_modes", [])
        ]
    return {
        "scope_result":          scope_result,
        "focus_tags":            focus_tags,
        "search_layers":         search_layers,
        "candidates":            candidates,
        "focus_warnings":        focus_warnings,
        "search_layer_warnings": layer_warnings,
        "all_warnings":          focus_warnings + layer_warnings,
    }


# ---------------------------------------------------------------------------
# Step3: candidate analysis
# ---------------------------------------------------------------------------
def analyze_candidate(candidate, u0, interv_records, v0, tau_abs, tau_rep,
                       tau_r, tau_delta_r, tau_cov, pct_weights):
    Tc = build_Tc(candidate, u0)
    if not Tc:
        return {
            "skipped":    True,
            "skip_reason": "T_c is empty: no pairs in U0 match the candidate's target_modes+focus_tags",
            "candidate": candidate,
            "handle":    candidate.get("handle", ""),
            "v0":        v0,
            "T_c":       [],
            "outcome":   {"v_star": None, "R_star": None, "label": "Inconclusive"},
        }
    v0_records = [r for r in interv_records if r.handle_value == v0]
    validity = compute_step3_validity(
        Tc=Tc, v0_records=v0_records, theta=TARGET_THETA,
        tau_abs=tau_abs, tau_rep=tau_rep,
    )
    response_profile, gap_fracs = compute_response_profile(
        Tc=Tc, interv_records=interv_records, theta=TARGET_THETA,
        v0=v0, pct_weights=pct_weights, tau_p=tau_abs,
    )
    if not response_profile:
        return {
            "skipped":    True,
            "skip_reason": "response profile is empty",
            "candidate": candidate,
            "handle":    candidate.get("handle", ""),
            "v0":        v0,
            "T_c":       [[list(pair), pct, sign] for (pair, pct, sign) in Tc],
            "validity":  validity,
            "outcome":   {"v_star": None, "R_star": None, "label": "Inconclusive"},
        }
    summary = summarize_response(response_profile, tau_r, tau_cov_gap=tau_cov,
                                  gap_elim_fracs=gap_fracs)
    label = assign_response_label(
        delta_R=summary["delta_R"],
        R_cov=summary["R_cov"],
        R_star=summary["R_star"],
        tau_delta_R=tau_delta_r,
        tau_cov=tau_cov,
        tau_R=tau_r,
    )
    Tc_local = build_Tc_local(candidate, Tc)
    local_readout = None
    if Tc_local:
        local_profile, local_gap_fracs = compute_response_profile(
            Tc=Tc_local, interv_records=interv_records, theta=TARGET_THETA,
            v0=v0, pct_weights=pct_weights, tau_p=TAU_ABS,
        )
        if local_profile:
            local_summary = summarize_response(local_profile, tau_r, tau_cov_gap=tau_cov,
                                               gap_elim_fracs=local_gap_fracs)
            local_readout = {
                "actuated_modes": candidate.get("actuated_modes", []),
                "response_profile": local_profile,
                "summary": local_summary,
            }
    return {
        "skipped":          False,
        "candidate":        candidate,
        "handle":           candidate.get("handle", ""),
        "v0":               v0,
        "T_c":              [[list(pair), pct, sign] for (pair, pct, sign) in Tc],
        "validity":         validity,
        "response_profile": {v: entry for v, entry in response_profile.items()},
        "summary": {
            "delta_R": summary["delta_R"],
            "R_cov":   summary["R_cov"],
            "R_star":  summary["R_star"],
            "v_star":  summary["v_star"],
        },
        "outcome": {
            "v_star": summary["v_star"],
            "R_star": summary["R_star"],
            "label":  label,
        },
        "local_readout":    local_readout,
    }


# ---------------------------------------------------------------------------
# Step0 all-theta sweep report
# ---------------------------------------------------------------------------
def _theta_label_rocksdb(theta: ConditionKey) -> str:
    """Human-readable label for a RocksDB condition (batch=bs, uthr=threads, sqp=value_size_kb)."""
    return f"bs={theta.batch}, th={theta.uthr}, vs={theta.sqp}KB"


def run_step0_full_sweep_report(
    all_records: List[RunRecord],
    all_thetas_pw: dict,
    pooled_baseline,
    tau_rep: float,
    pct_weights: dict,
    params: dict,
) -> dict:
    """
    Run Step 0 over all theta conditions (36 conditions) and print a summary.
    Reproduces paper §1.1 (all-theta sweep summary table and one-vs-all condition list).

    Returns:
        {ConditionKey: {"phi", "delta_phi", "label", "polarity",
                        "M_plus", "u0_size", "attention"}}
    """
    all_thetas = sorted(all_thetas_pw.keys(),
                        key=lambda t: (t.batch, t.uthr, t.sqp))
    results: dict = {}

    for theta in all_thetas:
        pair_diff_theta = all_thetas_pw[theta]
        tau_est_theta = estimate_tau_eff(
            pair_diff_theta, all_records, theta, params, pooled_baseline
        )
        tau_abs_theta = tau_est_theta.tau_eff

        repro_theta = compute_reproducibility(
            pair_diff=pair_diff_theta,
            tau_abs=tau_abs_theta,
            tau_rep=tau_rep,
            diff_metric="abs",  # RocksDB: abs-only (paper primary; rel-side tau_eff is not adaptive)
        )
        u0_theta = compute_U0(repro_theta)

        struct_theta = find_best_structure(
            repro_stats=repro_theta,
            pct_weights=pct_weights,
            pair_diff=pair_diff_theta,
            params=params,
        )

        pair_attn_theta = compute_all_pair_attention(repro_theta, u0_theta)
        m_plus_theta = set(struct_theta.get("M_plus") or [])
        ref_modes = (set(URING_MODES) - m_plus_theta) if m_plus_theta else None
        attn_theta = compute_theta_attention_label(
            pair_attn_theta, u0_theta, reference_modes=ref_modes
        )

        results[theta] = {
            "phi":       struct_theta.get("phi", 0.0),
            "delta_phi": struct_theta.get("delta_phi", 0.0),
            "label":     struct_theta.get("label", "—"),
            "polarity":  struct_theta.get("polarity", "—"),
            "M_plus":    struct_theta.get("M_plus") or [],
            "u0_size":   len(u0_theta),
            "attention": attn_theta,
        }

    # --- Aggregate statistics ---
    phi_vals     = [v["phi"]       for v in results.values()]
    dphi_vals    = [v["delta_phi"] for v in results.values()]
    u0_total     = sum(v["u0_size"] for v in results.values())
    n_conditions = len(results)
    n_one_vs_all = sum(1 for v in results.values() if v["label"] == "one-vs-all")
    n_mixed      = n_conditions - n_one_vs_all
    max_phi_theta = max(results, key=lambda t: results[t]["phi"])

    print("\n" + "=" * 70)
    print("[Step0] All-theta sweep summary (paper §1.1 reproduction)")
    print("=" * 70)
    print(f"  Conditions analysed : {n_conditions}")
    print(f"  Mean Phi_max        : {statistics.mean(phi_vals):.4f}")
    print(f"  Max  Phi_max        : {max(phi_vals):.4f}  ({_theta_label_rocksdb(max_phi_theta)})")
    print(f"  Mean dPhi           : {statistics.mean(dphi_vals):.4f}")
    print(f"  Total U0            : {u0_total}")
    print(f"  null B              : {params['phi_null_B']}")
    print(f"\n  Structure label distribution:")
    print(f"    one-vs-all : {n_one_vs_all} ({100 * n_one_vs_all / n_conditions:.0f}%)")
    print(f"    mixed/weak : {n_mixed} ({100 * n_mixed / n_conditions:.0f}%)")

    # one-vs-all condition list
    one_vs_all_thetas = [t for t in all_thetas if results[t]["label"] == "one-vs-all"]
    if one_vs_all_thetas:
        print(f"\n  one-vs-all conditions:")
        print(f"  {'Condition':<26} {'Phi':>7} {'dPhi':>7}  {'M+':>24}  {'Polarity':>16}  {'Attention'}")
        print("  " + "-" * 97)
        for t in one_vs_all_thetas:
            r = results[t]
            m_plus_str = ", ".join(r["M_plus"]) if r["M_plus"] else "—"
            attn_str   = r["attention"] if r["attention"] else "—"
            marker     = "  << TARGET" if t == TARGET_THETA else ""
            print(
                f"  {_theta_label_rocksdb(t):<26}"
                f" {r['phi']:>7.4f}"
                f" {r['delta_phi']:>7.4f}"
                f"  {m_plus_str:>24}"
                f"  {r['polarity']:>16}"
                f"  {attn_str}{marker}"
            )

    # All-condition table
    print(f"\n  All {n_conditions} conditions — Phi / dPhi / |U0|:")
    print(f"  {'Condition':<26} {'Phi':>7} {'dPhi':>7} {'|U0|':>5}  {'label':>14}  {'attention'}")
    print("  " + "-" * 80)
    for t in all_thetas:
        r = results[t]
        marker = "  << TARGET" if t == TARGET_THETA else ""
        print(
            f"  {_theta_label_rocksdb(t):<26}"
            f" {r['phi']:>7.4f}"
            f" {r['delta_phi']:>7.4f}"
            f" {r['u0_size']:>5}"
            f"  {r['label']:>14}"
            f"  {r['attention'] or '—'}{marker}"
        )

    return results


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="RocksDB WAL diagnostic protocol runner")
    parser.add_argument(
        "--tau-rep", type=float, default=None,
        help="Override tau_rep threshold (default: TAU_REP = 0.6).",
    )
    parser.add_argument(
        "--tau-G", dest="tau_G", type=float, default=None,
        help="Override tau_G (Step1 layer support: minimum G_a for 'strong' layer, default 0.5).",
    )
    parser.add_argument(
        "--tau-delta-G", dest="tau_delta_G", type=float, default=None,
        help="Override tau_delta_G (Step1 layer support: gap for Single-dominant, default 0.2).",
    )
    parser.add_argument(
        "--tau-R", dest="tau_R", type=float, default=None,
        help="Override tau_R (Step3: minimum R_c^(v) for meaningful reduction, default 0.10).",
    )
    parser.add_argument(
        "--tau-delta-R", dest="tau_delta_R", type=float, default=None,
        help="Override tau_delta_R (Step3: minimum ΔR_c for diagnostic activity, default 0.15).",
    )
    parser.add_argument(
        "--tau-cov", dest="tau_cov", type=float, default=None,
        help="Override tau_cov (Step3: minimum R_cov_c for Supported label, default 0.30).",
    )
    parser.add_argument(
        "--omega-p-profile", dest="omega_p_profile", default=None,
        choices=["uniform", "default", "tail-heavy"],
        help="Sensitivity analysis shortcut: override the omega_p weight profile from params.json "
             "without editing the config file. "
             "'uniform'=all 1.0, 'tail-heavy'=p99×2 p99.9×2, 'default'=no change. "
             "Paper primary setting uses the values in params.json directly.",
    )
    parser.add_argument(
        "--output-json", default=None,
        help="Path to write a compact JSON summary for sensitivity analysis.",
    )
    parser.add_argument(
        "--output-sweep-json", dest="output_sweep_json", default=None,
        help="Path to write a JSON summary of all-theta Step-0 results (36 conditions). "
             "Used by verify_supplement_s5.py to cross-check Supplementary Table S5 (tab:supp_rocksdb_step0).",
    )
    parser.add_argument(
        "--output-dir", dest="output_dir", default=None,
        help="Directory to write diagnostic output files (JSON, CSV, Markdown). "
             "If omitted, no files are written.",
    )
    args = parser.parse_args()

    # Load params.json (all params except TAU_ABS which is RocksDB-specific)
    params = load_params()
    # Override tau_p with RocksDB-specific absolute thresholds (TAU_ABS)
    params["tau_p"] = TAU_ABS
    # Build runtime working copies from params, then apply CLI overrides
    tau_rep     = args.tau_rep     if args.tau_rep     is not None else params["tau_rep"]
    tau_g       = args.tau_G       if args.tau_G       is not None else params["tau_G"]
    tau_delta_g = args.tau_delta_G if args.tau_delta_G is not None else params["tau_delta_G"]
    tau_r       = args.tau_R       if args.tau_R       is not None else params["tau_R"]
    tau_delta_r = args.tau_delta_R if args.tau_delta_R is not None else params["tau_delta_R"]
    tau_cov     = args.tau_cov     if args.tau_cov     is not None else params["tau_cov"]
    if args.omega_p_profile == "uniform":
        pct_weights = {k: 1.0 for k in params["omega_p"]}
    elif args.omega_p_profile == "tail-heavy":
        pct_weights = {k: v * 2.0 if k in ("99", "99.9") else v
                       for k, v in params["omega_p"].items()}
    else:
        pct_weights = {str(k): v for k, v in params["omega_p"].items()}

    print("=" * 70)
    print("RocksDB WAL Diagnostic (Step0[all-theta] + Step0[TARGET] + Step1 + Step2 + Step3)")
    print(f"All-theta scope: 36 conditions x 4 modes  |  SWEEP: {SWEEP_CSV.name}")
    print(f"TARGET_THETA: bs=16, th=8, vs=16KB")
    print(f"tau_rep = {tau_rep}  tau_G = {tau_g}  tau_delta_G = {tau_delta_g}")
    print(f"tau_R = {tau_r}  tau_delta_R = {tau_delta_r}  tau_cov = {tau_cov}")
    omega_label = args.omega_p_profile or "default"
    print(f"omega_p profile = {omega_label}")
    print("=" * 70)

    # === Step0 ===
    print("\n[Step0] Loading sweep data...")
    all_records = load_sweep_records(SWEEP_CSV, URING_MODES, PERCENTILE_COLS)
    print(f"  Records loaded: {len(all_records)}")

    target_records = [r for r in all_records if r.theta == TARGET_THETA]
    print(f"  Records for target theta: {len(target_records)}")

    # pooled baseline (only needed for uncertainty_aware / compare tau_policy,
    # matching the guard in run_diagnostic.py step0 loop)
    tau_policy = params.get("tau_policy", "uncertainty_aware")
    pooled_baseline: Optional[dict] = None
    if tau_policy in ("uncertainty_aware", "compare"):
        print(f"[Step0] Estimating pooled noise baseline (tau_policy={tau_policy}) ...")
        pooled_baseline = estimate_pooled_baseline(all_records, params)
        print(f"  Pooled baseline computed: { {k: round(v, 2) for k, v in pooled_baseline.items()} }")

    # all-theta pairwise diffs
    all_thetas_pw = compute_all_thetas_pairwise(all_records)

    # --- Step0: all-theta sweep report (paper §1.1 reproduction) ---
    print("\n[Step0] Running all-theta sweep (36 conditions x 4 modes)...")
    sweep_results = run_step0_full_sweep_report(
        all_records, all_thetas_pw, pooled_baseline, tau_rep, pct_weights,
        params,
    )

    # Optionally save all-theta Step-0 results to JSON (for Table S5 verification)
    if args.output_sweep_json:
        import statistics as _stats
        phi_vals = [v["phi"] for v in sweep_results.values()]
        sweep_summary = {
            "n_conditions": len(sweep_results),
            "mean_phi": _stats.mean(phi_vals),
            "conditions": [
                {
                    "condition": f"{t.batch}/{t.uthr}/{t.sqp}",
                    "u0_size":   v["u0_size"],
                    "phi":       v["phi"],
                    "delta_phi": v["delta_phi"],
                    "label":     v["label"],
                    "M_plus":    v["M_plus"],
                    "polarity":  v["polarity"],
                    "attention": v["attention"],
                }
                for t, v in sweep_results.items()
            ],
        }
        out_sweep = Path(args.output_sweep_json)
        out_sweep.parent.mkdir(parents=True, exist_ok=True)
        out_sweep.write_text(json.dumps(sweep_summary, indent=2), encoding="utf-8")
        print(f"[Step0] Sweep JSON  → {out_sweep}")

    # --- Step0: TARGET_THETA detailed analysis ---
    print("\n" + "=" * 70)
    print(f"[Step0] TARGET_THETA detailed analysis: {_theta_label_rocksdb(TARGET_THETA)}")
    print("=" * 70)
    pair_diff = all_thetas_pw[TARGET_THETA]

    # tau_eff — Level 2 (pooled_baseline) is active only when tau_policy is
    # "uncertainty_aware" or "compare"; otherwise pooled_baseline is None and
    # estimate_tau_eff falls back to Level 1 (local IQR) / Level 3 (template).
    tau_est = estimate_tau_eff(pair_diff, all_records, TARGET_THETA, params, pooled_baseline)
    tau_abs_eff = tau_est.tau_eff
    tau_meta    = tau_est.meta

    print("\n[Step0] tau_eff (uncertainty_aware):")

    for pct in ["50", "90", "95", "99", "99.9"]:
        te = tau_abs_eff.get(pct, "N/A")
        src = tau_meta.get(pct, {}).get("source", "?") if hasattr(tau_est, "meta") else "?"
        print(f"  p{pct}: tau_eff = {te:.1f}  (source: {src})")

    # Reproducibility
    repro = compute_reproducibility(
        pair_diff=pair_diff, tau_abs=tau_abs_eff, tau_rep=tau_rep,
        diff_metric="abs",  # RocksDB: abs-only (paper primary; rel-side tau_eff is not adaptive)
    )
    u0 = compute_U0(repro)
    print(f"\n[Step0] |U0| = {len(u0)}")

    for (a, b, pct) in sorted(u0):
        rho = repro.get((a, b), {}).get(pct, {}).get("rho_rep", 0.0)
        print(f"  ({a}, {b}, p{pct})  rho={rho:.3f}")

    # Structure
    struct = find_best_structure(
        repro_stats=repro, pct_weights=pct_weights,
        pair_diff=pair_diff, params=params,
    )
    print(f"\n[Step0] Structure:")
    print(f"  label     = {struct.get('label')}")
    print(f"  polarity  = {struct.get('polarity')}")
    print(f"  M_plus    = {struct.get('M_plus')}")
    print(f"  Phi_max   = {struct.get('phi', 0):.4f}")
    print(f"  delta_Phi = {struct.get('delta_phi', 0):.4f}")
    print(f"  tau_phi   = {struct.get('tau_phi', 0):.4f}")
    print(f"  tau_dphi  = {struct.get('tau_dphi', 0):.4f}")

    # attention
    pair_attn = compute_all_pair_attention(repro, u0)
    m_plus = set(struct.get("M_plus") or [])
    all_in_struct = set(URING_MODES)
    reference_modes_for_attn = (all_in_struct - m_plus) if m_plus else None
    theta_attention = compute_theta_attention_label(
        pair_attn, u0, reference_modes=reference_modes_for_attn
    )
    print(f"  attention = {theta_attention}")

    print("\n[Step0] Per-mode percentile medians (µs):")
    print(f"  {'Mode':<25} {'p50':>8} {'p90':>8} {'p95':>8} {'p99':>8} {'p99.9':>10}")
    for mode in URING_MODES:
        vals = []
        for pct_str in ["50", "90", "95", "99", "99.9"]:
            pct_vals = [r.latency_us[pct_str] for r in target_records
                        if r.mode == mode and pct_str in r.latency_us]
            med = statistics.median(pct_vals) if pct_vals else float("nan")
            vals.append(f"{med:>8.0f}")
        print(f"  {mode:<25} {' '.join(vals)}")

    # === Step1 ===
    print("\n" + "=" * 70)
    print("[Step1] Loading ftrace data...")
    records_off, records_on, layer_records = load_ftrace_records(
        FTRACE_DIR, TARGET_THETA, URING_MODES, PERCENTILE_COLS
    )
    print(f"  ftrace-off records: {len(records_off)}")
    print(f"  ftrace-on  records: {len(records_on)}")
    print(f"  LayerRecords: {len(layer_records)}")
    association_quality = compute_step1_association_quality(str(FTRACE_DIR))
    n_scanned = association_quality["n_dirs_scanned"]
    print(f"  association_quality: {n_scanned} .trace dirs scanned")

    # Step1 validity (U0 preservation check)
    step1_validity = compute_step1_validity(
        u0=u0,
        step1_off_records=records_off,
        theta=TARGET_THETA,
        tau_abs=tau_abs_eff,
        tau_rep=tau_rep,
        diff_metric="abs",
    )
    print("\n[Step1] Validity:")
    print(f"  K = {step1_validity['K']:.4f}")
    print(f"  rho_bar1off = {step1_validity['rho_bar1off']:.4f}")
    print(f"  is_invalid_off = {step1_validity['is_invalid_off']}")
    if step1_validity["warnings"]:
        for w in step1_validity["warnings"]:
            print(f"  WARNING: {w}")

    # Step1 trace-on e2e preservation check (K_on)
    on_pair_diff = compute_pairwise_diffs(records_on, TARGET_THETA)
    step1_on_repro = compute_reproducibility(
        on_pair_diff, tau_abs_eff, tau_rep,
        diff_metric="abs",  # RocksDB: abs-only (paper primary; rel-side tau_eff is not adaptive)
    )
    rho_on_vals = [
        step1_on_repro.get((ma, mb), {}).get(pct, {}).get("rho_rep", 0.0)
        for (ma, mb, pct) in u0
    ]
    rho_bar1on = statistics.mean(rho_on_vals) if rho_on_vals else 0.0
    K_on = 1.0 - rho_bar1on
    is_invalid_on = K_on > (1.0 - tau_rep)
    print(f"  K_on = {K_on:.4f}")
    print(f"  rho_bar1on = {rho_bar1on:.4f}")
    print(f"  is_invalid_on = {is_invalid_on}")
    if is_invalid_on:
        print(f"  WARNING: K_on={K_on:.3f} > 1 - tau_rep = {1.0 - tau_rep:.3f}: "
              "trace-on e2e preservation check failed. Step1 labeled Invalid.")

    # Step1 layer support: local computation compatible with run_rocksdb_diagnostic.py
    # e2e latency (p50_us etc.) is measured per write-group batch, while ftrace histogram
    # latencies are per individual io_uring submission (uring_wal_fs.enqueued_writes).
    # IOS_PER_BATCH converts the e2e difference to per-submission scale for M_pa computation.
    # Value is the mean of (u_enqueued_writes / batches_actual) measured from step1 trace data.
    IOS_PER_BATCH = 129.2

    # Per-round indices for M_pa computation faithful to the paper definition
    # (matching step1/support.py): denominator = median of per-round e2e-off differences;
    # numerator = per-round layer differences → median of per-round ratios.
    # histogram midpoints from LayerRecords are in ns units treated as µs-equivalent.
    layer_idx = {(lr.mode, lr.run_id, lr.layer): lr for lr in layer_records}
    off_idx   = {(r.mode, r.run_id): r for r in records_off}
    off_runs_by_mode: Dict[str, set] = defaultdict(set)
    for (mode, rid) in off_idx:
        off_runs_by_mode[mode].add(rid)
    layer_runs_by_mode_layer: Dict[Tuple[str, str], set] = defaultdict(set)
    for (mode, rid, lyr) in layer_idx:
        layer_runs_by_mode_layer[(mode, lyr)].add(rid)

    # G_a denominator = u0 (Step0 admitted pairs, preserved through Step1-off check).
    # step1_validity["U0"] always equals the input u0 (new pairs are never adopted).
    # Using u0 directly is consistent with support.py compute_layer_support(u0=u0, ...).
    u0_pairs = {(ma, mb) for (ma, mb, _) in u0}

    # majority_sign cache from Step0 repro stats (same reference as support.py).
    # sign(Δ^(0)_{p}(m,m')) is the expected direction of the e2e difference.
    _sign = lambda x: (1 if x > 0 else (-1 if x < 0 else 0))
    maj_sign_cache = {}
    for (ma, mb), pct_stats in repro.items():
        for pct, s in pct_stats.items():
            maj = s.get("majority_sign", 0)
            if maj is not None:
                maj_sign_cache[(ma, mb, pct)] = maj

    G_a_by_layer: Dict[str, float] = {}
    G_a_detail: Dict[str, Dict] = {}
    for layer in ["uring", "block", "nvme"]:
        g_pa_per_pct: Dict[str, List[float]] = {p: [] for p in ["50", "90", "95", "99", "99.9"]}
        for (ma, mb) in u0_pairs:
            pcts_for_pair = [pct for (a, b, pct) in u0 if a == ma and b == mb]
            for pct in pcts_for_pair:
                # Trace-on e2e prerequisite gate (matching step1/support.py):
                # If the e2e difference is not reproducible under trace-on, this pair
                # contributes g_pa=0 but still counts in the denominator |U_{0,p}|.
                rho_e2e_on = step1_on_repro.get((ma, mb), {}).get(pct, {}).get("rho_rep", 0.0)
                if rho_e2e_on < tau_rep:
                    g_pa_per_pct[pct].append(0.0)
                    continue

                # majority_sign gate: if ref_sign==0 (no majority), skip this pair.
                ref_sign = maj_sign_cache.get((ma, mb, pct), 0)
                if ref_sign == 0:
                    continue

                # Denominator: median of per-round e2e-off differences, converted to per-IO scale.
                # e2e is per write-group batch; divide by IOS_PER_BATCH to match layer (per submission).
                common_off = sorted(off_runs_by_mode[ma] & off_runs_by_mode[mb])
                d_off_vals = []
                for rid in common_off:
                    ra = off_idx.get((ma, rid))
                    rb = off_idx.get((mb, rid))
                    if ra is None or rb is None:
                        continue
                    va = ra.latency_us.get(pct)
                    vb = rb.latency_us.get(pct)
                    if va is not None and vb is not None:
                        d_off_vals.append(va - vb)
                if not d_off_vals:
                    g_pa_per_pct[pct].append(0.0)
                    continue
                d_off_per_io = statistics.median(d_off_vals) / IOS_PER_BATCH

                # Numerator: per-round layer differences.
                # Simultaneously collect sign votes (rho_sign_pa) and ratio values (M_pa).
                common_layer = sorted(
                    layer_runs_by_mode_layer[(ma, layer)] & layer_runs_by_mode_layer[(mb, layer)]
                )
                sign_votes = []
                ratio_vals = []
                for rid in common_layer:
                    lr_a = layer_idx.get((ma, rid, layer))
                    lr_b = layer_idx.get((mb, rid, layer))
                    if lr_a is None or lr_b is None:
                        continue
                    va_l = lr_a.latency_us.get(pct)
                    vb_l = lr_b.latency_us.get(pct)
                    if va_l is None or vb_l is None:
                        continue
                    d_layer = va_l - vb_l
                    sign_votes.append(_sign(d_layer) == ref_sign)
                    ratio_vals.append(abs(d_layer) / (abs(d_off_per_io) + EPS))

                if not sign_votes:
                    g_pa_per_pct[pct].append(0.0)
                    continue

                # rho_sign_pa gate: fraction of rounds where layer diff sign == majority sign.
                rho_sign_pa = sum(sign_votes) / len(sign_votes)
                if rho_sign_pa < tau_rep:
                    g_pa_per_pct[pct].append(0.0)
                    continue

                M_pa = min(1.0, statistics.median(ratio_vals)) if ratio_vals else 0.0
                g_pa_per_pct[pct].append(M_pa)

        _tw = sum(pct_weights.get(pct, 0.0) for pct, vals in g_pa_per_pct.items() if vals)
        G_a_val = (
            sum(pct_weights.get(pct, 0.0) * (statistics.mean(vals) if vals else 0.0)
                for pct, vals in g_pa_per_pct.items())
            / _tw if _tw > 0 else 0.0
        )
        G_a_by_layer[layer] = G_a_val
        G_a_detail[layer] = g_pa_per_pct

    G_a = G_a_by_layer
    print(f"\n[Step1] Layer G_a scores (paper-faithful per-round ratio computation):")
    for layer in ["uring", "block", "nvme"]:
        ga = G_a.get(layer, 0.0)
        print(f"  G_a({layer}) = {ga:.4f}")

    support_struct = classify_layer_support(
        G_c=G_a,
        tau_G=tau_g,
        tau_delta_G=tau_delta_g,
        is_invalid_off=step1_validity["is_invalid_off"],
        is_invalid_on=is_invalid_on,
    )
    print(f"\n[Step1] Layer support structure:")
    print(f"  label          = {support_struct['label']}")
    print(f"  dominant_layer = {support_struct['dominant_layer']}")
    print(f"  top_layers     = {support_struct['top_layers']}")
    print(f"  gap            = {support_struct['gap']:.4f}")
    if support_struct.get("warnings"):
        for w in support_struct["warnings"]:
            print(f"  WARNING: {w}")

    # === Step2 ===
    print("\n" + "=" * 70)
    print("[Step2] Generating candidates...")
    step2_result = run_step2_rocksdb(struct, support_struct, theta_attention, u0=u0)
    print(f"  scope families: {step2_result['scope_result'].get('families', [])}")
    print(f"  focus_tags:     {step2_result['focus_tags']}")
    print(f"  search_layers:  {step2_result['search_layers']}")
    candidates = step2_result["candidates"]
    print(f"  Candidates: {len(candidates)}")
    for i, c in enumerate(candidates):
        print(f"\n  Candidate {i+1}: {c.get('family','?')} / {c.get('handle','?')}")
        print(f"    class:     {c.get('class','?')}")
        print(f"    focus:     {c.get('focus_tags','?')}")
        print(f"    target(canonical): {c.get('target_modes','?')}")
        print(f"    target(rocksdb):   {c.get('target_modes_rocksdb','?')}")

    # === Step3 ===
    print("\n" + "=" * 70)
    print("[Step3] Intervention analysis...")

    # min_complete
    print("\n[Step3-a] min_complete intervention (v0=0)...")
    mc_records = load_min_complete_records(
        INTERV_MIN_COMPLETE_CSV, TARGET_THETA, URING_MODES, PERCENTILE_COLS
    )
    mc_vals = sorted(set(r.handle_value for r in mc_records))
    print(f"  Intervention records: {len(mc_records)}")
    print(f"  min_complete values: {mc_vals}")

    # min_complete candidate — target_modes already in RocksDB names
    mc_candidate = {
        "family":          "iopoll_completion",
        "handle":          "min_complete",
        "target_modes":    ["uring", "uring_iopoll", "uring_sqpoll"],
        "reference_modes": ["uring_sqpoll_iopoll"],
        "focus_tags":      ["median_focus", "tail_focus"],
        "class":           "primary",
    }
    mc_result = analyze_candidate(mc_candidate, u0, mc_records, V0_MIN_COMPLETE,
                                   tau_abs=tau_abs_eff, tau_rep=tau_rep,
                                   tau_r=tau_r, tau_delta_r=tau_delta_r,
                                   tau_cov=tau_cov, pct_weights=pct_weights)
    if mc_result.get("skipped"):
        print(f"  SKIPPED: {mc_result['skip_reason']}")
    else:
        s = mc_result["summary"]
        print(f"  T_c = {mc_result['T_c']}")
        print(f"  label      = {mc_result['outcome']['label']}")
        print(f"  delta_R    = {s.get('delta_R')}")
        print(f"  R_star     = {s.get('R_star')}")
        print(f"  R_cov      = {s.get('R_cov')}")
        print(f"  v_star     = {s.get('v_star')}")
        rp = mc_result["response_profile"]
        for v in sorted(rp.keys()):
            print(f"    v={v}: R={rp[v].get('R'):.4f}  delta_bar={rp[v].get('delta_bar')}  n={rp[v].get('n_pairs')}")
        if mc_result.get("local_readout"):
            lr = mc_result["local_readout"]
            print(f"  Local readout (actuated={lr['actuated_modes']}):")
            ls = lr["summary"]
            print(f"    delta_R={ls.get('delta_R')}  R_star={ls.get('R_star')}  R_cov={ls.get('R_cov')}")

    # taskrun_policy
    print("\n[Step3-b] taskrun_policy intervention (v0=0, COOP_TASKRUN)...")
    tp_records = load_taskrun_policy_records(
        INTERV_TASKRUN_POLICY_CSV, TARGET_THETA, PERCENTILE_COLS
    )
    tp_vals = sorted(set(r.handle_value for r in tp_records if r.mode == "uring"))
    print(f"  Intervention records: {len(tp_records)}")
    print(f"  handle values (uring): {tp_vals}")

    tp_candidate = {
        "family":          "irq_completion",
        "handle":          "taskrun_policy",
        "target_modes":    ["uring", "uring_iopoll", "uring_sqpoll"],
        "reference_modes": ["uring_sqpoll_iopoll"],
        "focus_tags":      ["median_focus", "tail_focus"],
        "class":           "primary",
        "actuated_modes":  ["uring"],
    }
    tp_result = analyze_candidate(tp_candidate, u0, tp_records, V0_TASKRUN_POLICY,
                                   tau_abs=tau_abs_eff, tau_rep=tau_rep,
                                   tau_r=tau_r, tau_delta_r=tau_delta_r,
                                   tau_cov=tau_cov, pct_weights=pct_weights)
    if tp_result.get("skipped"):
        print(f"  SKIPPED: {tp_result['skip_reason']}")
    else:
        s = tp_result["summary"]
        print(f"  T_c = {tp_result['T_c']}")
        print(f"  label      = {tp_result['outcome']['label']}")
        print(f"  delta_R    = {s.get('delta_R')}")
        print(f"  R_star     = {s.get('R_star')}")
        print(f"  R_cov      = {s.get('R_cov')}")
        print(f"  v_star     = {s.get('v_star')}")
        rp = tp_result["response_profile"]
        for v in sorted(rp.keys()):
            print(f"    v={v}: R={rp[v].get('R'):.4f}  delta_bar={rp[v].get('delta_bar')}  n={rp[v].get('n_pairs')}")
        if tp_result.get("local_readout"):
            lr = tp_result["local_readout"]
            print(f"  Local readout (actuated={lr['actuated_modes']}):")
            ls = lr["summary"]
            print(f"    delta_R={ls.get('delta_R')}  R_star={ls.get('R_star')}  R_cov={ls.get('R_cov')}")

    # --- JSON summary output (for sensitivity analysis) ---
    if args.output_json:
        def _step3_summary(result):
            if result.get("skipped"):
                return {"label": "Skipped", "R_star": None, "delta_R": None, "R_cov": None}
            s = result.get("summary") or {}
            return {
                "label":   result.get("outcome", {}).get("label", "—"),
                "R_star":  s.get("R_star"),
                "delta_R": s.get("delta_R"),
                "R_cov":   s.get("R_cov"),
                "v_star":  s.get("v_star"),
            }
        summary = {
            "params": {
                "tau_rep": tau_rep,
                "tau_G": tau_g,
                "tau_delta_G": tau_delta_g,
                "tau_R": tau_r,
                "tau_delta_R": tau_delta_r,
                "tau_cov": tau_cov,
                "omega_p_profile": args.omega_p_profile or "default",
            },
            "tau_rep": tau_rep,
            "step0": {
                "u0_size":   len(u0),
                "structure": struct.get("label"),
                "polarity":  struct.get("polarity"),
                "M_plus":    struct.get("M_plus"),
                "phi":       struct.get("phi"),
                "delta_phi": struct.get("delta_phi"),
            },
            "step1": {
                "K_off":         step1_validity["K"],
                "rho_bar_off":   step1_validity["rho_bar1off"],
                "is_invalid_off": step1_validity["is_invalid_off"],
                "K_on":          K_on,
                "rho_bar_on":    rho_bar1on,
                "is_invalid_on": is_invalid_on,
                "layer_label":   support_struct.get("label"),
                "G_a": {
                    layer: G_a_by_layer.get(layer) for layer in ["uring", "block", "nvme"]
                },
            },
            "step3": {
                "min_complete":    _step3_summary(mc_result),
                "taskrun_policy":  _step3_summary(tp_result),
            },
        }
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w") as f:
            json.dump(summary, f, indent=2)
        print(f"[JSON] Diagnostic summary written to: {out_path}")

    # --- Structured output (--output-dir): JSON / CSV / Markdown ---
    if args.output_dir:
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        # Build step0_data in the format expected by build_theta_json
        step0_data_export = {
            "u0":                    u0,
            "repro_stats":           repro,
            "structure_result":      struct,
            "attention_result":      pair_attn,
            "theta_attention_label": theta_attention,
            "tau_policy_used":       params.get("tau_policy", "uncertainty_aware"),
            "tau_meta":              {
                pct: {"tau_eff": tau_abs_eff.get(pct, 0.0), **tau_meta.get(pct, {})}
                for pct in AVAIL_PCTS
            },
        }

        # Build step1_data in the format expected by build_theta_json
        step1_validity_export = dict(step1_validity)
        step1_validity_export["U0"] = u0
        step1_validity_export["K_on"] = K_on
        step1_validity_export["rho_bar1on"] = rho_bar1on
        step1_validity_export["is_invalid_on"] = is_invalid_on
        step1_validity_export["k_threshold"] = 1.0 - tau_rep
        step1_data_export = {
            "validity_result":   step1_validity_export,
            "layer_support":     {layer: {"G_a": G_a_by_layer.get(layer)} for layer in ["uring", "block", "nvme"]},
            "support_structure": support_struct,
            "association_quality": association_quality,
        }

        # Build step2_data in the format expected by build_theta_json
        step2_data_export = {
            "scope_result":          step2_result["scope_result"],
            "focus_tags":            step2_result["focus_tags"],
            "search_layers":         step2_result["search_layers"],
            "candidates":            step2_result["candidates"],
            "focus_warnings":        step2_result["focus_warnings"],
            "search_layer_warnings": step2_result["search_layer_warnings"],
        }

        # Build step3_data in the format expected by build_theta_json
        candidate_results = []
        for res in [mc_result, tp_result]:
            candidate_results.append({
                "candidate":        res["candidate"],
                "handle":           res.get("handle", res["candidate"].get("handle", "")),
                "v0":               res.get("v0"),
                "T_c":              res.get("T_c"),
                "validity":         res.get("validity"),
                "response_profile": res.get("response_profile"),
                "summary":          res.get("summary"),
                "outcome":          res.get("outcome", {"v_star": None, "R_star": None, "label": "Inconclusive"}),
                "local_readout":    res.get("local_readout"),
                "skipped":          res.get("skipped", False),
                "skip_reason":      res.get("skip_reason"),
            })
        step3_data_export = {"candidate_results": candidate_results, "k_threshold": 1.0 - tau_rep}

        theta_json = build_theta_json(
            theta=TARGET_THETA,
            step0_data=step0_data_export,
            step1_data=step1_data_export,
            step2_data=step2_data_export,
            step3_data=step3_data_export,
        )
        theta_results_json = [theta_json]

        json_path = out_dir / "diagnostic_results.json"
        json_path.write_text(export_json(theta_results_json), encoding="utf-8")
        print(f"\n[output] JSON   → {json_path}")

        report_section = build_theta_report(
            theta=TARGET_THETA,
            step0_data=step0_data_export,
            step1_data=step1_data_export,
            step2_data=step2_data_export,
            step3_data=step3_data_export,
        )
        report_path = out_dir / "diagnostic_report.md"
        report_path.write_text(
            build_full_report([report_section], title="RocksDB WAL Diagnostic Report"),
            encoding="utf-8",
        )
        print(f"[output] Report → {report_path}")

    print("\n" + "=" * 70)
    print("Done.")


if __name__ == "__main__":
    main()
