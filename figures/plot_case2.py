"""
Generate Case Study 2 figures for the paper.

Diagnostic panels (Step 0 + Step 1):
  case2-step0-e2e-latency  – End-to-end latency from the baseline sweep
  case2-step1-layer-decomp – Δ layer latency vs. interrupt baseline (3 panels)
  case2-step1-ga-scores    – G_a layer-support scores

Intervention panels (Step 3):
  case2-step3-placement-lat-sweep  – 2×2 percentile-curve placement view
  case2-step3-mc-lat-sweep         – single iopoll min_complete panel

Intervention results:
  case2-step3-placement-response – Δ̄_c^(v) vs. sqp (placement_relation)
  case2-step3-mc-response        – Δ̄_c^(v) vs. min_complete

Usage:
    python figures/plot_case2.py [--output-dir DIR]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import (
    MODE_ORDER, MODE_DISPLAY, MODE_COLORS, MODE_MARKERS,
    PCTS, PCT_LABELS,
    LAYER_ORDER, LAYER_LABELS, LAYER_COLORS, TAU_G,
    DIAG_DIR,
    ensure_output_dir,
    save_figure,
    load_base_exp, load_case_exp, load_ga_scores, load_ga_details, load_interv, load_interv2,
    plot_pct_curve, style_pct_ax,
    make_mode_legend_handles,
)

# ---------------------------------------------------------------------------
# Case Study 2 configuration (write, 4 KB, batch=32, sqp=2, uthr=1)
# ---------------------------------------------------------------------------

_CFG = {
    "label":     "Case Study 2",
    "case_key":  "case2",
    "case_csv":  "case2",
    "op":        "write",
    "bs_kb":     4,
    "batch":     32,
    "sqp":       2,
    "uthr":      1,
    "panel_a_title": "(a) End-to-end latency (baseline sweep)",
    "panel_b_title": "(b) Layer-anchored latency (trace-assisted re-evaluation)",
    "panel_c_title": "(c) $G_a$ layer-support scores",
}

# ---------------------------------------------------------------------------
# Intervention data files (Case Study 2)
# ---------------------------------------------------------------------------

SQPOLL_INTERV  = "case2_sqpoll_placement_statistical.csv"
INTERV2_CASE2  = "case2_min_complete_sweep_statistical.csv"
INTERV_CASE2   = "case2_min_complete_ref_statistical.csv"

SQP_ORDER  = [1, 2, 24, 48]
SQP_LABELS = {
    1:  "sqpc=1  (same-core)",
    2:  "sqpc=2  (baseline)",
    24: "sqpc=24 (other-socket)",
    48: "sqpc=48 (other-socket)",
}

MC_LINESTYLE = {1: "-", 2: "--", 4: ":"}
MC_LINEWIDTH = {1: 1.5, 2: 1.5, 4: 1.8}

_CASE2_STEP3_JSON  = DIAG_DIR / "case2"        / "diagnostic_results.json"
_CASE2_BASE_JSON   = DIAG_DIR / "case2"        / "diagnostic_results.json"
_INTERV_SQP_CASE2 = "case2_sqpoll_placement_statistical.csv"
_INTERV_MC_CASE2  = "case2_min_complete_sweep_statistical.csv"

_PCT_TO_COL = {
    "50":   "lat_median_p50",
    "90":   "lat_median_p90",
    "95":   "lat_median_p95",
    "99":   "lat_median_p99",
    "99.9": "lat_median_p999",
}

# ---------------------------------------------------------------------------
# ── Diagnostic panel helpers ─────────────────────────────────────────────
# ---------------------------------------------------------------------------

def _diag_panel_a(cfg: dict, df_a: pd.DataFrame, output_dir: Path) -> None:
    """End-to-end latency from the baseline sweep."""
    fig, ax = plt.subplots(figsize=(3.5, 2.9))
    for mode in MODE_ORDER:
        if mode not in df_a.index:
            continue
        plot_pct_curve(ax, df_a.loc[mode], mode)
    style_pct_ax(ax, title=cfg["panel_a_title"])
    ax.set_xlabel("Percentile", fontsize=11)
    ax.set_ylabel("Latency (µs)", fontsize=11)
    ax.tick_params(axis="both", labelsize=10)
    ax.legend(handles=make_mode_legend_handles(df_a.index), fontsize=10, loc="upper left")
    save_figure(fig, output_dir, "case2-step0-e2e-latency", target_mm=83.5)


def _diag_panel_b2_diff(cfg: dict, df_b: pd.DataFrame, output_dir: Path,
                         baseline_mode: str = "interrupt") -> None:
    """Δ layer latency vs. baseline_mode across 3 layer panels."""
    MODES_NON_BASE = [m for m in MODE_ORDER if m != baseline_mode]
    n_modes = len(MODES_NON_BASE)
    width   = 0.22
    x       = np.arange(len(PCTS))
    offsets = np.array([(j - (n_modes - 1) / 2.0) * width for j in range(n_modes)])

    fig, axes = plt.subplots(1, 3, figsize=(6.5, 2.7), gridspec_kw={"wspace": 0.08})

    _all_diffs: list[float] = []
    if baseline_mode in df_b.index:
        _base_row = df_b.loc[baseline_mode]
        for _layer in LAYER_ORDER:
            _base_meds = []
            for _p in PCTS:
                _col = f"{_layer}_{_p}_median"
                _val = float(_base_row[_col]) if _col in _base_row.index and not pd.isna(_base_row[_col]) else np.nan
                _base_meds.append(_val)
            for _mode in MODES_NON_BASE:
                if _mode not in df_b.index:
                    continue
                _row = df_b.loc[_mode]
                for _pi, _p in enumerate(PCTS):
                    _col = f"{_layer}_{_p}_median"
                    if _col in _row.index and not pd.isna(_row[_col]) and not np.isnan(_base_meds[_pi]):
                        _all_diffs.append(float(_row[_col]) - _base_meds[_pi])
    if _all_diffs:
        _pos = [v for v in _all_diffs if v > 0]
        _neg = [v for v in _all_diffs if v < 0]
        _ymax_shared = max(_pos) * 1.15 if _pos else 1.0
        _ymin_shared = min(_neg) * 1.15 if _neg else -1.0
    else:
        _ymin_shared, _ymax_shared = -1.0, 1.0

    for i, (layer, ax) in enumerate(zip(LAYER_ORDER, axes)):
        if baseline_mode not in df_b.index:
            continue
        base_row = df_b.loc[baseline_mode]
        base_medians = []
        for p in PCTS:
            col = f"{layer}_{p}_median"
            val = float(base_row[col]) if col in base_row.index and not pd.isna(base_row[col]) else np.nan
            base_medians.append(val)

        for j, mode in enumerate(MODES_NON_BASE):
            if mode not in df_b.index:
                continue
            row = df_b.loc[mode]
            diffs = []
            for pi, p in enumerate(PCTS):
                col = f"{layer}_{p}_median"
                if col in row.index and not pd.isna(row[col]) and not np.isnan(base_medians[pi]):
                    diffs.append(float(row[col]) - base_medians[pi])
                else:
                    diffs.append(0.0)
            ax.bar(x + offsets[j], diffs, width=width,
                   color=MODE_COLORS[mode], label=MODE_DISPLAY[mode],
                   alpha=0.85, edgecolor="white", zorder=2)

        ax.axhline(0, color="black", linewidth=0.9, linestyle="--", alpha=0.7, zorder=3)
        ax.set_ylim(_ymin_shared, _ymax_shared)
        ax.set_xticks(x)
        ax.set_xticklabels(PCT_LABELS, fontsize=10)
        ax.tick_params(axis="y", labelsize=10)
        ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.5)
        for spine in ax.spines.values():
            spine.set_visible(True)
        if i == 0:
            ax.set_ylabel(f"Δ Latency vs {MODE_DISPLAY[baseline_mode]} (µs)", fontsize=11)
        else:
            ax.tick_params(labelleft=False)
        ax.text(0.03, 0.97, LAYER_LABELS[layer], transform=ax.transAxes,
                fontsize=10, va="top", ha="left",
                bbox=dict(boxstyle="round,pad=0.25", facecolor="white", alpha=0.75, edgecolor="none"))

    legend_handles = [
        mpatches.Patch(color=MODE_COLORS[m], label=MODE_DISPLAY[m], alpha=0.85)
        for m in MODES_NON_BASE
    ]
    fig.legend(handles=legend_handles, ncol=len(MODES_NON_BASE), fontsize=10, framealpha=0.9,
               loc="upper right", bbox_to_anchor=(0.9, 1.02))
    fig.subplots_adjust(bottom=0.20)
    fig.supxlabel("Percentile", fontsize=11, y=0.05)
    save_figure(fig, output_dir, "case2-step1-layer-decomp", target_mm=163.6)


def _diag_panel_c(cfg: dict, ga_scores: dict, output_dir: Path,
                   ga_details: dict | None = None) -> None:
    """Vertical bar chart of G_a per layer with τ_G dashed line."""
    layers  = LAYER_ORDER
    values  = [ga_scores[l] for l in layers]
    colors  = [LAYER_COLORS[l] for l in layers]
    xlabels = [LAYER_LABELS[l].replace("-anchored", "") for l in layers]
    x       = np.arange(len(layers))

    fig, ax = plt.subplots(figsize=(3.0, 2.7))
    ax.bar(x, values, width=0.50, color=colors, edgecolor="white", alpha=0.85, zorder=2)
    ax.axhline(TAU_G, color="black", linestyle="--", linewidth=1.1,
               label="Strong-support threshold", zorder=3)
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels, fontsize=10)
    ax.set_xlabel("Layer-anchored interval", fontsize=11)
    ax.set_ylabel("$G_a$ score", fontsize=11)
    ax.set_ylim(0, min(0.62, max(TAU_G * 1.55, max(values) * 1.30)))
    legend_handles = [
        mlines.Line2D([], [], color="black", linestyle="--", linewidth=1.1,
                      label="Strong-support threshold"),
    ]
    ax.legend(handles=legend_handles, fontsize=10, loc="upper right", framealpha=0.9)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.5, zorder=1)
    for spine in ax.spines.values():
        spine.set_visible(True)
    save_figure(fig, output_dir, "case2-step1-ga-scores", target_mm=74.8)


# ---------------------------------------------------------------------------
# Public: diagnostic panels
# ---------------------------------------------------------------------------

def make_diagnostic_panels(output_dir: Path) -> None:
    """Generate all Case Study 2 diagnostic panels (Steps 0 and 1)."""
    cfg = _CFG
    df_base = load_base_exp()
    df_case = load_case_exp(cfg["case_csv"])
    ga_scores  = load_ga_scores(cfg["case_key"])
    ga_details = load_ga_details(cfg["case_key"])

    mask_a = (
        (df_base["op"]     == cfg["op"])
        & (df_base["bs_kb"] == cfg["bs_kb"])
        & (df_base["batch"] == cfg["batch"])
        & (df_base["sqp"]   == cfg["sqp"])
        & (df_base["uthr"]  == cfg["uthr"])
    )
    df_a = df_base[mask_a].set_index("mode")

    mask_b = (
        (df_case["ftrace"]  == "on")
        & (df_case["op"]    == cfg["op"])
        & (df_case["bs_kb"] == cfg["bs_kb"])
        & (df_case["batch"] == cfg["batch"])
        & (df_case["sqp"]   == cfg["sqp"])
        & (df_case["uthr"]  == cfg["uthr"])
    )
    df_b = df_case[mask_b].set_index("mode")

    _diag_panel_a(cfg, df_a, output_dir)
    _diag_panel_b2_diff(cfg, df_b, output_dir, baseline_mode="interrupt")
    _diag_panel_c(cfg, ga_scores, output_dir, ga_details=ga_details)


# ---------------------------------------------------------------------------
# ── Intervention sweep helpers ──────────────────────────────────────────
# ---------------------------------------------------------------------------

def _get_sqp_row(df: pd.DataFrame, mode: str, sqp: int) -> pd.Series | None:
    mask = (df["mode"] == mode) & (df["sqp"] == sqp)
    sub = df[mask]
    if sub.empty:
        return None
    return sub.iloc[0]


def _get_mc_row(df: pd.DataFrame, mode: str, mc: int) -> pd.Series | None:
    mask = (df["mode"] == mode) & (df["min_complete"] == mc)
    sub = df[mask]
    if sub.empty:
        return None
    return sub.iloc[0]


def _draw_placement_bar_subplot(
    ax: plt.Axes,
    df: pd.DataFrame,
    pct_key: str,
    pct_label: str,
    log_scale: bool = False,
) -> None:
    n_modes   = len(MODE_ORDER)
    bar_width = 0.18
    offsets   = np.array([(-1.5 + i) * bar_width for i in range(n_modes)])
    x_pos     = np.arange(len(SQP_ORDER))

    for i, mode in enumerate(MODE_ORDER):
        medians, lo_errs, hi_errs = [], [], []
        for sqp in SQP_ORDER:
            row = _get_sqp_row(df, mode, sqp)
            if row is not None:
                m  = float(row[f"lat_median_{pct_key}"])
                lo = float(row[f"lat_ci_lower_{pct_key}"])
                hi = float(row[f"lat_ci_upper_{pct_key}"])
            else:
                m = lo = hi = 0.0
            medians.append(m)
            lo_errs.append(m - lo)
            hi_errs.append(hi - m)

        ax.bar(x_pos + offsets[i], medians, width=bar_width,
               color=MODE_COLORS[mode], zorder=3)
        ax.errorbar(x_pos + offsets[i], medians, yerr=[lo_errs, hi_errs],
                    fmt="none", color="#333333",
                    elinewidth=0.8, capsize=2, capthick=0.8, zorder=4)

    ax.set_xticks(x_pos)
    ax.set_xticklabels([str(s) for s in SQP_ORDER], fontsize=10)
    ax.set_ylabel(f"{pct_label} Latency (µs)", fontsize=11)
    ax.tick_params(axis="both", labelsize=10)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.6, zorder=0)
    for spine in ax.spines.values():
        spine.set_visible(True)

    if log_scale:
        ax.set_yscale("log")
        ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: f"{v:.0f}"))
        ax.yaxis.set_minor_formatter(ticker.NullFormatter())
    else:
        ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: f"{v:.0f}"))


def _draw_panel_iopoll_mc(ax: plt.Axes, df: pd.DataFrame) -> None:
    for mode in ["interrupt", "sqpoll", "sqpoll_iopoll"]:
        row = _get_mc_row(df, mode, 1)
        if row is None:
            continue
        plot_pct_curve(ax, row, mode, label=MODE_DISPLAY[mode], linestyle="-")
    for mc in [1, 2, 4]:
        row = _get_mc_row(df, "iopoll", mc)
        if row is None:
            continue
        plot_pct_curve(ax, row, "iopoll",
                       label=f"{MODE_DISPLAY['iopoll']}  mc={mc}", linestyle=MC_LINESTYLE[mc], zorder=3)
    style_pct_ax(ax, title="iopoll min_complete sweep (iopoll only)")
    ref_handles = make_mode_legend_handles(["interrupt", "sqpoll", "sqpoll_iopoll"], linestyle_override="-")
    iopoll_handles = [
        mlines.Line2D([], [], color=MODE_COLORS["iopoll"],
                      marker=MODE_MARKERS["iopoll"], markersize=5,
                      linestyle=MC_LINESTYLE[mc], linewidth=MC_LINEWIDTH[mc],
                      label=f"{MODE_DISPLAY['iopoll']}  mc={mc}")
        for mc in [1, 2, 4]
    ]
    ax.legend(handles=ref_handles + iopoll_handles, fontsize=9, ncol=1, loc="upper left", framealpha=0.85)


# ---------------------------------------------------------------------------
# Public: standalone intervention panels
# ---------------------------------------------------------------------------

def save_iopoll_mc_single(output_dir: Path) -> None:
    """Save case2-step3-mc-lat-sweep: single iopoll min_complete sweep panel."""
    df_mc2a = load_interv2(INTERV2_CASE2)
    fig, ax = plt.subplots(1, 1, figsize=(3.0, 2.4))
    _draw_panel_iopoll_mc(ax, df_mc2a)
    ax.set_xlabel("Percentile", fontsize=11)
    ax.set_ylabel("Latency (µs)", fontsize=11)
    ax.tick_params(axis="both", labelsize=10)
    fig.tight_layout()
    save_figure(fig, output_dir, "case2-step3-mc-lat-sweep", target_mm=74.8)


_SQP_PANEL_TITLES: dict[int, str] = {
    1:  "sqpc=1  (same-core)",
    2:  "sqpc=2  (baseline)",
    24: "sqpc=24 (other-socket)",
    48: "sqpc=48 (other-socket)",
}
_FS_TITLE  = 11
_FS_LABEL  = 11
_FS_TICK   = 10
_FS_LEGEND = 10


def save_placement_pct_sweep(output_dir: Path) -> None:
    """Save case2-step3-placement-lat-sweep: 2×2 percentile-curve panels, one per sqp."""
    df = load_interv(SQPOLL_INTERV)
    fig, axes = plt.subplots(2, 2, figsize=(7.0, 5.7))

    for ax, sqp in zip(axes.flat, SQP_ORDER):
        for mode in MODE_ORDER:
            row = _get_sqp_row(df, mode, sqp)
            if row is None:
                continue
            plot_pct_curve(ax, row, mode, label=MODE_DISPLAY[mode], linewidth=2.5)

        style_pct_ax(ax)
        ax.set_yscale("log")
        fmt = ticker.FuncFormatter(lambda x, pos: f"{x:g}")
        ax.yaxis.set_major_formatter(fmt)
        ax.yaxis.set_minor_locator(ticker.LogLocator(subs=[2, 5]))
        ax.yaxis.set_minor_formatter(fmt)
        ax.set_xlabel("Percentile", fontsize=_FS_LABEL)
        ax.set_ylabel("Latency (µs)", fontsize=_FS_LABEL)
        ax.tick_params(axis="both", which="major", labelsize=_FS_TICK)
        ax.tick_params(axis="y",    which="minor", labelsize=_FS_TICK)
        ax.text(0.03, 0.97, _SQP_PANEL_TITLES[sqp],
                transform=ax.transAxes, fontsize=_FS_TITLE,
                verticalalignment="top", horizontalalignment="left",
                bbox=dict(boxstyle="round,pad=0.3", fc="white", ec="none", alpha=0.75))

    handles = make_mode_legend_handles()
    fig.tight_layout(h_pad=4.0, w_pad=3.0)
    fig.subplots_adjust(top=0.91)
    fig.legend(handles=handles, ncol=len(MODE_ORDER), fontsize=_FS_LEGEND, framealpha=0.9,
               loc="upper center", bbox_to_anchor=(0.5, 0.99))
    save_figure(fig, output_dir, "case2-step3-placement-lat-sweep", target_mm=170.5)


# ---------------------------------------------------------------------------
# Public: intervention panels
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# ── Intervention result helpers ──────────────────────────────────────────
# ---------------------------------------------------------------------------

def _load_case2_step3_candidate(handle: str) -> dict | None:
    import json as _json
    if not _CASE2_STEP3_JSON.exists():
        return None
    try:
        with open(_CASE2_STEP3_JSON) as f:
            data = _json.load(f)
        step3 = data[0].get("step3")
        if not step3:
            return None
        for cr in step3.get("candidate_results", []):
            if cr.get("handle") == handle or cr.get("knob") == handle:
                return cr
    except Exception:
        pass
    return None


def _build_placement_Tc() -> list | None:
    import json as _json
    import sys as _sys
    _root = str(REPO_ROOT)
    if _root not in _sys.path:
        _sys.path.insert(0, _root)
    try:
        from src.diagnostic_protocol.step3.response_metrics import build_Tc
        with open(_CASE2_BASE_JSON) as f:
            data = _json.load(f)
        s0 = data[0]["step0"]
        s2 = data[0]["step2"]
        u0: set[tuple[str, str, str]] = {tuple(entry) for entry in s0["U0"]}  # type: ignore[assignment]
        for cand in s2.get("candidates", []):
            if cand.get("knob") == "placement_relation":
                tc_list = build_Tc(cand, u0)
                return [[[ma, mb], pct, sign] for (ma, mb), pct, sign in tc_list]
    except Exception:
        pass
    return None


def _compute_placement_delta_bars() -> dict[int, float]:
    """Compute Δ̄_c^(v) for placement_relation (sqp sweep) from the statistical CSV."""
    T_c = _build_placement_Tc()
    if not T_c:
        T_c = [
            [["interrupt", "sqpoll_iopoll"], "95",   -1],
            [["interrupt", "sqpoll_iopoll"], "99.9", -1],
            [["interrupt", "sqpoll"],        "99",   -1],
            [["interrupt", "iopoll"],        "95",   -1],
            [["interrupt", "sqpoll_iopoll"], "50",   -1],
            [["interrupt", "iopoll"],        "50",   -1],
            [["interrupt", "sqpoll"],        "95",   -1],
            [["interrupt", "sqpoll"],        "50",   -1],
            [["interrupt", "iopoll"],        "99",   -1],
            [["interrupt", "sqpoll_iopoll"], "99",   -1],
        ]

    import json as _json
    _params_path = DIAG_DIR.parent / "config" / "params.json"
    try:
        with open(_params_path) as _f:
            _params = _json.load(_f)
        omega_p: dict = _params.get("omega_p", {})
    except Exception:
        omega_p = {"50": 1.0, "90": 0.5, "95": 0.5, "99": 1.0, "99.9": 0.24}

    df = load_interv(_INTERV_SQP_CASE2)
    result: dict = {}
    for sqp_val in sorted(df["sqp"].unique()):
        sub = df[df["sqp"] == sqp_val]
        rows_by_mode = {m: sub[sub["mode"] == m] for m in sub["mode"].unique()}
        wsum, wt_sum = 0.0, 0.0
        for entry in T_c:
            (ma, mb), pct, sign = entry[0], entry[1], entry[2]
            col = _PCT_TO_COL.get(pct)
            if col is None:
                continue
            row_ma = rows_by_mode.get(ma)
            row_mb = rows_by_mode.get(mb)
            if row_ma is None or row_ma.empty or row_mb is None or row_mb.empty:
                continue
            w = omega_p.get(pct, 1.0)
            delta = sign * (float(row_ma.iloc[0][col]) - float(row_mb.iloc[0][col]))
            wsum += w * delta
            wt_sum += w
        if wt_sum > 0:
            result[int(sqp_val)] = wsum / wt_sum
    return result


def _load_case2_mc_delta_bars() -> dict[int, float] | None:
    cr = _load_case2_step3_candidate("min_complete")
    if cr is None:
        return None
    profile = cr.get("response_profile")
    if not profile:
        return None
    return {
        int(v): entry["delta_bar"]
        for v, entry in profile.items()
        if entry.get("delta_bar") is not None
    }


def _compute_case2_mc_delta_bars_from_csv(df: pd.DataFrame) -> dict[int, float]:
    """Fallback: compute Case2 min_complete Δ̄_c^(v) from the iopoll_interv2 CSV."""
    import json as _json
    _params_path = DIAG_DIR.parent / "config" / "params.json"
    try:
        with open(_params_path) as _f:
            _params = _json.load(_f)
        omega_p: dict = _params.get("omega_p", {})
    except Exception:
        omega_p = {"50": 1.0, "90": 0.5, "95": 0.5, "99": 1.0, "99.9": 0.24}

    T_c_pcts = {
        "iopoll":        ["50", "95", "99"],
        "sqpoll":        ["50", "95", "99"],
        "sqpoll_iopoll": ["50", "95", "99", "99.9"],
    }
    pct_col = {"50": "p50", "90": "p90", "95": "p95", "99": "p99", "99.9": "p999"}

    ref_rows = {
        mode: df[(df["mode"] == mode) & (df["min_complete"] == 1)].iloc[0]
        for mode in T_c_pcts
        if not df[(df["mode"] == mode) & (df["min_complete"] == 1)].empty
    }
    int_rows_v1 = df[(df["mode"] == "interrupt") & (df["min_complete"] == 1)]
    if int_rows_v1.empty:
        return {}
    int_row = int_rows_v1.iloc[0]

    result: dict = {}
    for mc in sorted(df["min_complete"].unique()):
        iopoll_sub = df[(df["mode"] == "iopoll") & (df["min_complete"] == mc)]
        if iopoll_sub.empty:
            continue
        iopoll_row = iopoll_sub.iloc[0]
        wsum, wt_sum = 0.0, 0.0
        for target_mode, pcts in T_c_pcts.items():
            if target_mode == "iopoll":
                tar_row = iopoll_row
            else:
                tar_row = ref_rows.get(target_mode)
                if tar_row is None:
                    continue
            for pct in pcts:
                col = f"lat_median_{pct_col[pct]}"
                w = omega_p.get(pct, 1.0)
                delta = float(tar_row[col]) - float(int_row[col])
                wsum += w * delta
                wt_sum += w
        if wt_sum > 0:
            result[int(mc)] = wsum / wt_sum
    return result


def _render_intervr_bar_chart(ax: plt.Axes, x_pos: list[int], gaps: list[float],
                               bar_color: str, v0_idx: int = 0) -> None:
    for x, g in zip(x_pos, gaps):
        ax.bar(x, g, width=0.55, color=bar_color, alpha=0.80, edgecolor="white", zorder=2)
    y_min  = min(gaps)
    y_max  = max(gaps)
    y_span = max(abs(y_min), abs(y_max), 1.0)
    ax.axhline(0, color="black", linewidth=1.0, linestyle="--", alpha=0.85, zorder=3)
    bottom = 0.0 if y_min >= 0 else y_min - y_span * 0.08
    top    = y_max + y_span * 0.08
    ax.set_ylim(bottom, top)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.5, zorder=1)
    for spine in ax.spines.values():
        spine.set_visible(True)


# ---------------------------------------------------------------------------
# Public: intervention results
# ---------------------------------------------------------------------------

def save_intervention_result_placement(output_dir: Path) -> None:
    """Generate case2-step3-placement-response: Δ̄_c^(v) vs. sqp."""
    delta_bars = _compute_placement_delta_bars()
    print(f"[info] case2-step3-placement-response: computed {len(delta_bars)} sqp points from CSV")

    sqp_values = sorted(delta_bars.keys())
    gaps       = [delta_bars[sqp] for sqp in sqp_values]
    x_pos      = list(range(len(sqp_values)))
    v0_idx     = sqp_values.index(2) if 2 in sqp_values else 0

    fig, ax = plt.subplots(figsize=(2.0, 2.8))
    _render_intervr_bar_chart(ax, x_pos, gaps, MODE_COLORS["sqpoll"], v0_idx)
    ax.set_xticks(x_pos)
    ax.set_xticklabels([str(sqp) for sqp in sqp_values], fontsize=10)
    ax.tick_params(axis="y", labelsize=10)
    ax.set_xlabel("sqpc", fontsize=11)
    ax.set_ylabel("Aggregated gap (μs)", fontsize=11)
    save_figure(fig, output_dir, "case2-step3-placement-response", target_mm=48.7)


def save_intervention_result_mc(output_dir: Path) -> None:
    """Generate case2-step3-mc-response: Δ̄_c^(v) vs. min_complete."""
    delta_bars = _load_case2_mc_delta_bars()
    source = "step3 JSON"
    if delta_bars is None:
        df = load_interv2(_INTERV_MC_CASE2)
        delta_bars = _compute_case2_mc_delta_bars_from_csv(df)
        source = "statistical CSV (fallback)"
    print(f"[info] case2-step3-mc-response: loaded delta_bar values from {source}")

    mc_values = sorted(delta_bars.keys())
    gaps      = [delta_bars[mc] for mc in mc_values]
    x_pos     = list(range(len(mc_values)))

    fig, ax = plt.subplots(figsize=(2.0, 2.8))
    _render_intervr_bar_chart(ax, x_pos, gaps, MODE_COLORS["iopoll"], v0_idx=0)
    ax.set_xticks(x_pos)
    ax.set_xticklabels([str(mc) for mc in mc_values], fontsize=10)
    ax.tick_params(axis="y", labelsize=10)
    ax.set_xlabel("min_complete", fontsize=11)
    ax.set_ylabel("Aggregated gap (μs)", fontsize=11)
    save_figure(fig, output_dir, "case2-step3-mc-response", target_mm=47.0)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Case Study 2 figures.")
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()

    output_dir = args.output_dir if args.output_dir else ensure_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)

    print("[info] Generating Case Study 2 diagnostic panels ...")
    make_diagnostic_panels(output_dir)

    print("[info] Generating Case Study 2 intervention panels ...")
    make_intervention_panels(output_dir)
    save_placement_pct_sweep(output_dir)
    save_iopoll_mc_single(output_dir)

    print("[info] Generating Case Study 2 intervention results ...")
    save_intervention_result_placement(output_dir)
    save_intervention_result_mc(output_dir)


if __name__ == "__main__":
    main()
