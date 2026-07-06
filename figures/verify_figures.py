"""
Axis B: Figure Display Values.

Builds the Markdown section that records latency and measurement values
as they appear in the generated paper figures, sourced from statistical CSVs.

Public API
----------
    build_axis_b_report() -> list[str]
        Returns Markdown lines for the [B] section of figure_values_verified.md.

Standalone usage (from artifact root):
    python figures/verify_figures.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

_HERE     = Path(__file__).resolve().parent
REPO_ROOT = _HERE.parent

sys.path.insert(0, str(_HERE))

from utils import (
    load_base_exp, load_case_exp, load_interv, load_interv2,
    load_ga_scores,
    DIAG_DIR,
)
import plot_rocksdb as _rocksdb_mod

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PCTS     = ["p50", "p90", "p95", "p99", "p999"]
_PCT_LBLS = ["p50", "p90", "p95", "p99", "p99.9"]
_LAYERS   = ["uring", "block", "nvme"]
_MODE_ORD = ["interrupt", "sqpoll", "iopoll", "sqpoll_iopoll"]
_MODE_DISP = {
    "interrupt":     "intr",
    "sqpoll":        "sqp",
    "iopoll":        "iop",
    "sqpoll_iopoll": "sqp+iop",
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _section(title: str, fig_name: str) -> list[str]:
    return ["", f"### {title} (`{fig_name}`)", ""]


def _err(msg: str) -> list[str]:
    return [f"> ⚠ {msg}", ""]


def _e2e_table(df_filt: pd.DataFrame, label: str) -> list[str]:
    rows = [
        "| Mode | p50 | p90 | p95 | p99 | p99.9 |",
        "|------|-----|-----|-----|-----|-------|",
    ]
    for mode in _MODE_ORD:
        sub = df_filt[df_filt["mode"] == mode]
        if sub.empty:
            continue
        r = sub.iloc[0]
        vals = " | ".join(
            f"`{float(r[f'lat_median_{p}']):.1f}`" for p in _PCTS
        )
        rows.append(f"| `{_MODE_DISP[mode]}` | {vals} |")
    rows.append(f"\n*{label} (unit: µs)*")
    return rows


def _layer_diff_table(df_filt: pd.DataFrame, baseline: str = "interrupt") -> list[str]:
    rows = [
        "| Layer | Mode | p50 | p90 | p95 | p99 | p99.9 |",
        "|-------|------|-----|-----|-----|-----|-------|",
    ]
    base_sub = df_filt[df_filt["mode"] == baseline]
    if base_sub.empty:
        return _err(f"baseline mode '{baseline}' not found")
    base_row = base_sub.iloc[0]
    for layer in _LAYERS:
        for mode in _MODE_ORD:
            if mode == baseline:
                continue
            sub = df_filt[df_filt["mode"] == mode]
            if sub.empty:
                continue
            r = sub.iloc[0]
            vals = []
            for p in _PCTS:
                col = f"{layer}_{p}_median"
                try:
                    d = float(r[col]) - float(base_row[col])
                    vals.append(f"`{d:+.1f}`")
                except Exception:
                    vals.append("`N/A`")
            rows.append(
                f"| `{layer}` | `{_MODE_DISP[mode]}` | {' | '.join(vals)} |"
            )
    rows.append("\n*Δ vs interrupt (µs)*")
    return rows


def _mc_sweep_table(df: pd.DataFrame) -> list[str]:
    rows = [
        "| Mode | mc | p50 | p90 | p95 | p99 | p99.9 |",
        "|------|----|-----|-----|-----|-----|-------|",
    ]
    for mode in _MODE_ORD:
        sub = df[df["mode"] == mode].sort_values("min_complete")
        for _, r in sub.iterrows():
            mc   = int(r["min_complete"])
            vals = " | ".join(
                f"`{float(r[f'lat_median_{p}']):.1f}`" for p in _PCTS
            )
            rows.append(f"| `{_MODE_DISP[mode]}` | {mc} | {vals} |")
    rows.append("\n*median latency (µs)*")
    return rows


def _placement_raw_table(df: pd.DataFrame) -> list[str]:
    rows = [
        "| sqp | Mode | p50 | p90 | p95 | p99 | p99.9 |",
        "|-----|------|-----|-----|-----|-----|-------|",
    ]
    for sqp in sorted(df["sqp"].unique()):
        for mode in _MODE_ORD:
            sub = df[(df["mode"] == mode) & (df["sqp"] == sqp)]
            if sub.empty:
                continue
            r    = sub.iloc[0]
            vals = " | ".join(
                f"`{float(r[f'lat_median_{p}']):.2f}`" for p in _PCTS
            )
            rows.append(f"| {sqp} | `{_MODE_DISP[mode]}` | {vals} |")
    rows.append("\n*median latency (µs)*")
    return rows


def _step3_response_table(response_profile: dict, ctrl_name: str) -> list[str]:
    rows = [
        f"| {ctrl_name} | Δ̄_c (µs) | Δ̄_c_norm | R |",
        "|------------|----------|----------|---|",
    ]
    for v, val in sorted(response_profile.items(), key=lambda x: int(x[0])):
        rows.append(
            f"| {v} | `{val['delta_bar']:.1f}` |"
            f" `{val['delta_bar_norm']:.4f}` | `{val['R']:.4f}` |"
        )
    return rows


def _load_cand_response(case_key: str, handle: str) -> dict | None:
    path = DIAG_DIR / case_key / "diagnostic_results.json"
    data = json.loads(path.read_text())
    for c in data[0]["step3"]["candidate_results"]:
        if (c.get("handle") == handle
                or c.get("candidate", {}).get("handle") == handle):
            return c.get("response_profile")
    return None


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------

def _case1_sections(df_b: pd.DataFrame) -> list[str]:
    lines: list[str] = ["#### Case 1", ""]

    # [B-1] case1-step0-e2e-latency
    lines += _section("Step 0 e2e Latency", "case1-step0-e2e-latency")
    lines += ["Data: base_exp write 128 KB, batch=4, sqp=2, uthr=1. Unit: µs.", ""]
    try:
        mask = (
            (df_b["op"] == "write") & (df_b["bs_kb"] == 128) &
            (df_b["batch"] == 4)   & (df_b["sqp"] == 2) & (df_b["uthr"] == 1)
        )
        lines += _e2e_table(df_b[mask], "base_exp")
    except Exception as e:
        lines += _err(str(e))

    # [B-2] case1-step1-traceon-lat-cmp
    lines += _section("Step 1 Trace-on Layer Decomp Δ", "case1-step1-traceon-lat-cmp")
    lines += ["Data: case_exp case1 ftrace=on, Δ vs interrupt. Unit: µs.", ""]
    try:
        df = load_case_exp("case1")
        mask = (
            (df["ftrace"] == "on")  & (df["op"] == "write") &
            (df["bs_kb"] == 128)    & (df["batch"] == 4) &
            (df["sqp"] == 2)        & (df["uthr"] == 1)
        )
        lines += _layer_diff_table(df[mask])
    except Exception as e:
        lines += _err(str(e))

    # [B-3] case1-step3-mc-lat-sweep
    lines += _section("Step 3 mc Lat Sweep", "case1-step3-mc-lat-sweep")
    lines += ["Data: case1 IOPoll min_complete sweep. Unit: µs.", ""]
    try:
        lines += _mc_sweep_table(load_interv2("case1_min_complete_sweep_statistical.csv"))
    except Exception as e:
        lines += _err(str(e))

    # [B-4] case1-step3-mc-response
    lines += _section("Step 3 mc Response", "case1-step3-mc-response")
    lines += ["Data: case1/diagnostic_results.json, handle=min_complete.", ""]
    try:
        rp = _load_cand_response("case1", "min_complete")
        if rp:
            lines += _step3_response_table(rp, "mc (v)")
        else:
            lines += _err("min_complete candidate not found in JSON")
    except Exception as e:
        lines += _err(str(e))

    return lines


def _case2_sections(df_b: pd.DataFrame) -> list[str]:
    lines: list[str] = ["#### Case 2", ""]

    # [B-5] case2-step0-e2e-latency
    lines += _section("Step 0 e2e Latency", "case2-step0-e2e-latency")
    lines += ["Data: base_exp write 4 KB, batch=32, sqp=2, uthr=1. Unit: µs.", ""]
    try:
        mask = (
            (df_b["op"] == "write") & (df_b["bs_kb"] == 4) &
            (df_b["batch"] == 32)   & (df_b["sqp"] == 2) & (df_b["uthr"] == 1)
        )
        lines += _e2e_table(df_b[mask], "base_exp")
    except Exception as e:
        lines += _err(str(e))

    # [B-6] case2-step1-layer-decomp
    lines += _section("Step 1 Layer Decomp Δ (trace-on)", "case2-step1-layer-decomp")
    lines += ["Data: case_exp case2 ftrace=on, Δ vs interrupt. Unit: µs.", ""]
    try:
        df = load_case_exp("case2")
        mask = (
            (df["ftrace"] == "on") & (df["op"] == "write") &
            (df["bs_kb"] == 4)     & (df["batch"] == 32) &
            (df["sqp"] == 2)       & (df["uthr"] == 1)
        )
        lines += _layer_diff_table(df[mask])
    except Exception as e:
        lines += _err(str(e))

    # [B-7] case2-step3-placement-lat-sweep
    lines += _section("Step 3 Placement Lat Sweep (raw)", "case2-step3-placement-lat-sweep")
    lines += ["Data: sqpoll_interv CSV, raw median latency per mode/sqp. Unit: µs.", ""]
    try:
        lines += _placement_raw_table(load_interv("case2_sqpoll_placement_statistical.csv"))
    except Exception as e:
        lines += _err(str(e))

    # [B-8] case2-step3-placement-response
    lines += _section("Step 3 Placement Response (Δ̄_c)", "case2-step3-placement-response")
    lines += ["Data: ω_p-weighted Δ̄_c^(v) from sqpoll_interv CSV. Unit: µs.", ""]
    try:
        from plot_case2 import _compute_placement_delta_bars as _cpdb  # type: ignore[import]
        pres = _cpdb()
        if pres:
            lines += ["| sqp (v) | Δ̄_c (µs) |", "|---------|----------|"]
            for v, db in sorted(pres.items()):
                lines.append(f"| {v} | `{db:.1f}` |")
            lines.append("")
        else:
            lines += _err("placement delta_bars returned None")
    except Exception as e:
        lines += _err(str(e))

    # [B-9] case2-step3-mc-lat-sweep
    lines += _section("Step 3 mc Lat Sweep", "case2-step3-mc-lat-sweep")
    lines += ["Data: case2 IOPoll min_complete sweep. Unit: µs.", ""]
    try:
        lines += _mc_sweep_table(load_interv2("case2_min_complete_sweep_statistical.csv"))
    except Exception as e:
        lines += _err(str(e))

    # [B-10] case2-step3-mc-response
    lines += _section("Step 3 mc Response", "case2-step3-mc-response")
    lines += ["Data: case2/diagnostic_results.json, handle=min_complete.", ""]
    try:
        rp = _load_cand_response("case2", "min_complete")
        if rp:
            lines += _step3_response_table(rp, "mc (v)")
        else:
            lines += _err("min_complete candidate not found in JSON")
    except Exception as e:
        lines += _err(str(e))

    return lines


def _rocksdb_sections() -> list[str]:
    lines: list[str] = ["#### RocksDB", ""]

    # [B-11] rocksdb-backend-comparison
    lines += _section("Backend Comparison (Table 5)", "rocksdb-backend-comparison")
    lines += ["Data: data/rocksdb/step0_step1_sweep/merged.csv. Unit: µs (mean p50 ± std).", ""]
    try:
        conds = _rocksdb_mod.TABLE5_CONDITIONS
        lines += [
            "| Backend | " + " | ".join(conds) + " |",
            "|---------|" + "---|".join(["---"] * len(conds)) + "|",
        ]
        for backend, vals in _rocksdb_mod._load_table5_data().items():
            cells = " | ".join(f"`{m:.0f} ± {s:.0f}`" for m, s in vals)
            lines.append(f"| `{backend}` | {cells} |")
        lines.append("")
    except Exception as e:
        lines += _err(str(e))

    # [B-12] rocksdb-step0-e2e-latency
    lines += _section("Step 0 e2e Latency Profile", "rocksdb-step0-e2e-latency")
    lines += [
        "Data: data/rocksdb/step0_step1_sweep/merged.csv"
        " (bs=16, th=8, vs=16KB). Unit: µs.",
        "",
    ]
    try:
        profile = _rocksdb_mod._load_step0_profile()
        rows = [
            "| Mode | p50 | p90 | p95 | p99 | p99.9 |",
            "|------|-----|-----|-----|-----|-------||",
        ]
        for mode in ["interrupt", "iopoll", "sqpoll", "sqpoll_iopoll"]:
            vals  = profile.get(mode, [])
            cells = " | ".join(f"`{v:.0f}`" for v in vals)
            rows.append(f"| `{mode}` | {cells} |")
        lines += rows
        lines.append("")
    except Exception as e:
        lines += _err(str(e))

    return lines


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_axis_b_report() -> list[str]:
    """Return Markdown lines for the [B] Figure Display Values section."""
    lines: list[str] = [
        "## [B] Figure Display Values",
        "",
        "Source: statistical CSVs → plot functions.",
        "",
    ]
    try:
        df_b = load_base_exp()
    except Exception as e:
        return lines + [f"> ⚠ Could not load base_exp CSV: {e}", ""]

    lines += _case1_sections(df_b)
    lines += [""]
    lines += _case2_sections(df_b)
    lines += [""]
    lines += _rocksdb_sections()
    return lines


# ---------------------------------------------------------------------------
# Standalone entry point
# ---------------------------------------------------------------------------

def main() -> None:
    print("\n".join(build_axis_b_report()))


if __name__ == "__main__":
    main()
