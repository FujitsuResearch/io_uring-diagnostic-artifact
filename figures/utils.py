"""
Shared utilities for paper figure generation (Figures 8–11).

All figures use pre-computed statistical CSV files produced by the existing
analysis pipeline.  No raw log re-parsing is performed here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import matplotlib.lines as mlines

# ---------------------------------------------------------------------------
# Repository root / data directories
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent
DATAS_DIR = REPO_ROOT / "analysis" / "figure_data"
DIAG_DIR  = REPO_ROOT / "analysis"
OUTPUT_DIR = Path(__file__).resolve().parent / "output_named"


def ensure_output_dir() -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUTPUT_DIR


# ---------------------------------------------------------------------------
# Journal size constraints (Springer Nature guidelines)
# ---------------------------------------------------------------------------

_MM_PER_INCH    = 25.4
_JOURNAL_MAX_W_MM = 174.0   # single-column text area width
_JOURNAL_MAX_H_MM = 234.0   # maximum figure height


_SAVE_DPI_PDF = 200
_SAVE_DPI_PNG = 600


def _resize_to_target_mm(fig: plt.Figure, target_mm: float, max_iters: int = 6) -> None:
    """Scale figsize (fonts unchanged) so tight bbox width ≈ *target_mm*.

    Used when the plot function has already set fonts to the correct final size.
    Only figsize is adjusted iteratively; font sizes are left as-is.
    Measurement is performed at the PDF save DPI so the saved size matches.
    """
    orig_dpi = fig.dpi
    fig.set_dpi(_SAVE_DPI_PDF)
    try:
        for _ in range(max_iters):
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            bbox = fig.get_tightbbox(renderer)
            if bbox is None:
                break
            w_mm = bbox.width * _MM_PER_INCH
            scale = target_mm / w_mm
            if abs(scale - 1.0) < 0.005:
                break
            w_in, h_in = fig.get_size_inches()
            fig.set_size_inches(w_in * scale, h_in * scale)
    finally:
        fig.set_dpi(orig_dpi)


def _fit_to_journal_limits(fig: plt.Figure, max_iters: int = 6) -> None:
    """Fallback: scale *fig* (figsize + fonts) to fit within 174 × 234 mm.

    Used only when *target_mm* is not passed to save_figure.
    """
    import matplotlib.text as mtext
    orig_dpi = fig.dpi
    fig.set_dpi(_SAVE_DPI_PDF)
    try:
        for _ in range(max_iters):
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            bbox = fig.get_tightbbox(renderer)
            if bbox is None:
                break
            w_mm = bbox.width  * _MM_PER_INCH
            h_mm = bbox.height * _MM_PER_INCH
            scale = min(_JOURNAL_MAX_W_MM / w_mm, _JOURNAL_MAX_H_MM / h_mm, 1.0)
            if scale >= 1.0:
                break
            w_in, h_in = fig.get_size_inches()
            fig.set_size_inches(w_in * scale, h_in * scale)
            for txt in fig.findobj(mtext.Text):
                txt.set_fontsize(txt.get_fontsize() * scale)
    finally:
        fig.set_dpi(orig_dpi)


def save_figure(fig: plt.Figure, output_dir: Path, stem: str,
                target_mm: float | None = None) -> None:
    """Save *fig* as ``<output_dir>/<stem>.pdf`` and ``<stem>.png``.

    Parameters
    ----------
    target_mm : float | None
        Target tight-bbox width in mm for the PDF (the subfigure's final
        print width in the paper, e.g. ``0.33 * 174 = 57.4``).  The plot
        function is responsible for setting font sizes to the desired final
        size (8–9 pt); only figsize is adjusted here.
        When ``None``, ``_fit_to_journal_limits`` is used as a fallback.

    PNG
        Saved at *_SAVE_DPI_PNG* from the **original** (pre-resize) figsize.
        Use this for screen review — it renders large and readable at high DPI.

    PDF
        Vector PDF resized to *target_mm* so that font sizes are correct when
        the figure is included in LaTeX via
        ``\\includegraphics[width=\\linewidth]{fig}`` inside a column or
        minipage whose width equals *target_mm*.  Fonts embedded.
    """
    out_pdf = output_dir / f"{stem}.pdf"
    out_png = output_dir / f"{stem}.png"

    # ── PNG: original figsize, high DPI (for screen review) ──────────────
    fig.savefig(out_png, bbox_inches="tight", pad_inches=0.01, dpi=_SAVE_DPI_PNG)

    # ── PDF: vector, resized to target_mm (for LaTeX inclusion) ──────────
    if target_mm is not None:
        _resize_to_target_mm(fig, min(target_mm, _JOURNAL_MAX_W_MM))
    else:
        _fit_to_journal_limits(fig)
    fig.savefig(out_pdf, bbox_inches="tight", pad_inches=0.01, dpi=_SAVE_DPI_PDF)

    plt.close(fig)
    print(f"[saved] {out_pdf}")
    print(f"[saved] {out_png}")


# ---------------------------------------------------------------------------
# Mode display / style constants
# ---------------------------------------------------------------------------

MODE_ORDER = ["interrupt", "sqpoll", "iopoll", "sqpoll_iopoll"]

MODE_DISPLAY = {
    "interrupt":    "intr",
    "sqpoll":       "sqp",
    "iopoll":       "iop",
    "sqpoll_iopoll": "sqp+iop",
}

# seaborn-colorblind (Wong 2011) palette – kept for reference / easy rollback.
# _CB = {
#     "blue":       "#0072B2",
#     "amber":      "#E69F00",
#     "green":      "#009E73",
#     "purple":     "#CC79A7",
#     "sky":        "#56B4E9",
#     "vermillion": "#D55E00",
# }
# MODE_COLORS = {
#     "interrupt":     _CB["blue"],
#     "sqpoll":        _CB["amber"],
#     "iopoll":        _CB["green"],
#     "sqpoll_iopoll": _CB["purple"],
# }

# Tableau-colorblind10 palette (Tableau 2019) + Wong 2011 teal-green for iopoll.
# Gray entries (#ABABAB, #595959, #898989, #CFCFCF) are reserved for
# reference/annotation lines; vivid entries are used for data series.
# Color mapping (UD-aware):
#   interrupt     → blue        (#006BA4)  Tableau blue
#   sqpoll        → orange      (#FF800E)  Tableau orange
#   iopoll        → teal-green  (#009E73)  Wong 2011 green (distinct from blue)
#   sqpoll_iopoll → dark_orange (#C85200)  Tableau dark orange
_TC = {
    "blue":         "#006BA4",
    "orange":       "#FF800E",
    "sky":          "#5F9ED1",
    "dark_orange":  "#C85200",
    "light_blue":   "#A2C8EC",
    "light_orange": "#FFBC79",
    "green":        "#009E73",   # Wong 2011 teal-green (used for iopoll)
    # gray tones (reference/annotation use only)
    "gray":         "#ABABAB",
    "dark_gray":    "#595959",
}

MODE_COLORS = {
    "interrupt":     _TC["blue"],
    "sqpoll":        _TC["orange"],
    "iopoll":        _TC["green"],
    "sqpoll_iopoll": _TC["dark_orange"],
}

MODE_MARKERS = {
    "interrupt":     "o",
    "sqpoll":        "s",
    "iopoll":        "^",
    "sqpoll_iopoll": "D",
}

# Linestyles used in standard mode-comparison plots (greyscale / print safety)
MODE_LINESTYLES = {
    "interrupt":     "-",
    "sqpoll":        "--",
    "iopoll":        "-.",
    "sqpoll_iopoll": ":",
}

# ---------------------------------------------------------------------------
# Percentile axes
# ---------------------------------------------------------------------------

PCTS        = ["p50", "p90", "p95", "p99", "p999"]
PCT_LABELS  = ["p50", "p90", "p95", "p99", "p99.9"]
PCT_X       = list(range(len(PCTS)))

LAYER_ORDER  = ["uring", "block", "nvme"]
LAYER_LABELS = {"uring": "uring-anchored", "block": "block-anchored", "nvme": "NVMe-anchored"}
# LAYER_COLORS = {"uring": _CB["blue"], "block": _CB["amber"], "nvme": _CB["green"]}  # seaborn-colorblind
LAYER_COLORS = {"uring": _TC["blue"], "block": _TC["orange"], "nvme": _TC["sky"]}  # tableau-colorblind10

# tau_G threshold from the diagnostic protocol
TAU_G = 0.50

# ---------------------------------------------------------------------------
# CSV loaders
# ---------------------------------------------------------------------------

def load_base_exp(sweep: str | None = None) -> pd.DataFrame:
    """Load the full-sweep (base_exp) statistical CSV.

    Parameters
    ----------
    sweep : str | None
        ``None`` (default) loads ``base_sweep_statistical.csv`` (sqp=2 sweep).
        ``"sqp1"`` loads ``sqp1_sweep_statistical.csv``, the sqp=1 sweep used
        for the intro placement figure.
    """
    if sweep is None:
        filename = "base_sweep_statistical.csv"
    elif sweep == "sqp1":
        filename = "sqp1_sweep_statistical.csv"
    else:
        filename = f"{sweep}_statistical.csv"
    path = DATAS_DIR / "base_exp" / filename
    return pd.read_csv(path)


def load_case_exp(case: str) -> pd.DataFrame:
    """Load case_exp statistical CSV.  case='case1' or 'case2'."""
    path = DATAS_DIR / "case_exp" / f"{case}_statistical.csv"
    return pd.read_csv(path)


def load_interv(filename: str) -> pd.DataFrame:
    """Load an intervention CSV by exact filename under analysis/figure_data/step3_interv/."""
    path = DATAS_DIR / "step3_interv" / filename
    return pd.read_csv(path)


def load_interv2(filename: str) -> pd.DataFrame:
    """Load an intervention CSV by exact filename under analysis/figure_data/step3_interv2/."""
    path = DATAS_DIR / "step3_interv2" / filename
    return pd.read_csv(path)


# ---------------------------------------------------------------------------
# Plot helpers: percentile curve with CI band
# ---------------------------------------------------------------------------

def plot_pct_curve(
    ax: plt.Axes,
    row: pd.Series,
    mode: str,
    label: Optional[str] = None,
    linestyle: Optional[str] = None,   # None → uses MODE_LINESTYLES[mode]
    alpha_ci: float = 0.15,            # kept for API compat (used if shaded CI re-enabled)
    marker_size: int = 5,
    linewidth: float = 1.5,
    zorder: int = 2,
) -> None:
    """
    Draw a single mode's latency-vs-percentile curve with bootstrap-CI whiskers.

    When linestyle is None (default), MODE_LINESTYLES[mode] is used.
    Reads columns lat_median_{p}, lat_ci_lower_{p}, lat_ci_upper_{p} for each
    percentile p in PCTS.
    """
    medians = [float(row[f"lat_median_{p}"]) for p in PCTS]
    lowers  = [float(row[f"lat_ci_lower_{p}"]) for p in PCTS]
    uppers  = [float(row[f"lat_ci_upper_{p}"]) for p in PCTS]

    lower_errs = [m - lo for m, lo in zip(medians, lowers)]
    upper_errs = [hi - m  for hi, m  in zip(uppers,  medians)]

    color  = MODE_COLORS[mode]
    marker = MODE_MARKERS[mode]
    ls     = linestyle if linestyle is not None else MODE_LINESTYLES[mode]
    lbl    = label if label is not None else MODE_DISPLAY[mode]

    # CI whiskers (bootstrap confidence interval shown as error bars)
    ax.errorbar(
        PCT_X, medians,
        yerr=[lower_errs, upper_errs],
        color=color,
        marker=marker,
        markersize=marker_size,
        linestyle=ls,
        linewidth=linewidth,
        capsize=3,
        capthick=0.9,
        elinewidth=0.8,
        label=lbl,
        zorder=zorder,
    )

    # CI band (shaded) – commented out in favour of whiskers above;
    # uncomment the two blocks below (and comment out ax.errorbar) to switch back.
    # ax.plot(
    #     PCT_X, medians,
    #     color=color, linestyle=ls, marker=marker, markersize=marker_size,
    #     label=lbl, zorder=zorder,
    # )
    # ax.fill_between(
    #     PCT_X, lowers, uppers,
    #     color=color, alpha=alpha_ci, zorder=zorder - 1,
    # )


def style_pct_ax(ax: plt.Axes, ylabel: str = "Latency (µs)", title: str = "") -> None:
    """Apply standard x-axis percentile formatting to an axes."""
    ax.set_xticks(PCT_X)
    ax.set_xticklabels(PCT_LABELS)
    ax.set_xlabel("Percentile")
    ax.set_ylabel(ylabel)
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: f"{v:.0f}"))
    ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.6)
    for spine in ax.spines.values():
        spine.set_visible(True)


# ---------------------------------------------------------------------------
# G_a score bar chart (for Figure 8 / 10 panel c)
# ---------------------------------------------------------------------------

def load_ga_scores(case_key: str) -> dict[str, float]:
    """
    Load G_a scores from the diagnostic protocol output JSON.

    case_key: 'case1' or 'case2'  (matches analysis/<case_key>/)
    Returns dict {layer: G_a_value}.
    """
    import json
    path = DIAG_DIR / case_key / "diagnostic_results.json"
    with open(path) as f:
        data = json.load(f)
    result = data[0]
    ls = result["step1"]["layer_support"]
    return {layer: ls[layer]["G_a"] for layer in LAYER_ORDER}


def load_ga_details(case_key: str) -> dict[str, dict]:
    """
    Load G_a scores together with n_supporting_pairs and n_total_pairs.

    case_key: 'case1' or 'case2'
    Returns dict {layer: {"G_a": float, "n_sup": int, "n_tot": int}}.
    n_sup / n_tot are computed on-the-fly from g_pa if the cached fields are
    absent (for backward-compatible JSON produced before the n_supporting_pairs
    field was added).
    """
    import json
    path = DIAG_DIR / case_key / "diagnostic_results.json"
    with open(path) as f:
        data = json.load(f)
    ls = data[0]["step1"]["layer_support"]
    result = {}
    for layer in LAYER_ORDER:
        d = ls[layer]
        g_a = d["G_a"]
        if "n_supporting_pairs" in d:
            n_sup = d["n_supporting_pairs"]
            n_tot = d["n_total_pairs"]
        else:
            g_pa = d.get("g_pa", {})
            n_sup = sum(1 for v in g_pa.values() if v > 0)
            n_tot = len(g_pa)
        result[layer] = {"G_a": g_a, "n_sup": n_sup, "n_tot": n_tot}
    return result


# ---------------------------------------------------------------------------
# Layer latency panel  (for Figure 8(b) / 10(b))
# ---------------------------------------------------------------------------

_LAYER_COL_MAP = {
    "uring": "uring",
    "block": "block",
    "nvme":  "nvme",
}


def plot_layer_curve(
    ax: plt.Axes,
    row: pd.Series,
    mode: str,
    layer: str,
    label: Optional[str] = None,
    linestyle: Optional[str] = None,   # None → uses MODE_LINESTYLES[mode]
    alpha_ci: float = 0.15,            # kept for API compat (used if shaded CI re-enabled)
    marker_size: int = 5,
    zorder: int = 2,
) -> None:
    """
    Draw a layer-anchored latency curve for one mode with bootstrap-CI whiskers.

    When linestyle is None (default), MODE_LINESTYLES[mode] is used.
    Reads columns {layer}_{p}_median, {layer}_{p}_ci_lower, {layer}_{p}_ci_upper.
    Note: histogram-based values (10 µs resolution) – CI spans at low percentiles
    may be very narrow (≤ one bin width).
    """
    prefix = _LAYER_COL_MAP[layer]
    medians, lowers, uppers = [], [], []
    for p in PCTS:
        col_med = f"{prefix}_{p}_median"
        col_lo  = f"{prefix}_{p}_ci_lower"
        col_hi  = f"{prefix}_{p}_ci_upper"
        if col_med not in row.index or pd.isna(row[col_med]):
            medians.append(np.nan)
            lowers.append(np.nan)
            uppers.append(np.nan)
        else:
            medians.append(float(row[col_med]))
            lowers.append(float(row[col_lo]))
            uppers.append(float(row[col_hi]))

    lower_errs = [
        (m - lo) if not (np.isnan(m) or np.isnan(lo)) else np.nan
        for m, lo in zip(medians, lowers)
    ]
    upper_errs = [
        (hi - m) if not (np.isnan(hi) or np.isnan(m)) else np.nan
        for hi, m in zip(uppers, medians)
    ]

    color  = MODE_COLORS[mode]
    marker = MODE_MARKERS[mode]
    ls     = linestyle if linestyle is not None else MODE_LINESTYLES[mode]
    lbl    = label if label is not None else MODE_DISPLAY[mode]

    # CI whiskers (bootstrap confidence interval shown as error bars)
    ax.errorbar(
        PCT_X, medians,
        yerr=[lower_errs, upper_errs],
        color=color,
        marker=marker,
        markersize=marker_size,
        linestyle=ls,
        linewidth=1.5,
        capsize=3,
        capthick=0.9,
        elinewidth=0.8,
        label=lbl,
        zorder=zorder,
    )

    # CI band (shaded) – commented out in favour of whiskers above;
    # uncomment the two blocks below (and comment out ax.errorbar) to switch back.
    # ax.plot(
    #     PCT_X, medians,
    #     color=color, linestyle=ls, marker=marker, markersize=marker_size,
    #     label=lbl, zorder=zorder,
    # )
    # ax.fill_between(
    #     PCT_X, lowers, uppers,
    #     color=color, alpha=alpha_ci, zorder=zorder - 1,
    # )


def make_mode_legend_handles(
    modes_present=None,
    linestyle_override: Optional[str] = None,
) -> list:
    """
    Create Line2D legend handles combining colour + linestyle + marker.

    modes_present : iterable of mode keys to include; None → full MODE_ORDER.
    linestyle_override : if given, all handles use this linestyle (useful for
                         mc-sweep panels where linestyle encodes mc level).
    """
    modes = [m for m in MODE_ORDER
             if modes_present is None or m in modes_present]
    return [
        mlines.Line2D(
            [], [],
            color=MODE_COLORS[m],
            marker=MODE_MARKERS[m],
            markersize=5,
            linestyle=linestyle_override if linestyle_override is not None
                      else MODE_LINESTYLES[m],
            linewidth=1.5,
            label=MODE_DISPLAY[m],
        )
        for m in modes
    ]
