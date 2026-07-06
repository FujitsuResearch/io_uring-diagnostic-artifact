"""
Generate Case Study 1 figures for the paper.

Diagnostic panels (Step 0 + Step 1):
  case1-step0-e2e-latency      – End-to-end latency from the baseline sweep
  case1-step1-traceoff-lat-cmp – trace-off e2e latency (Step-1 observability check)
  case1-step1-traceon-lat-cmp  – trace-on e2e latency (non-preservation evidence)

Intervention sweep panel (Step 3):
  case1-step3-mc-lat-sweep – iopoll-only min_complete sweep

Intervention result:
  case1-step3-mc-response – Δ̄_c^(v) vs. min_complete

Usage:
    python figures/plot_case1.py [--output-dir DIR]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.lines as mlines
import matplotlib.pyplot as plt
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import (
    MODE_ORDER, MODE_DISPLAY, MODE_COLORS, MODE_MARKERS,
    PCTS, PCT_LABELS,
    LAYER_ORDER, LAYER_LABELS, LAYER_COLORS, TAU_G,
    DIAG_DIR,
    ensure_output_dir,
    save_figure,
    load_base_exp, load_case_exp, load_interv2,
    plot_pct_curve, style_pct_ax,
    make_mode_legend_handles,
)

# ---------------------------------------------------------------------------
# Case Study 1 configuration (write, 128 KB, batch=4, sqp=2, uthr=1)
# ---------------------------------------------------------------------------

_CFG = {
    "label":     "Case Study 1",
    "case_key":  "case1",
    "case_csv":  "case1",
    "op":        "write",
    "bs_kb":     128,
    "batch":     4,
    "sqp":       2,
    "uthr":      1,
    "panel_a_title": "(a) End-to-end latency (baseline sweep)",
    "panel_b_title": "(b) Layer-anchored latency (trace-assisted re-evaluation)",
    "panel_c_title": "(c) $G_a$ layer-support scores",
}

# ---------------------------------------------------------------------------
# Intervention data files (Case Study 1)
# ---------------------------------------------------------------------------

_INTERV2_CASE1 = "case1_min_complete_sweep_statistical.csv"

MC_LINESTYLE = {1: "-", 2: "--", 4: ":"}
MC_LINEWIDTH = {1: 1.5, 2: 1.5, 4: 1.8}

_CASE1_STEP3_JSON = DIAG_DIR / "case1" / "diagnostic_results.json"

# ---------------------------------------------------------------------------
# ── Diagnostic panel helpers ─────────────────────────────────────────────
# ---------------------------------------------------------------------------

def _diag_panel_a(cfg: dict, df_a: pd.DataFrame, output_dir: Path) -> None:
    """End-to-end latency from the baseline sweep."""
    fig, ax = plt.subplots(figsize=(2.5, 3.2))
    for mode in MODE_ORDER:
        if mode not in df_a.index:
            continue
        plot_pct_curve(ax, df_a.loc[mode], mode)
    style_pct_ax(ax, title=cfg["panel_a_title"])
    ax.set_xlabel("Percentile", fontsize=10)
    ax.set_ylabel("Latency (µs)", fontsize=10)
    ax.tick_params(axis="both", labelsize=9)
    ax.legend(handles=make_mode_legend_handles(df_a.index), fontsize=9, loc="best")
    save_figure(fig, output_dir, "case1-step0-e2e-latency", target_mm=57.4)


def _diag_panel_b2_observability(cfg: dict, df_case: pd.DataFrame, output_dir: Path) -> None:
    """trace-off e2e latency under Step-1 procedure (observability check)."""
    theta_mask = (
        (df_case["op"]     == cfg["op"])
        & (df_case["bs_kb"] == cfg["bs_kb"])
        & (df_case["batch"] == cfg["batch"])
        & (df_case["sqp"]   == cfg["sqp"])
        & (df_case["uthr"]  == cfg["uthr"])
    )
    df = df_case[theta_mask & (df_case["ftrace"] == "off")].set_index("mode")

    fig, ax = plt.subplots(figsize=(2.5, 3.2))
    for mode in MODE_ORDER:
        if mode not in df.index:
            continue
        plot_pct_curve(ax, df.loc[mode], mode)
    style_pct_ax(ax, title="(b) trace-off e2e latency\n(Step-1 procedure, no instrumentation)")
    ax.set_xlabel("Percentile", fontsize=10)
    ax.set_ylabel("Latency (µs)", fontsize=10)
    ax.tick_params(axis="both", labelsize=9)
    ax.legend(handles=make_mode_legend_handles(df.index), fontsize=9, loc="best")
    save_figure(fig, output_dir, "case1-step1-traceoff-lat-cmp", target_mm=57.4)


def _diag_panel_c2_observability(cfg: dict, df_case: pd.DataFrame, output_dir: Path) -> None:
    """trace-on e2e latency — non-preservation evidence (observability check)."""
    theta_mask = (
        (df_case["op"]     == cfg["op"])
        & (df_case["bs_kb"] == cfg["bs_kb"])
        & (df_case["batch"] == cfg["batch"])
        & (df_case["sqp"]   == cfg["sqp"])
        & (df_case["uthr"]  == cfg["uthr"])
    )
    df = df_case[theta_mask & (df_case["ftrace"] == "on")].set_index("mode")

    fig, ax = plt.subplots(figsize=(2.5, 3.2))
    for mode in MODE_ORDER:
        if mode not in df.index:
            continue
        plot_pct_curve(ax, df.loc[mode], mode)
    style_pct_ax(ax, title="(c) trace-on e2e latency\n(layer observation — non-preservation detected)")
    ax.set_xlabel("Percentile", fontsize=10)
    ax.set_ylabel("Latency (µs)", fontsize=10)
    ax.tick_params(axis="both", labelsize=9)
    ax.legend(handles=make_mode_legend_handles(df.index), fontsize=9, loc="best")
    save_figure(fig, output_dir, "case1-step1-traceon-lat-cmp", target_mm=57.4)


# ---------------------------------------------------------------------------
# Public: diagnostic panels
# ---------------------------------------------------------------------------

def make_diagnostic_panels(output_dir: Path) -> None:
    """Generate all Case Study 1 diagnostic panels (Steps 0 and 1)."""
    cfg = _CFG
    df_base = load_base_exp()
    df_case = load_case_exp(cfg["case_csv"])

    mask_a = (
        (df_base["op"]     == cfg["op"])
        & (df_base["bs_kb"] == cfg["bs_kb"])
        & (df_base["batch"] == cfg["batch"])
        & (df_base["sqp"]   == cfg["sqp"])
        & (df_base["uthr"]  == cfg["uthr"])
    )
    df_a = df_base[mask_a].set_index("mode")

    _diag_panel_a(cfg, df_a, output_dir)
    _diag_panel_b2_observability(cfg, df_case, output_dir)
    _diag_panel_c2_observability(cfg, df_case, output_dir)


# ---------------------------------------------------------------------------
# ── Intervention sweep helpers ──────────────────────────────────────────
# ---------------------------------------------------------------------------

def _get_row(df: pd.DataFrame, mode: str, mc: int) -> pd.Series | None:
    mask = (df["mode"] == mode) & (df["min_complete"] == mc)
    sub = df[mask]
    if sub.empty:
        return None
    return sub.iloc[0]


def _draw_mc_panel_a_ax(ax: plt.Axes, df: pd.DataFrame) -> None:
    """iopoll-only min_complete sweep."""
    for mode in ["interrupt", "sqpoll", "sqpoll_iopoll"]:
        row = _get_row(df, mode, 1)
        if row is None:
            continue
        plot_pct_curve(ax, row, mode, label=MODE_DISPLAY[mode], linestyle="-")
    for mc in [1, 2, 4]:
        row = _get_row(df, "iopoll", mc)
        if row is None:
            continue
        plot_pct_curve(ax, row, "iopoll",
                       label=f"{MODE_DISPLAY['iopoll']}  mc={mc}",
                       linestyle=MC_LINESTYLE[mc], zorder=3)
    style_pct_ax(ax, title="(a)  iopoll min_complete sweep (iopoll only)")
    ref_handles = make_mode_legend_handles(["interrupt", "sqpoll", "sqpoll_iopoll"], linestyle_override="-")
    iopoll_handles = [
        mlines.Line2D([], [], color=MODE_COLORS["iopoll"],
                      marker=MODE_MARKERS["iopoll"], markersize=5,
                      linestyle=MC_LINESTYLE[mc], linewidth=MC_LINEWIDTH[mc],
                      label=f"{MODE_DISPLAY['iopoll']}  mc={mc}")
        for mc in [1, 2, 4]
    ]
    ax.legend(handles=ref_handles + iopoll_handles, fontsize=10, loc="upper left", framealpha=0.85)


def _save_mc_panel_a(df: pd.DataFrame, output_dir: Path, ylim=None) -> None:
    fig, ax = plt.subplots(figsize=(3.5, 2.9))
    _draw_mc_panel_a_ax(ax, df)
    ax.set_xlabel("Percentile", fontsize=11)
    ax.set_ylabel("Latency (µs)", fontsize=11)
    ax.tick_params(axis="both", labelsize=10)
    if ylim is not None:
        ax.set_ylim(*ylim)
    save_figure(fig, output_dir, "case1-step3-mc-lat-sweep", target_mm=87.0)


# ---------------------------------------------------------------------------
# Public: intervention sweep panels
# ---------------------------------------------------------------------------

def make_intervention_panels(output_dir: Path) -> None:
    """Generate Case Study 1 min_complete intervention sweep panel (Step 3)."""
    df_a = load_interv2(_INTERV2_CASE1)
    _save_mc_panel_a(df_a, output_dir)


# ---------------------------------------------------------------------------
# ── Intervention result helpers ──────────────────────────────────────────
# ---------------------------------------------------------------------------

def _load_delta_bars_from_step3_json() -> dict[int, float] | None:
    """Load Δ̄_c^(v) values from the pre-computed Step-3 diagnostic JSON."""
    import json as _json
    if not _CASE1_STEP3_JSON.exists():
        return None
    try:
        with open(_CASE1_STEP3_JSON) as f:
            data = _json.load(f)
        step3 = data[0].get("step3")
        if not step3:
            return None
        for cand_result in step3.get("candidate_results", []):
            if cand_result.get("handle") == "min_complete":
                profile = cand_result.get("response_profile")
                if profile:
                    return {
                        int(v): entry["delta_bar"]
                        for v, entry in profile.items()
                        if entry.get("delta_bar") is not None
                    }
    except Exception:
        pass
    return None


def _compute_delta_bars_from_csv(df: pd.DataFrame) -> dict[int, float]:
    """Compute Δ̄_c^(v) from the intervention statistical CSV (fallback)."""
    ref_modes  = ["interrupt", "sqpoll", "sqpoll_iopoll"]
    focus_pcts = ["p50", "p95", "p99", "p999"]
    ref_rows = {
        mode: df[(df["mode"] == mode) & (df["min_complete"] == 1)].iloc[0]
        for mode in ref_modes
        if not df[(df["mode"] == mode) & (df["min_complete"] == 1)].empty
    }
    result: dict[int, float] = {}
    for mc in [1, 2, 4]:
        iopoll_sub = df[(df["mode"] == "iopoll") & (df["min_complete"] == mc)]
        if iopoll_sub.empty:
            continue
        iopoll_row = iopoll_sub.iloc[0]
        gaps = [
            float(iopoll_row[f"lat_median_{pct}"]) - float(ref_row[f"lat_median_{pct}"])
            for _mode, ref_row in ref_rows.items()
            for pct in focus_pcts
        ]
        result[mc] = sum(gaps) / len(gaps) if gaps else 0.0
    return result


# ---------------------------------------------------------------------------
# Public: intervention result
# ---------------------------------------------------------------------------

def save_intervention_result(output_dir: Path) -> None:
    """Generate case1-step3-mc-response: Δ̄_c^(v) vs. min_complete for Case Study 1."""
    delta_bars = _load_delta_bars_from_step3_json()
    source = "step3 JSON"
    if delta_bars is None:
        df = load_interv2(_INTERV2_CASE1)
        delta_bars = _compute_delta_bars_from_csv(df)
        source = "statistical CSV (fallback)"
    print(f"[info] case1-step3-mc-response: loaded delta_bar values from {source}")

    mc_values = sorted(delta_bars.keys())
    gaps      = [delta_bars[mc] for mc in mc_values]
    x_pos     = list(range(len(mc_values)))

    fig, ax = plt.subplots(figsize=(3.0, 3.2))
    ax.bar(x_pos, gaps, width=0.55, color=MODE_COLORS["iopoll"],
           alpha=0.80, edgecolor="white", zorder=2)

    y_min = min(gaps)
    y_max = max(gaps)
    y_span = max(abs(y_min), abs(y_max))
    padding = y_span * 0.08
    ax.axhline(0, color="black", linewidth=1.0, linestyle="--", alpha=0.85, zorder=3)
    ax.set_ylim(y_min - padding, y_max + padding)
    ax.set_xticks(x_pos)
    ax.set_xticklabels([str(mc) for mc in mc_values], fontsize=10)
    ax.tick_params(axis="y", labelsize=10)
    ax.set_xlabel("min_complete", fontsize=11)
    ax.set_ylabel("Aggregated gap (μs)", fontsize=11)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.5, zorder=1)
    for spine in ax.spines.values():
        spine.set_visible(True)
    save_figure(fig, output_dir, "case1-step3-mc-response", target_mm=71.3)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Case Study 1 figures.")
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()

    output_dir = args.output_dir if args.output_dir else ensure_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)

    print("[info] Generating Case Study 1 diagnostic panels ...")
    make_diagnostic_panels(output_dir)

    print("[info] Generating Case Study 1 intervention sweep panels ...")
    make_intervention_panels(output_dir)

    print("[info] Generating Case Study 1 intervention result ...")
    save_intervention_result(output_dir)


if __name__ == "__main__":
    main()
