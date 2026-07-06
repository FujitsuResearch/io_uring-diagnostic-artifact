"""
Generate overview figures for the paper (§1.2 placement and comparison).

Intro placement — Two standalone percentile-curve panels showing placement-dependent
  mode ordering (write 128 KB, batch=4, uthr=1).
  Output: intro-placement-sqp1, intro-placement-sqp2

Intro comparison — Two standalone percentile-curve panels comparing full interleaved
  sweep vs. case_exp trace-off (read 4 KB, batch=1, sqp=2).
  Output: intro-interleaved-sweep, intro-traceoff-lat-cmp

Usage (from repo root, with .venv activated):
    python figures/plot_overview.py
  or:
    python figures/plot_overview.py [--fig {placement,comparison,both}] [--output-dir DIR]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import (
    MODE_ORDER,
    ensure_output_dir,
    save_figure,
    load_base_exp, load_case_exp,
    plot_pct_curve, style_pct_ax,
    make_mode_legend_handles,
)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _shared_pct_ylim(dfs: list[pd.DataFrame], modes: list[str]) -> float:
    """Return y-axis upper bound from CI-upper p99.9 across all given DataFrames."""
    hi = []
    for df in dfs:
        for mode in modes:
            if mode not in df.index:
                continue
            val = df.loc[mode].get("lat_ci_upper_p999")
            if val is not None and not pd.isna(val):
                hi.append(float(val))
    return max(hi) * 1.12 if hi else 1000.0


def _draw_pct_panel(ax: plt.Axes, df: pd.DataFrame, title: str,
                    show_ylabel: bool, ymax: float) -> None:
    """Draw one percentile-curve panel."""
    for mode in MODE_ORDER:
        if mode not in df.index:
            continue
        plot_pct_curve(ax, df.loc[mode], mode)
    style_pct_ax(ax, ylabel="Latency (µs)" if show_ylabel else "", title=title)
    ax.set_ylim(0.0, ymax)
    if not show_ylabel:
        ax.tick_params(labelleft=False)
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.6)


# ---------------------------------------------------------------------------
# Intro placement figures
# ---------------------------------------------------------------------------

def make_fig1(output_dir: Path) -> None:
    """Placement-dependent mode ordering (write 128 KB, batch=4).

    Saves two standalone panels:
      intro-placement-sqp1
      intro-placement-sqp2
    """
    df_sqp1 = load_base_exp(sweep="sqp1")
    df_sqp2 = load_base_exp()

    def _filter(df: pd.DataFrame, sqp: int) -> pd.DataFrame:
        mask = (
            (df["op"]     == "write")
            & (df["bs_kb"] == 128)
            & (df["batch"] == 4)
            & (df["uthr"]  == 1)
            & (df["sqp"]   == sqp)
        )
        return df[mask].set_index("mode")

    df_l = _filter(df_sqp1, sqp=1)
    df_r = _filter(df_sqp2, sqp=2)

    modes_present = [m for m in MODE_ORDER if m in df_l.index or m in df_r.index]
    ymax = _shared_pct_ylim([df_l, df_r], modes_present)

    for df_panel, stem in [
        (df_l, "intro-placement-sqp1"),
        (df_r, "intro-placement-sqp2"),
    ]:
        fig, ax = plt.subplots(figsize=(3.5, 2.4))
        _draw_pct_panel(ax, df_panel, title="", show_ylabel=True, ymax=ymax)
        ax.legend(handles=make_mode_legend_handles(modes_present),
                  fontsize=10, loc="upper left")
        ax.set_xlabel("Percentile", fontsize=11)
        ax.set_ylabel("Latency (µs)", fontsize=11)
        ax.tick_params(axis="both", labelsize=10)
        save_figure(fig, output_dir, stem, target_mm=83.5)


# ---------------------------------------------------------------------------
# Intro comparison figures
# ---------------------------------------------------------------------------

def make_fig2(output_dir: Path) -> None:
    """Mode latency comparison: full sweep vs. case_exp trace-off (read 4 KB, batch=1).

    Saves two standalone panels:
      intro-interleaved-sweep
      intro-traceoff-lat-cmp
    """
    df_base = load_base_exp()
    df_case = load_case_exp(case="case_read_4_batch1")

    def _filter_base(df: pd.DataFrame) -> pd.DataFrame:
        mask = (
            (df["op"] == "read")
            & (df["bs_kb"] == 4)
            & (df["batch"] == 1)
            & (df["sqp"] == 2)
        )
        return df[mask].set_index("mode")

    def _filter_case(df: pd.DataFrame) -> pd.DataFrame:
        mask = (
            (df["op"] == "read")
            & (df["bs_kb"] == 4)
            & (df["batch"] == 1)
            & (df["sqp"] == 2)
            & (df["ftrace"] == "off")
        )
        return df[mask].set_index("mode")

    df_l = _filter_base(df_base)
    df_r = _filter_case(df_case)

    modes_present = [m for m in MODE_ORDER if m in df_l.index or m in df_r.index]
    ymax = _shared_pct_ylim([df_l, df_r], modes_present)

    for df_panel, stem in [
        (df_l, "intro-interleaved-sweep"),
        (df_r, "intro-traceoff-lat-cmp"),
    ]:
        fig, ax = plt.subplots(figsize=(3.5, 2.4))
        _draw_pct_panel(ax, df_panel, title="", show_ylabel=True, ymax=ymax)
        ax.legend(handles=make_mode_legend_handles(modes_present),
                  fontsize=10, loc="upper left")
        ax.set_xlabel("Percentile", fontsize=11)
        ax.set_ylabel("Latency (µs)", fontsize=11)
        ax.tick_params(axis="both", labelsize=10)
        save_figure(fig, output_dir, stem, target_mm=83.5)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Generate intro placement and comparison figures.")
    parser.add_argument(
        "--fig", choices=["placement", "comparison", "both"], default="both",
        help="Which figure group to generate (default: both).",
    )
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()

    output_dir = args.output_dir if args.output_dir else ensure_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.fig in ("placement", "both"):
        make_fig1(output_dir)
    if args.fig in ("comparison", "both"):
        make_fig2(output_dir)


if __name__ == "__main__":
    main()
