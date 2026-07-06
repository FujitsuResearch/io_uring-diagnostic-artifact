"""
Extract numeric values used in paper Figures 1, 2, 8–11 and write a Markdown memo.

Usage (from artifact root directory):
    python figures/extract_figure_values.py
  or:
    python figures/extract_figure_values.py [--output PATH]

Output: figures/figure_values.md  (default)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
_HERE = Path(__file__).resolve().parent
import sys as _sys; _sys.path.insert(0, str(_HERE))

import pandas as pd

# ── repo root on sys.path ──────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import re

from utils import (
    REPO_ROOT, DIAG_DIR,
    PCTS, MODE_ORDER, MODE_DISPLAY,
    LAYER_ORDER,
    load_base_exp, load_case_exp, load_interv, load_interv2,
)

_P999_RE  = re.compile(r'p99\.9:\s+([\d.]+)')
_MODE_RE  = re.compile(r'_mode_(\w+)__')
_ROUND_RE = re.compile(r'round_(\d+)_')

# ── output path ────────────────────────────────────────────────────────────
DEFAULT_OUT = Path(__file__).resolve().parent / "figure_values.md"

# ── helpers ────────────────────────────────────────────────────────────────

def _pct_row(df: pd.DataFrame, **filters) -> pd.Series | None:
    mask = pd.Series([True] * len(df), index=df.index)
    for col, val in filters.items():
        mask &= df[col] == val
    sub = df[mask]
    return sub.iloc[0] if not sub.empty else None


def _fmt(v) -> str:
    """Format a float to ≤1 decimal place, or '—' if missing."""
    try:
        return f"{float(v):.1f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_tput(v) -> str:
    try:
        return f"{float(v):.0f}"
    except (TypeError, ValueError):
        return "—"


def _pct_table(df: pd.DataFrame, title: str, **common_filters) -> str:
    """
    Render a Markdown table: rows = modes, columns = p50/p90/p95/p99/p99.9 (median ± CI).
    common_filters are passed as keyword filters to select rows from df.
    """
    lines: list[str] = []
    lines.append(f"#### {title}")
    lines.append("")
    header = "| Mode | p50 | p90 | p95 | p99 | p99.9 | Median throughput (MiB/s) |"
    sep    = "|------|-----|-----|-----|-----|-------|--------------------------|"
    lines.append(header)
    lines.append(sep)

    for mode in MODE_ORDER:
        row = _pct_row(df, mode=mode, **common_filters)
        if row is None:
            continue
        cells = []
        for p in PCTS:
            med = _fmt(row.get(f"lat_median_{p}"))
            lo  = _fmt(row.get(f"lat_ci_lower_{p}"))
            hi  = _fmt(row.get(f"lat_ci_upper_{p}"))
            cells.append(f"{med} [{lo}, {hi}]")
        tput = _fmt_tput(row.get("throughput_median"))
        lines.append(f"| {MODE_DISPLAY[mode]} | {' | '.join(cells)} | {tput} |")

    lines.append("")
    lines.append("*Values: median [CI lower, CI upper] (unit: µs; throughput in MiB/s)*")
    lines.append("")
    return "\n".join(lines)


def _layer_table(df: pd.DataFrame, title: str, **common_filters) -> str:
    """
    Render layer-anchored latency tables for uring / block / nvme.
    """
    lines: list[str] = []
    lines.append(f"#### {title}")
    lines.append("")

    for layer in LAYER_ORDER:
        lines.append(f"**{layer}-anchored (µs, median [CI lower, CI upper])**")
        lines.append("")
        header = "| Mode | p50 | p90 | p95 | p99 | p99.9 |"
        sep    = "|------|-----|-----|-----|-----|-------|"
        lines.append(header)
        lines.append(sep)
        for mode in MODE_ORDER:
            row = _pct_row(df, mode=mode, **common_filters)
            if row is None:
                continue
            cells = []
            for p in PCTS:
                col_med = f"{layer}_{p}_median"
                col_lo  = f"{layer}_{p}_ci_lower"
                col_hi  = f"{layer}_{p}_ci_upper"
                med = _fmt(row.get(col_med))
                lo  = _fmt(row.get(col_lo))
                hi  = _fmt(row.get(col_hi))
                cells.append(f"{med} [{lo}, {hi}]")
            lines.append(f"| {MODE_DISPLAY[mode]} | {' | '.join(cells)} |")
        lines.append("")

    return "\n".join(lines)


def _ga_table(case_key: str) -> str:
    """Render G_a score table from diagnostic JSON."""
    import json
    path = DIAG_DIR / case_key / "diagnostic_results.json"
    with open(path) as f:
        data = json.load(f)
    ls = data[0]["step1"]["layer_support"]

    lines: list[str] = []
    lines.append("#### G_a Layer Support Score (Diagnostic Protocol Step 1)")
    lines.append("")
    lines.append("| Layer | G_a | G_p_a (p50) | G_p_a (p90) | G_p_a (p95) | G_p_a (p99) | G_p_a (p99.9) |")
    lines.append("|-------|-----|------------|------------|------------|------------|--------------|")
    # G_p_a keys in JSON are numeric strings: "50", "90", "95", "99", "99.9"
    pct_json_keys = ["50", "90", "95", "99", "99.9"]
    for layer in LAYER_ORDER:
        d = ls.get(layer, {})
        ga = f"{d.get('G_a', float('nan')):.4f}"
        gp_a = d.get("G_p_a", {})
        gpas = []
        for k in pct_json_keys:
            val = gp_a.get(k)
            gpas.append(f"{val:.4f}" if val is not None else "—")
        lines.append(f"| {layer} | {ga} | {' | '.join(gpas)} |")
    lines.append("")
    lines.append(
        "> `G_a`: Aggregate layer support score across percentiles (decided at τ_G = 0.50)."
        " `G_p_a`: Per-percentile score. A dash (—) indicates no significant difference at that percentile."
    )
    lines.append("")
    return "\n".join(lines)


# ── section builders ───────────────────────────────────────────────────────

def section_fig8(df_base: pd.DataFrame, df_case1: pd.DataFrame) -> str:
    parts: list[str] = []
    parts.append("## Figure 8 — Case Study 1: 128 KB write, batch=4, uthr/sqp=1/2")
    parts.append("")
    parts.append("### Panel (a): End-to-end latency (baseline sweep)")
    parts.append("")
    parts.append(_pct_table(df_base, "Fig 8(a) — base_exp: write 128 KB batch=4 uthr=1 sqp=2",
                             op="write", bs_kb=128, batch=4, uthr=1, sqp=2))
    parts.append("### Panel (b): Layer-anchored latency decomposition (ftrace=on)")
    parts.append("")
    parts.append(_layer_table(df_case1, "Fig 8(b) — Case Study 1 ftrace=on: write 128 KB batch=4 uthr=1 sqp=2",
                               ftrace="on", op="write", bs_kb=128, batch=4, uthr=1, sqp=2))
    parts.append("### Panel (c): G_a score")
    parts.append("")
    parts.append(_ga_table("case1"))
    return "\n".join(parts)


def section_fig9(df_b_interv: pd.DataFrame, df_b_interv2: pd.DataFrame) -> str:
    parts: list[str] = []
    parts.append("## Figure 9 — Case Study 1: min_complete intervention sweep (128 KB write, batch=4)")
    parts.append("")
    parts.append("### Panel (a): iopoll-only min_complete sweep (mc=1/2/4) + reference modes at mc=1")
    parts.append("")
    # Reference modes mc=1
    parts.append("**Reference modes (mc=1): interrupt / sqpoll / sqpoll+iopoll**")
    parts.append("")
    header = "| Mode | mc | p50 | p90 | p95 | p99 | p99.9 |"
    sep    = "|------|-----|-----|-----|-----|-----|-------|"
    parts.append(header)
    parts.append(sep)
    for mode in ["interrupt", "sqpoll", "sqpoll_iopoll", "iopoll"]:
        mc_vals = [1, 2, 4] if mode == "iopoll" else [1]
        for mc in mc_vals:
            row = _pct_row(df_b_interv2, mode=mode, min_complete=mc)
            if row is None:
                continue
            cells = [_fmt(row.get(f"lat_median_{p}")) for p in PCTS]
            parts.append(f"| {MODE_DISPLAY[mode]} | {mc} | {' | '.join(cells)} |")
    parts.append("")
    parts.append("*Values: median (µs)*")
    parts.append("")

    parts.append("### Panel (b): All-mode min_complete sweep (mc=1/4)")
    parts.append("")
    header = "| Mode | mc | p50 | p90 | p95 | p99 | p99.9 |"
    sep    = "|------|-----|-----|-----|-----|-----|-------|"
    parts.append(header)
    parts.append(sep)
    for mode in MODE_ORDER:
        for mc in [1, 4]:
            row = _pct_row(df_b_interv, mode=mode, min_complete=mc)
            if row is None:
                continue
            cells = [_fmt(row.get(f"lat_median_{p}")) for p in PCTS]
            parts.append(f"| {MODE_DISPLAY[mode]} | {mc} | {' | '.join(cells)} |")
    parts.append("")
    parts.append("*Values: median (µs)*")
    parts.append("")
    return "\n".join(parts)


def section_fig10(df_base: pd.DataFrame, df_case2: pd.DataFrame) -> str:
    parts: list[str] = []
    parts.append("## Figure 10 — Case Study 2: 4 KB write, batch=32, uthr/sqp=1/2")
    parts.append("")
    parts.append("### Panel (a): End-to-end latency (baseline sweep)")
    parts.append("")
    parts.append(_pct_table(df_base, "Fig 10(a) — base_exp: write 4 KB batch=32 uthr=1 sqp=2",
                             op="write", bs_kb=4, batch=32, uthr=1, sqp=2))
    parts.append("### Panel (b): Layer-anchored latency decomposition (ftrace=on)")
    parts.append("")
    parts.append(_layer_table(df_case2, "Fig 10(b) — Case Study 2 ftrace=on: write 4 KB batch=32 uthr=1 sqp=2",
                               ftrace="on", op="write", bs_kb=4, batch=32, uthr=1, sqp=2))
    parts.append("### Panel (c): G_a score")
    parts.append("")
    parts.append(_ga_table("case2"))
    return "\n".join(parts)


def section_fig11(
    df_sqp: pd.DataFrame,
    df_a_interv2: pd.DataFrame,
    df_a_interv: pd.DataFrame,
) -> str:
    parts: list[str] = []
    parts.append("## Figure 11 — Case Study 2: sqpoll placement + min_complete intervention (4 KB write, batch=32)")
    parts.append("")

    # Panels (a)-(d): sqpoll placement
    sqp_labels = {1: "sqp=1 (same-core)", 2: "sqp=2 (baseline)", 24: "sqp=24 (other-socket)", 48: "sqp=48 (other-socket)"}
    panel_letters = {1: "a", 2: "b", 24: "c", 48: "d"}
    for sqp_val in [1, 2, 24, 48]:
        letter = panel_letters[sqp_val]
        label  = sqp_labels[sqp_val]
        parts.append(f"### Panel ({letter}): sqpoll placement sweep — {label}")
        parts.append("")
        header = "| Mode | p50 | p90 | p95 | p99 | p99.9 | Throughput (MiB/s) |"
        sep    = "|------|-----|-----|-----|-----|-------|-------------------|"
        parts.append(header)
        parts.append(sep)
        for mode in MODE_ORDER:
            row = _pct_row(df_sqp, mode=mode, sqp=sqp_val)
            if row is None:
                continue
            cells = [_fmt(row.get(f"lat_median_{p}")) for p in PCTS]
            tput  = _fmt_tput(row.get("throughput_median"))
            parts.append(f"| {MODE_DISPLAY[mode]} | {' | '.join(cells)} | {tput} |")
        parts.append("")
        parts.append("*Values: median (µs); throughput in MiB/s*")
        parts.append("")

    # Panel (e): iopoll-only mc sweep
    parts.append("### Panel (e): iopoll-only min_complete sweep (mc=1/2/4)")
    parts.append("")
    header = "| Mode | mc | p50 | p90 | p95 | p99 | p99.9 |"
    sep    = "|------|-----|-----|-----|-----|-----|-------|"
    parts.append(header)
    parts.append(sep)
    for mode in ["interrupt", "sqpoll", "sqpoll_iopoll", "iopoll"]:
        mc_vals = [1, 2, 4] if mode == "iopoll" else [1]
        for mc in mc_vals:
            row = _pct_row(df_a_interv2, mode=mode, min_complete=mc)
            if row is None:
                continue
            cells = [_fmt(row.get(f"lat_median_{p}")) for p in PCTS]
            parts.append(f"| {MODE_DISPLAY[mode]} | {mc} | {' | '.join(cells)} |")
    parts.append("")
    parts.append("*Values: median (µs)*")
    parts.append("")

    # Panel (f): all-modes mc reference
    parts.append("### Panel (f): All-mode min_complete sweep (mc=1/4)")
    parts.append("")
    parts.append(header)
    parts.append(sep)
    for mode in MODE_ORDER:
        for mc in [1, 4]:
            row = _pct_row(df_a_interv, mode=mode, min_complete=mc)
            if row is None:
                continue
            cells = [_fmt(row.get(f"lat_median_{p}")) for p in PCTS]
            parts.append(f"| {MODE_DISPLAY[mode]} | {mc} | {' | '.join(cells)} |")
    parts.append("")
    parts.append("*Values: median (µs)*")
    parts.append("")
    return "\n".join(parts)


# ── Figure 1 / 2 section builders ────────────────────────────────────────

def _parse_p999_rounds(
    log_dir: Path,
    op: str,
    bs_kb: int,
    batch: int,
    prefix_re: re.Pattern,
) -> dict[str, dict[int, float]]:
    """Collect per-round p99.9 (µs) from raw log files."""
    result: dict[str, dict[int, float]] = {}
    fn_filter = re.compile(rf'_op_{op}__mode_(\w+)__bs_{bs_kb}KB__batch_{batch}__')
    for f in sorted(log_dir.iterdir()):
        if not prefix_re.match(f.name):
            continue
        if not f.name.endswith(".log"):
            continue
        mf = fn_filter.search(f.name)
        if not mf:
            continue
        mode = mf.group(1)
        mr = _ROUND_RE.search(f.name)
        if not mr:
            continue
        rnum = int(mr.group(1))
        try:
            m = _P999_RE.search(f.read_text())
            if m:
                result.setdefault(mode, {})[rnum] = float(m.group(1))
        except Exception:
            pass
    return result


def section_fig1() -> str:
    """
    Figure 1 — Placement-dependent mode ordering.
    Data: base_exp statistical CSV, write 128 KB batch=4 uthr=1, sqp=1 vs sqp=2.
    """
    df_sqp1 = load_base_exp(sweep="sqp1")
    df_sqp2 = load_base_exp()

    parts: list[str] = []
    parts.append("## Figure 1 — Placement-dependent mode ordering: write 128 KB, batch=4, uthr=1")
    parts.append("")
    parts.append(
        "Two panels side by side: (a) sqp=1 and (b) sqp=2. "
        "Shows that changing the CPU placement of the SQPOLL thread under the same workload changes the p99.9 mode ordering."
    )
    parts.append("")
    parts.append(_pct_table(df_sqp1,
                            "Fig 1(a) — base_exp sqp1_sweep: write 128 KB batch=4 uthr=1 **sqp=1**",
                            op="write", bs_kb=128, batch=4, uthr=1, sqp=1))
    parts.append(_pct_table(df_sqp2,
                            "Fig 1(b) — base_exp base_sweep: write 128 KB batch=4 uthr=1 **sqp=2**",
                            op="write", bs_kb=128, batch=4, uthr=1, sqp=2))
    return "\n".join(parts)


def section_fig2() -> str:
    """
    Figure 2 — Run-ordering / system-state evolution.
    Data: raw logs, read 4 KB batch=1 sqp=2.
      Left (interleaved): base_exp base_sweep  round_N_ prefix
      Right (controlled): data/microbench/case_read_128_batch4/step1  ftrace_off_round_N_ prefix
    """
    base_dir      = REPO_ROOT / "data" / "microbench" / "step0_base_sweep"
    case_read_dir = REPO_ROOT / "data" / "microbench" / "case_read_128_batch4" / "step1"

    by_left  = _parse_p999_rounds(base_dir,   "read", 4, 1, re.compile(r'^round_\d+_'))
    by_right = _parse_p999_rounds(case_read_dir, "read", 4, 1, re.compile(r'^ftrace_off_round_\d+_'))

    parts: list[str] = []
    parts.append("## Figure 2 — Run-order-dependent p99.9 variance: read 4 KB, batch=1, sqp=2")
    parts.append("")
    parts.append(
        "Two panels side by side: (a) interleaved sweep and (b) controlled repetition. "
        "The interleaved sweep shows large run-to-run variance, while controlled repetition shows small variance."
    )
    parts.append("")

    for label, by_mode, panel_id in [
        ("Fig 2(a) — interleaved (base_exp base_sweep, round_N_ prefix)", by_left,  "(a)"),
        ("Fig 2(b) — controlled (case_read_128_batch4, ftrace_off_round_N_)", by_right, "(b)"),
    ]:
        parts.append(f"#### {label}")
        parts.append("")
        parts.append("| Mode | Rounds | p99.9 median (µs) | p99.9 min (µs) | p99.9 max (µs) | Range (max-min) |")
        parts.append("|------|--------|-----------------|----------------|----------------|----------------|")
        import statistics
        for mode in MODE_ORDER:
            if mode not in by_mode:
                continue
            vals = list(by_mode[mode].values())
            med = f"{statistics.median(vals):.1f}"
            mn  = f"{min(vals):.1f}"
            mx  = f"{max(vals):.1f}"
            rng = f"{max(vals) - min(vals):.1f}"
            parts.append(f"| {MODE_DISPLAY[mode]} | {len(vals)} | {med} | {mn} | {mx} | {rng} |")
        parts.append("")
        parts.append("*Values: µs. A larger 'Range' indicates greater run-to-run variance.*")
        parts.append("")

    return "\n".join(parts)


# ── main ──────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Extract figure numeric values to Markdown.")
    parser.add_argument("--output", default=str(DEFAULT_OUT), help="Output Markdown path")
    args = parser.parse_args()

    # Load CSVs
    df_base   = load_base_exp()
    df_case1 = load_case_exp("case1")
    df_case2 = load_case_exp("case2")

    df_b_interv  = load_interv(
        "case1_min_complete_ref_statistical.csv"
    )
    df_b_interv2 = load_interv2(
        "case1_min_complete_sweep_statistical.csv"
    )

    df_sqp_interv = load_interv(
        "case2_sqpoll_placement_statistical.csv"
    )
    df_a_interv2 = load_interv2(
        "case2_min_complete_sweep_statistical.csv"
    )
    df_a_interv  = load_interv(
        "case2_min_complete_ref_statistical.csv"
    )

    # Build document
    sections: list[str] = []
    sections.append("# Paper Figures — Numerical Notes")
    sections.append("")
    sections.append("Records of the numerical values in the graphs published in paper Figures 1, 2, 8-11.  ")
    sections.append("Generation script: `figures/extract_figure_values.py`  ")
    sections.append("Generated on: 2026-04-23  ")
    sections.append("")
    sections.append("---")
    sections.append("")

    sections.append(section_fig1())
    sections.append("")
    sections.append("---")
    sections.append("")
    sections.append(section_fig2())
    sections.append("")
    sections.append("---")
    sections.append("")

    sections.append(section_fig8(df_base, df_case1))
    sections.append("")
    sections.append("---")
    sections.append("")
    sections.append(section_fig9(df_b_interv, df_b_interv2))
    sections.append("")
    sections.append("---")
    sections.append("")
    sections.append(section_fig10(df_base, df_case2))
    sections.append("")
    sections.append("---")
    sections.append("")
    sections.append(section_fig11(df_sqp_interv, df_a_interv2, df_a_interv))

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(sections), encoding="utf-8")
    print(f"[saved] {out_path}")


if __name__ == "__main__":
    main()
