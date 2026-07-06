"""
Generate RocksDB case study figures for the paper.

Step 0 profile:
  rocksdb-step0-e2e-latency – percentile latency for selected condition

Step 1 G_a score:
  rocksdb-step1-gscore – G_a layer-support bar chart

Step 3 interventions:
  rocksdb-step3-interventions – ΔR_c per candidate + threshold

Backend comparison (Table 5):
  rocksdb-backend-comparison – grouped bar chart of p50 latency across 6 backends

Usage:
    python figures/plot_rocksdb.py [--output-dir DIR]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.ticker as ticker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import (
    MODE_DISPLAY, MODE_COLORS, MODE_MARKERS, MODE_LINESTYLES,
    PCT_X,
    LAYER_ORDER, LAYER_COLORS, TAU_G,
    ensure_output_dir,
    save_figure,
    style_pct_ax,
    make_mode_legend_handles,
)

# ---------------------------------------------------------------------------
# Hard-coded data from RocksDB diagnostic results (sweep_20260424_220153)
# ---------------------------------------------------------------------------

# Step 0: 36 conditions (uring-mode only) — structure labels + M+ + polarity
# Columns: (bs, th, vs_kb, label, phi, selected, m_plus, polarity)
STEP0_CONDITIONS = [
    (16,  1,  4,  "one-vs-all",  0.3085, False,    "sqpoll",        "slow"),
    (16,  1, 16,  "mixed/weak",  0.2702, False,    None,            None),
    (16,  1, 32,  "one-vs-all",  0.1802, False,    "iopoll",        "slow"),
    (16,  2,  4,  "one-vs-all",  0.1611, False,    "sqpoll",        "slow"),
    (16,  2, 16,  "mixed/weak",  0.1120, False,    None,            None),
    (16,  2, 32,  "one-vs-all",  0.2727, False,    "iopoll",        "slow"),
    (16,  4,  4,  "mixed/weak",  0.2321, False,    None,            None),
    (16,  4, 16,  "mixed/weak",  0.1124, False,    None,            None),
    (16,  4, 32,  "one-vs-all",  0.2428, False,    "sqpoll_iopoll", "fast"),
    (16,  8,  4,  "mixed/weak",  0.1108, False,    None,            None),
    (16,  8, 16,  "one-vs-all",  0.4819, True,     "sqpoll_iopoll", "fast"),  # ← selected
    (16,  8, 32,  "one-vs-all",  0.1488, False,    "sqpoll_iopoll", "fast"),
    (32,  1,  4,  "one-vs-all",  0.2796, False,    "sqpoll",        "slow"),
    (32,  1, 16,  "one-vs-all",  0.2522, False,    "iopoll",        "slow"),
    (32,  1, 32,  "mixed/weak",  0.3339, False,    None,            None),
    (32,  2,  4,  "one-vs-all",  0.3206, False,    "iopoll",        "slow"),
    (32,  2, 16,  "mixed/weak",  0.1037, False,    None,            None),
    (32,  2, 32,  "mixed/weak",  0.1040, False,    None,            None),
    (32,  4,  4,  "mixed/weak",  0.2462, False,    None,            None),
    (32,  4, 16,  "one-vs-all",  0.3957, False,    "sqpoll_iopoll", "fast"),
    (32,  4, 32,  "one-vs-all",  0.3581, False,    "sqpoll",        "slow"),
    (32,  8,  4,  "mixed/weak",  0.1621, False,    None,            None),
    (32,  8, 16,  "one-vs-all",  0.1645, False,    "sqpoll_iopoll", "fast"),
    (32,  8, 32,  "mixed/weak",  0.2680, False,    None,            None),
    (64,  1,  4,  "one-vs-all",  0.2800, False,    "iopoll",        "slow"),
    (64,  1, 16,  "mixed/weak",  0.3325, False,    None,            None),
    (64,  1, 32,  "mixed/weak",  0.2040, False,    None,            None),
    (64,  2,  4,  "mixed/weak",  0.0713, False,    None,            None),
    (64,  2, 16,  "mixed/weak",  0.3258, False,    None,            None),
    (64,  2, 32,  "mixed/weak",  0.0812, False,    None,            None),
    (64,  4,  4,  "one-vs-all",  0.2945, False,    "iopoll",        "slow"),
    (64,  4, 16,  "one-vs-all",  0.1503, False,    "sqpoll",        "slow"),
    (64,  4, 32,  "mixed/weak",  0.1846, False,    None,            None),
    (64,  8,  4,  "one-vs-all",  0.3846, False,    "sqpoll_iopoll", "fast"),
    (64,  8, 16,  "mixed/weak",  0.1262, False,    None,            None),
    (64,  8, 32,  "mixed/weak",  0.1062, False,    None,            None),
]

# Raw data path for Step 0 profile and Table 5 (loaded at runtime from CSV)
_SWEEP_CSV = (
    Path(__file__).resolve().parent.parent
    / "data" / "rocksdb" / "step0_step1_sweep" / "merged.csv"
)
# CSV mode name → canonical (plot) mode name
_ROCKSDB_MODE_MAP: dict[str, str] = {
    "uring":               "interrupt",
    "uring_iopoll":        "iopoll",
    "uring_sqpoll":        "sqpoll",
    "uring_sqpoll_iopoll": "sqpoll_iopoll",
    "default":             "default",
    "direct":              "direct",
}
_TARGET_THETA_BS, _TARGET_THETA_TH, _TARGET_THETA_VS = 16, 8, 16384
_PCT_COLS = ["p50_us", "p90_us", "p95_us", "p99_us", "p999_us"]


def _load_step0_profile() -> dict[str, list[float]]:
    """Load e2e percentile profile for TARGET_THETA (bs=16, th=8, vs=16KB) from sweep CSV."""
    import statistics
    import pandas as pd
    df = pd.read_csv(_SWEEP_CSV)
    df = df[
        (df["batch_size"] == _TARGET_THETA_BS)
        & (df["threads"] == _TARGET_THETA_TH)
        & (df["value_size_bytes"] == _TARGET_THETA_VS)
    ]
    result: dict[str, list[float]] = {}
    for csv_mode, canon in _ROCKSDB_MODE_MAP.items():
        if canon in ("default", "direct"):
            continue
        rows = df[df["mode"] == csv_mode]
        if rows.empty:
            continue
        result[canon] = [
            statistics.median(rows[c].dropna().tolist()) for c in _PCT_COLS
        ]
    return result


# Step 1: G_a layer support
# Loaded at runtime from analysis/rocksdb/diagnostic_results.json by save_step1_gscore().
# Do not hardcode here; run scripts/reproduce/diagnostic_rocksdb.sh to regenerate the JSON.
_ROCKSDB_DIAG_JSON = (
    Path(__file__).resolve().parent.parent / "analysis" / "rocksdb" / "diagnostic_results.json"
)


def _load_step1_ga() -> dict:
    """Load G_a values from analysis/rocksdb/diagnostic_results.json."""
    data = json.loads(_ROCKSDB_DIAG_JSON.read_text())
    layer_support = data[0]["step1"]["layer_support"]
    return {layer: layer_support[layer]["G_a"] for layer in ("uring", "block", "nvme")}

# Step 3: intervention result colors (keyed by family name)
_STEP3_FAMILY_COLORS: dict[str, str] = {
    "iopoll_completion": "#006BA4",
    "irq_completion":    "#FF800E",
}


def _load_step3_interventions() -> list[dict]:
    """Load Step-3 intervention results from analysis/rocksdb/diagnostic_results.json."""
    data = json.loads(_ROCKSDB_DIAG_JSON.read_text())
    results = []
    for c in data[0]["step3"]["candidate_results"]:
        cand = c.get("candidate", {})
        summ = c.get("summary") or {}
        outc = c.get("outcome") or {}
        results.append({
            "family":   cand.get("family", ""),
            "handle":   cand.get("handle", ""),
            "label":    f"{cand.get('family', '')}\n/{cand.get('handle', '')}",
            "delta_Rc": summ.get("delta_R", float("nan")),
            "R_cov":    summ.get("R_cov", 0.0),
            "R_star":   summ.get("R_star", 0.0),
            "v_star":   outc.get("v_star", 0),
            "verdict":  outc.get("label", ""),
        })
    return results


TAU_DELTA_R = 0.15

# Step 1: per-IO layer latency — 10-round medians from ftrace-on data (µs)
STEP1_LAYER_PCT_X   = [0, 1, 2, 3, 4]
STEP1_LAYER_PCT_LBL = ["p50", "p90", "p95", "p99", "p99.9"]
STEP1_LAYER_DATA = {
    "uring": {
        "interrupt":     [1117.2, 1821.7, 1910.5, 1982.2, 1998.2],
        "iopoll":        [ 984.7, 1767.8, 1881.4, 1975.9, 1997.6],
        "sqpoll":        [1079.3, 1814.7, 1907.4, 1981.4, 1998.1],
        "sqpoll_iopoll": [1042.1, 1806.4, 1903.1, 1980.6, 1998.1],
    },
    "block": {
        "interrupt":     [5.1,  9.1,  9.6, 12.7, 19.8],
        "iopoll":        [5.1,  9.2,  9.7, 16.4, 24.7],
        "sqpoll":        [5.1,  9.2,  9.8, 16.4, 22.6],
        "sqpoll_iopoll": [5.2,  9.3,  9.8, 17.3, 25.5],
    },
    "nvme": {
        "interrupt":     [5.1,  9.2,  9.7, 15.1, 22.9],
        "iopoll":        [5.2,  9.3,  9.8, 17.5, 25.2],
        "sqpoll":        [5.2,  9.3,  9.9, 19.9, 29.4],
        "sqpoll_iopoll": [5.2,  9.3,  9.8, 18.4, 28.6],
    },
}

# ---------------------------------------------------------------------------
# Table 5 data (§5.5.2 — 6 WAL backends, 4 representative conditions)
# ---------------------------------------------------------------------------

TABLE5_CONDITIONS = [
    "32 / 1 / 4 KB",
    "32 / 8 / 4 KB",
    "32 / 8 / 16 KB",
    "64 / 8 / 32 KB",
]

# Four representative conditions (bs, threads, value_size_bytes) for Table 5
_TABLE5_THETAS = [(32, 1, 4096), (32, 8, 4096), (32, 8, 16384), (64, 8, 32768)]


def _load_table5_data() -> dict[str, list[tuple[float, float]]]:
    """Load p50 mean±std per (mode, condition) from sweep CSV for Table 5."""
    import statistics
    import pandas as pd
    t5_modes = ["default", "direct", "interrupt", "iopoll", "sqpoll", "sqpoll_iopoll"]
    df = pd.read_csv(_SWEEP_CSV)
    result: dict[str, list[tuple[float, float]]] = {m: [] for m in t5_modes}
    for bs, th, vs in _TABLE5_THETAS:
        sub = df[
            (df["batch_size"] == bs)
            & (df["threads"] == th)
            & (df["value_size_bytes"] == vs)
        ]
        for csv_mode, canon in _ROCKSDB_MODE_MAP.items():
            if canon not in result:
                continue
            vals = sub[sub["mode"] == csv_mode]["p50_us"].dropna().tolist()
            mean = statistics.mean(vals) if vals else float("nan")
            std  = statistics.stdev(vals) if len(vals) > 1 else 0.0
            result[canon].append((mean, std))
    return result

# ---------------------------------------------------------------------------
# Color helpers
# ---------------------------------------------------------------------------

_LABEL_COLOR = {
    "one-vs-all": "#006BA4",
    "mixed/weak": "#CFCFCF",
}

_VERDICT_COLOR = {"Inconclusive": "#ABABAB"}

_MPLUS_CELL_COLOR = {
    "iopoll":        "#0072B2",
    "sqpoll":        "#CC79A7",
    "sqpoll_iopoll": "#009E73",
}

SELECTED_EDGE_COLOR = "#C85200"

# Table 5: 6-backend color palette (extends utils MODE_COLORS with default/direct)
_T5_TC = {
    "blue":        "#006BA4",
    "orange":      "#FF800E",
    "sky":         "#5F9ED1",
    "dark_orange": "#C85200",
    "light_blue":  "#A2C8EC",
    "green":       "#009E73",
    "gray":        "#ABABAB",
    "dark_gray":   "#595959",
}
_T5_MODE_ORDER = ["default", "direct", "interrupt", "iopoll", "sqpoll", "sqpoll_iopoll"]
_T5_MODE_COLORS = {
    "default":       _T5_TC["dark_gray"],
    "direct":        _T5_TC["gray"],
    "interrupt":     _T5_TC["blue"],
    "iopoll":        _T5_TC["green"],
    "sqpoll":        _T5_TC["orange"],
    "sqpoll_iopoll": _T5_TC["dark_orange"],
}
_T5_MODE_DISPLAY = {
    "default":       "default",
    "direct":        "direct",
    "interrupt":     "intr",
    "iopoll":        "iop",
    "sqpoll":        "sqp",
    "sqpoll_iopoll": "sqp+iop",
}


# ---------------------------------------------------------------------------
# Step 0 drawing helpers
# ---------------------------------------------------------------------------

def _draw_panel_b_profile(ax: plt.Axes, step0_profile: dict) -> None:
    """(b) Percentile profile for selected condition bs=16, th=8, vs=16KB."""
    for mode in ["interrupt", "iopoll", "sqpoll", "sqpoll_iopoll"]:
        vals   = [v / 1000 for v in step0_profile[mode]]  # µs → ms
        ax.plot(PCT_X, vals,
                color=MODE_COLORS[mode], marker=MODE_MARKERS[mode], markersize=5,
                linestyle=MODE_LINESTYLES[mode], linewidth=1.5,
                label=MODE_DISPLAY[mode], zorder=2)

    style_pct_ax(ax, ylabel="Latency (ms)")
    ax.set_xlabel("Percentile", fontsize=10)
    ax.set_ylabel("Latency (ms)", fontsize=10)
    ax.tick_params(axis="both", labelsize=9)
    ax.legend(
        handles=make_mode_legend_handles(["interrupt", "iopoll", "sqpoll", "sqpoll_iopoll"]),
        fontsize=9, loc="best", framealpha=0.85,
    )


# ---------------------------------------------------------------------------
# Step 1 drawing helpers
# ---------------------------------------------------------------------------

def _draw_panel_a_g_score(ax: plt.Axes, step1_ga: dict) -> None:
    """Step 1 — G_a layer support bar chart."""
    layers    = LAYER_ORDER
    ga_vals   = [step1_ga[l] for l in layers]
    x_pos     = list(range(len(layers)))
    x_labels  = ["uring", "block", "NVMe"]

    ax.bar(x_pos, ga_vals, width=0.50,
           color=[LAYER_COLORS[l] for l in layers],
           alpha=0.85, edgecolor="white", zorder=2)
    ax.axhline(TAU_G, color="black", linestyle="--", linewidth=1.2,
               label="Decision\nthreshold", zorder=3)
    ax.set_xticks(x_pos)
    ax.set_xticklabels(x_labels, fontsize=12)
    ax.set_ylabel("$G_a$ score", fontsize=13)
    ax.tick_params(axis="y", labelsize=12)
    ax.set_xlim(-0.65, len(layers) - 0.35)
    ymax = max(ga_vals) * 1.50
    ax.set_ylim(0, max(ymax, TAU_G * 1.6))
    ax.legend(fontsize=12, loc="best", framealpha=0.9)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.6)
    for spine in ax.spines.values():
        spine.set_visible(True)


# ---------------------------------------------------------------------------
# Step 3 drawing helpers
# ---------------------------------------------------------------------------

def _draw_panel_b_step3(ax: plt.Axes, step3_interventions: list[dict]) -> None:
    """Step 3 — ΔR_c per candidate + τ_ΔR threshold line."""
    x = list(range(len(step3_interventions)))
    _LABEL_SHORT = {"min_complete": "min_comp", "taskrun_policy": "taskrun"}
    xlabels = [_LABEL_SHORT.get(c["handle"], c["handle"]) for c in step3_interventions]

    for xi, cand in zip(x, step3_interventions):
        color = _STEP3_FAMILY_COLORS.get(cand["family"], "#ABABAB")
        ax.bar(xi, cand["delta_Rc"], width=0.50,
               color=color, alpha=0.85, edgecolor="white")

    ax.axhline(TAU_DELTA_R, color="black", linestyle="--", linewidth=1.2,
               label="Decision\nthreshold")
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels, fontsize=10)
    ax.set_ylabel(r"Response span $\Delta R_c$", fontsize=11)
    ax.tick_params(axis="y", labelsize=10)
    ax.set_xlim(-0.6, 1.6)
    ax.set_ylim(0, TAU_DELTA_R * 1.6)
    ax.legend(fontsize=10, loc="best", framealpha=0.9)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.6)
    for spine in ax.spines.values():
        spine.set_visible(True)


# ---------------------------------------------------------------------------
# Public: Step 0
# ---------------------------------------------------------------------------

def save_step0_b(output_dir: Path) -> None:
    """Save rocksdb-step0-e2e-latency: percentile latency for selected condition."""
    step0_profile = _load_step0_profile()
    fig, ax = plt.subplots(figsize=(2.5, 2.36))
    _draw_panel_b_profile(ax, step0_profile)
    fig.tight_layout()
    save_figure(fig, output_dir, "rocksdb-step0-e2e-latency", target_mm=57.4)


# ---------------------------------------------------------------------------
# Public: Step 1
# ---------------------------------------------------------------------------

def save_step1_gscore(output_dir: Path) -> None:
    """Save rocksdb-step1-gscore: G_a layer support bar chart."""
    step1_ga = _load_step1_ga()
    fig, ax = plt.subplots(figsize=(2.5, 2.93))
    _draw_panel_a_g_score(ax, step1_ga)
    fig.tight_layout()
    save_figure(fig, output_dir, "rocksdb-step1-gscore", target_mm=57.4)


# ---------------------------------------------------------------------------
# Public: Step 3
# ---------------------------------------------------------------------------

def save_step3_b(output_dir: Path) -> None:
    """Save rocksdb-step3-interventions: ΔR_c scorecard."""
    step3_interventions = _load_step3_interventions()
    fig, ax = plt.subplots(figsize=(2.5, 2.5))
    _draw_panel_b_step3(ax, step3_interventions)
    fig.tight_layout()
    save_figure(fig, output_dir, "rocksdb-step3-interventions", target_mm=57.4)


# ---------------------------------------------------------------------------
# Public: Table 5 backend comparison
# ---------------------------------------------------------------------------

def save_table5(output_dir: Path) -> None:
    """Save rocksdb-backend-comparison: grouped bar chart of p50 latency (6 backends)."""
    table5_data = _load_table5_data()
    n_conds = len(TABLE5_CONDITIONS)
    n_modes = len(_T5_MODE_ORDER)

    bar_w     = 0.11
    bar_pad   = 0.01
    group_w   = n_modes * (bar_w + bar_pad)
    group_gap = 0.24
    group_x0  = np.arange(n_conds, dtype=float) * (group_w + group_gap)

    fig, ax = plt.subplots(figsize=(6.5, 2.7))

    for mi, mode in enumerate(_T5_MODE_ORDER):
        xs    = group_x0 + mi * (bar_w + bar_pad) + bar_w / 2
        means = np.array([table5_data[mode][ci][0] for ci in range(n_conds)], dtype=float)
        stds  = np.array([table5_data[mode][ci][1] for ci in range(n_conds)], dtype=float)
        ax.bar(xs, means, width=bar_w, color=_T5_MODE_COLORS[mode],
               edgecolor="white", linewidth=0.5, label=_T5_MODE_DISPLAY[mode], zorder=2)
        ax.errorbar(xs, means, yerr=stds, fmt="none", color="#333333",
                    elinewidth=0.8, capsize=2.5, capthick=0.8, zorder=3)

    group_centers = group_x0 + group_w / 2
    x_labels = [c.replace(' / ', '/').replace(' KB', '') for c in TABLE5_CONDITIONS]
    ax.set_xticks(group_centers)
    ax.set_xticklabels(x_labels, fontsize=10)
    ax.set_xlim(-group_gap * 0.5, group_x0[-1] + group_w + group_gap * 0.5)
    ax.set_xlabel("BatchSize / Threads / ValueSize(KB)", fontsize=11)

    ax.set_yscale("log")
    ax.set_ylabel("p50 Latency (µs)", fontsize=11)
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: f"{v:,.0f}"))
    ax.yaxis.set_minor_locator(ticker.LogLocator(base=10, subs="auto"))
    ax.yaxis.set_minor_formatter(ticker.NullFormatter())
    ax.set_ylim(bottom=60)
    ax.tick_params(axis="both", labelsize=10)

    ax.grid(axis="y", which="major", linestyle="--", linewidth=0.5, alpha=0.6, zorder=0)
    ax.grid(axis="y", which="minor", linestyle=":",  linewidth=0.3, alpha=0.35, zorder=0)
    ax.set_axisbelow(True)
    for spine in ax.spines.values():
        spine.set_visible(True)

    legend_handles = [
        mpatches.Patch(facecolor=_T5_MODE_COLORS[m], edgecolor="white",
                       linewidth=0.5, label=_T5_MODE_DISPLAY[m])
        for m in _T5_MODE_ORDER
    ]
    ax.legend(handles=legend_handles, fontsize=10, loc="upper left",
              framealpha=0.85, ncol=2,
              columnspacing=1.0, handlelength=1.4, handletextpad=0.5)

    fig.tight_layout()
    save_figure(fig, output_dir, "rocksdb-backend-comparison", target_mm=160.1)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Generate RocksDB case study figures.")
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()

    output_dir = args.output_dir if args.output_dir else ensure_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)

    print("[info] Generating RocksDB figures ...")
    save_step0_b(output_dir)
    save_step1_gscore(output_dir)
    save_step3_b(output_dir)
    save_table5(output_dir)


if __name__ == "__main__":
    main()
