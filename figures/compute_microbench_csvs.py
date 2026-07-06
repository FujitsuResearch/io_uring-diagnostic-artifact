#!/usr/bin/env python3
"""
Compute statistical CSV files for artifact figure generation.

Reads raw microbenchmark log files from data/microbench/ and produces
pre-computed statistical CSV files in analysis/figure_data/.  These CSVs
are consumed by figures/utils.py when generating the paper figures.

Output layout (all under artifact/analysis/figure_data/)
---------------------------------------------------------
  base_exp/
      base_sweep_statistical.csv
          ← data/microbench/step0_base_sweep/
      sqp1_sweep_statistical.csv
          ← data/microbench/intro_stats/   (pre-aggregated; no raw logs)

  case_exp/
      case1_statistical.csv
          ← data/microbench/case1/step1/   (Case 1: write 128 KB batch=4)
      case2_statistical.csv
          ← data/microbench/case2/step1/   (Case 2: write 4 KB batch=32)

  step3_interv/
      case2_sqpoll_placement_statistical.csv
          ← data/microbench/case2/step3_placement_relation/
      case1_min_complete_ref_statistical.csv
          ← data/microbench/case1/step3_min_complete/
      case2_min_complete_ref_statistical.csv
          ← data/microbench/case2/step3_min_complete/

  step3_interv2/
      case2_min_complete_sweep_statistical.csv
          ← data/microbench/case2/step3_min_complete/
      case1_min_complete_sweep_statistical.csv
          ← data/microbench/case1/step3_min_complete/

Usage (from artifact root directory):
    python figures/compute_microbench_csvs.py

Options:
    --only-base    Generate only the base-exp CSV.
    --only-cases   Generate only the case-exp CSVs.
    --only-interv  Generate only the intervention CSVs.
    -v / --verbose Increase output verbosity.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

# ---------------------------------------------------------------------------
# Paths (relative to artifact root)
# ---------------------------------------------------------------------------

ARTIFACT_ROOT = Path(__file__).resolve().parent.parent

# Root for all figure intermediate data (parallel to analysis/case1, case2, …)
FIGURE_DATA_DIR = ARTIFACT_ROOT / "analysis" / "figure_data"

# Input directories
BASE_EXP_DIR          = ARTIFACT_ROOT / "data" / "microbench" / "step0_base_sweep"
INTRO_STATS_DIR       = ARTIFACT_ROOT / "data" / "microbench" / "intro_stats"
CASE1_STEP1_DIR       = ARTIFACT_ROOT / "data" / "microbench" / "case1" / "step1"
CASE2_STEP1_DIR       = ARTIFACT_ROOT / "data" / "microbench" / "case2" / "step1"
CASE_READ_128_STEP1_DIR = ARTIFACT_ROOT / "data" / "microbench" / "case_read_128_batch4" / "step1"
CASE_READ_4_STEP1_DIR   = ARTIFACT_ROOT / "data" / "microbench" / "case_read_4_batch1"   / "step1"
CASE1_STEP3_MC_DIR    = ARTIFACT_ROOT / "data" / "microbench" / "case1" / "step3_min_complete"
CASE2_STEP3_MC_DIR    = ARTIFACT_ROOT / "data" / "microbench" / "case2" / "step3_min_complete"
CASE2_STEP3_PLACE_DIR = ARTIFACT_ROOT / "data" / "microbench" / "case2" / "step3_placement_relation"

# Output directories (all under analysis/figure_data/)
BASE_EXP_OUT_DIR  = FIGURE_DATA_DIR / "base_exp"
CASE_EXP_OUT_DIR  = FIGURE_DATA_DIR / "case_exp"
INTERV_OUT_DIR    = FIGURE_DATA_DIR / "step3_interv"
INTERV2_OUT_DIR   = FIGURE_DATA_DIR / "step3_interv2"

# ---------------------------------------------------------------------------
# Output CSV names
# These must match the defaults in figures/utils.py and the constants
# hard-coded in plot_case1.py / plot_case2.py.
# ---------------------------------------------------------------------------

BASE_EXP_CSV_NAME = "base_sweep_statistical.csv"
SQP1_EXP_CSV_NAME = "sqp1_sweep_statistical.csv"   # Intro placement: sqp=1 sweep (pre-aggregated)
CASE1_CSV_NAME    = "case1_statistical.csv"   # Case Study 1: write 128 KB batch=4 IOPoll
CASE2_CSV_NAME    = "case2_statistical.csv"   # Case Study 2: write 4 KB batch=32 SQPoll
CASE_READ_128_CSV_NAME = "case_read_128_batch4_statistical.csv"  # sqp placement comparison: read 128 KB batch=4
CASE_READ_4_CSV_NAME   = "case_read_4_batch1_statistical.csv"     # Intro comparison: read 4 KB batch=1

# step3_interv/
CASE2_SQPOLL_PLACEMENT_CSV  = "case2_sqpoll_placement_statistical.csv"
CASE1_MIN_COMPLETE_REF_CSV  = "case1_min_complete_ref_statistical.csv"
CASE2_MIN_COMPLETE_REF_CSV  = "case2_min_complete_ref_statistical.csv"

# step3_interv2/
CASE1_MIN_COMPLETE_SWEEP_CSV = "case1_min_complete_sweep_statistical.csv"
CASE2_MIN_COMPLETE_SWEEP_CSV = "case2_min_complete_sweep_statistical.csv"

# ---------------------------------------------------------------------------
# Shared utilities
# ---------------------------------------------------------------------------

_PERCENTILE_KEYS = ["avg", "min", "p50", "p90", "p95", "p99", "p999", "max"]
_FTRACE_PCTS     = ["p50", "p90", "p95", "p99", "p999"]
_FTRACE_COMPS    = ["uring", "block", "nvme"]


def extract_e2e_stats(log_path: Path) -> dict | None:
    """Parse latency statistics and throughput from a benchmark log file."""
    try:
        content = log_path.read_text(errors="replace")
    except OSError as exc:
        print(f"  [warn] Cannot read {log_path.name}: {exc}")
        return None

    lat_match = re.search(
        r"=== Latency Statistics \(usec\) ===\s*\n(.*?)\n\n",
        content,
        re.DOTALL,
    )
    if not lat_match:
        return None

    lat_section = lat_match.group(1)
    patterns = {
        "avg":  r"Average:\s*([\d.]+)",
        "min":  r"Min:\s*([\d.]+)",
        "p50":  r"p50:\s*([\d.]+)",
        "p90":  r"p90:\s*([\d.]+)",
        "p95":  r"p95:\s*([\d.]+)",
        "p99":  r"p99:\s*([\d.]+)",
        "p999": r"p99\.9:\s*([\d.]+)",
        "max":  r"Max:\s*([\d.]+)",
    }

    stats: dict = {}
    for key, pat in patterns.items():
        m = re.search(pat, lat_section)
        stats[f"lat_{key}"] = float(m.group(1)) if m else None

    m = re.search(r"throughput=([\d.]+) MiB/s", content)
    stats["throughput_mib"] = float(m.group(1)) if m else None
    return stats


def bootstrap_median_ci(
    data: list[float], n_boot: int = 1000
) -> tuple[float | None, float | None]:
    """Return (ci_lower, ci_upper) for the median via bootstrapping."""
    if len(data) < 2:
        return None, None
    rng = np.random.default_rng(42)
    arr = np.array(data)
    medians = sorted(
        float(np.median(rng.choice(arr, size=len(arr), replace=True)))
        for _ in range(n_boot)
    )
    return float(np.percentile(medians, 2.5)), float(np.percentile(medians, 97.5))


def _aggregate_group(
    files: list[Path],
    pct_keys: list[str],
    label: str = "",
) -> tuple | None:
    """
    Read e2e stats from *files*.
    Returns (lat_data_dict, tput_data) or None if data is insufficient.
    """
    lat_data: dict[str, list[float]] = {p: [] for p in pct_keys}
    tput_data: list[float] = []
    for lf in files:
        s = extract_e2e_stats(lf)
        if not s:
            continue
        for p in pct_keys:
            if s.get(f"lat_{p}") is not None:
                lat_data[p].append(s[f"lat_{p}"])
        if s.get("throughput_mib") is not None:
            tput_data.append(s["throughput_mib"])

    min_lat = min(len(lat_data[p]) for p in pct_keys)
    if min_lat < 2 or len(tput_data) < 2:
        print(f"  [warn] Insufficient data for {label} — skipping.")
        return None
    if min_lat < len(files) or len(tput_data) < len(files):
        print(f"  [warn] Partial data for {label}: "
              f"expected {len(files)}, got lat={min_lat}, tput={len(tput_data)}.")
    return lat_data, tput_data


def _write_csv(out_csv: Path, header: list[str], rows: list[list]) -> None:
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"  Written {len(rows)} rows → {out_csv}")


# ---------------------------------------------------------------------------
# Ftrace histogram parsing (for case-exp CSVs)
# ---------------------------------------------------------------------------

def _parse_histogram_file(filepath: Path) -> list[tuple[float, int]]:
    """Parse a ftrace histogram file, merging log2 and linear sections."""
    log2_buckets: list[tuple[float, int]] = []
    linear_sections: list[tuple[float, float, list]] = []
    cur_type: str | None = None
    cur_range: tuple[float, float] = (0.0, float("inf"))
    cur_linear: list[tuple[float, int]] = []

    with filepath.open(errors="replace") as f:
        for line in f:
            if "trigger info:" in line:
                if cur_type == "linear" and cur_linear:
                    linear_sections.append((cur_range[0], cur_range[1], cur_linear))
                    cur_linear = []
                if "log2" in line:
                    cur_type = "log2"
                elif "linear" in line:
                    cur_type = "linear"
                    if "if lat<" in line:
                        m = re.search(r"if lat<(\d+)", line)
                        cur_range = (0.0, float(m.group(1))) if m else (0.0, float("inf"))
                    elif "if lat>=" in line and "&&lat<" in line:
                        m = re.search(r"if lat>=(\d+)&&lat<(\d+)", line)
                        cur_range = ((float(m.group(1)), float(m.group(2))) if m
                                     else (0.0, float("inf")))
                    elif "if lat>=" in line:
                        m = re.search(r"if lat>=(\d+)", line)
                        cur_range = (float(m.group(1)), float("inf")) if m else (0.0, float("inf"))
                    else:
                        cur_range = (0.0, float("inf"))
                continue

            m = re.match(r"\{\s*lat:\s*~\s*2\^(\d+)\s*\}\s*hitcount:\s*(\d+)", line)
            if m and cur_type == "log2":
                exp = int(m.group(1))
                log2_buckets.append((2.0 ** (exp - 0.5), int(m.group(2))))
                continue

            m = re.match(r"\{\s*lat:\s*~\s*(\d+)-(\d+)\s*\}\s*hitcount:\s*(\d+)", line)
            if m and cur_type == "linear":
                lat_mid = (int(m.group(1)) + int(m.group(2))) / 2.0
                cur_linear.append((lat_mid, int(m.group(2))))

    if cur_type == "linear" and cur_linear:
        linear_sections.append((cur_range[0], cur_range[1], cur_linear))

    covered = [(lo, hi) for lo, hi, _ in linear_sections]
    merged: list[tuple[float, int]] = []
    for _, _, buckets in linear_sections:
        merged.extend(buckets)
    for lat, count in log2_buckets:
        if not any(lo <= lat < hi for lo, hi in covered):
            merged.append((lat, count))
    return merged


def _calculate_percentiles(
    buckets: list[tuple[float, int]], percentiles: list[float]
) -> dict[float, float | None]:
    if not buckets:
        return {p: None for p in percentiles}
    sorted_buckets = sorted(buckets, key=lambda x: x[0])
    total = sum(c for _, c in sorted_buckets)
    if total == 0:
        return {p: None for p in percentiles}
    cumulative: list[tuple[float, float]] = []
    running = 0.0
    for lat, count in sorted_buckets:
        running += count
        cumulative.append((lat, running))
    result: dict[float, float | None] = {}
    for p in percentiles:
        target = total * (p / 100.0)
        for lat, cum_count in cumulative:
            if cum_count >= target:
                result[p] = lat
                break
        else:
            result[p] = cumulative[-1][0] if cumulative else None
    return result


def extract_ftrace_stats(trace_dir: Path) -> dict[str, float | None]:
    """Compute layer latency percentiles from a ftrace trace directory."""
    stats: dict[str, float | None] = {}
    pct_vals = [50.0, 90.0, 95.0, 99.0, 99.9]
    for component in _FTRACE_COMPS:
        if component == "block":
            buckets: list[tuple[float, int]] = []
            for sub in ["remote", "direct"]:
                dist_file = trace_dir / f"block_latency_{sub}_distribution.txt"
                if dist_file.exists() and dist_file.stat().st_size > 0:
                    buckets.extend(_parse_histogram_file(dist_file))
        else:
            dist_file = trace_dir / f"{component}_latency_distribution.txt"
            buckets = _parse_histogram_file(dist_file) if dist_file.exists() else []
        pcts = _calculate_percentiles(buckets, pct_vals)
        for p in pct_vals:
            key = f"{component}_p{int(p) if p == int(p) else str(p).replace('.', '')}"
            stats[key] = pcts[p]
    return stats


# ---------------------------------------------------------------------------
# BASE-EXP statistical CSV
# ---------------------------------------------------------------------------

_BASE_PAT = re.compile(
    r"(?:round_\d+_)?op_(?P<op>\w+)__mode_(?P<mode>\w+)__bs_(?P<bs>\d+)KB__"
    r"batch_(?P<batch>\d+)__total_(?P<total>\d+)MB__uthr(?P<uthr>-?\d+)__"
    r"sqp(?P<sqp>-?\d+)__.*\.log"
)


def _parse_base_key(name: str):
    m = _BASE_PAT.search(name)
    if not m:
        return None
    g = m.groupdict()
    return (g["op"], g["mode"], int(g["bs"]), int(g["batch"]),
            int(g["total"]), int(g["uthr"]), int(g["sqp"]))


def generate_base_exp_csv(
    sweep_dir: Path, out_csv: Path, verbose: bool = False
) -> bool:
    print(f"\n[base_exp] Input : {sweep_dir}")
    print(f"[base_exp] Output: {out_csv}")

    log_files = [f for f in sweep_dir.glob("*.log") if f.name.startswith("round_")]
    if not log_files:
        print(f"  [error] No round_*.log files found in {sweep_dir}")
        return False

    groups: dict = defaultdict(list)
    for lf in log_files:
        key = _parse_base_key(lf.name)
        if key:
            groups[key].append(lf)
        elif verbose:
            print(f"  [skip] Cannot parse: {lf.name}")

    print(f"  Found {len(groups)} parameter sets.")

    header = ["op", "mode", "bs_kb", "batch", "total_mb", "uthr", "sqp"]
    for p in _PERCENTILE_KEYS:
        header.extend([f"lat_median_{p}", f"lat_ci_lower_{p}", f"lat_ci_upper_{p}"])
    header.extend(["throughput_median", "throughput_ci_lower", "throughput_ci_upper"])

    rows: list[list] = []
    skipped = 0
    for key, files in sorted(groups.items()):
        if len(files) != 20:
            print(f"  [warn] Expected 20 rounds for {key[:3]}…, found {len(files)}. Skipping.")
            skipped += 1
            continue

        result = _aggregate_group(files, _PERCENTILE_KEYS, str(key[:3]))
        if result is None:
            skipped += 1
            continue
        lat_data, tput_data = result

        bs_bytes = key[2] * 1024
        iops_data = [(mib * 1024 * 1024) / bs_bytes for mib in tput_data]

        row: list = list(key)
        for p in _PERCENTILE_KEYS:
            med = float(np.median(lat_data[p]))
            lo, hi = bootstrap_median_ci(lat_data[p])
            row.extend([med, lo, hi])
        t_med = float(np.median(iops_data))
        t_lo, t_hi = bootstrap_median_ci(iops_data)
        row.extend([t_med, t_lo, t_hi])
        rows.append(row)

    if skipped:
        print(f"  [warn] {skipped} parameter set(s) skipped.")

    _write_csv(out_csv, header, rows)
    return True


# ---------------------------------------------------------------------------
# CASE-EXP statistical CSV (step1/step2 data with ftrace on/off)
# ---------------------------------------------------------------------------

_CASE_PAT = re.compile(
    r"ftrace_(?P<ftrace>on|off)_round_(?P<round>\d+)_op_(?P<op>\w+)__"
    r"mode_(?P<mode>\w+)__bs_(?P<bs>\d+)KB__batch_(?P<batch>\d+)__"
    r"total_(?P<total>\d+)MB__uthr(?P<uthr>-?\d+)__sqp(?P<sqp>-?\d+)__.*\.log"
)
_TRACE_DIR_PAT_MODE  = re.compile(
    r"ftrace_on_round_(\d+)_mode_(\w+)_ftrace_results_.*\.trace"
)
_TRACE_DIR_PAT_ROUND = re.compile(
    r"ftrace_on_round_(\d+)_ftrace_results_.*\.trace"
)


def _parse_case_key(name: str):
    m = _CASE_PAT.match(name)
    if not m:
        return None, None
    g = m.groupdict()
    key = (g["ftrace"], g["op"], g["mode"],
           int(g["bs"]), int(g["batch"]), int(g["total"]),
           int(g["uthr"]), int(g["sqp"]))
    return key, int(g["round"])


def generate_case_exp_csv(
    case_dir: Path,
    out_csv: Path,
    case_label: str = "",
    verbose: bool = False,
) -> bool:
    label = case_label or case_dir.name
    print(f"\n[case_exp/{label}] Input : {case_dir}")
    print(f"[case_exp/{label}] Output: {out_csv}")

    log_files = [f for f in case_dir.glob("*.log") if f.name.startswith("ftrace_")]
    if not log_files:
        print(f"  [error] No ftrace_*.log files in {case_dir}")
        return False

    log_groups: dict = defaultdict(list)
    for lf in log_files:
        key, rnum = _parse_case_key(lf.name)
        if key:
            log_groups[key].append((lf, rnum))
        elif verbose:
            print(f"  [skip] Cannot parse: {lf.name}")

    round_mode_to_trace: dict[tuple[int, str], Path] = {}
    round_to_trace: dict[int, Path] = {}
    for td in case_dir.iterdir():
        if not td.is_dir():
            continue
        m = _TRACE_DIR_PAT_MODE.match(td.name)
        if m:
            round_mode_to_trace[(int(m.group(1)), m.group(2))] = td
            continue
        m = _TRACE_DIR_PAT_ROUND.match(td.name)
        if m:
            round_to_trace[int(m.group(1))] = td

    print(f"  Found {len(log_groups)} log groups, "
          f"{len(round_mode_to_trace)} per-mode + {len(round_to_trace)} round-only trace dirs.")

    header = ["ftrace", "op", "mode", "bs_kb", "batch", "total_mb", "uthr", "sqp"]
    for p in _PERCENTILE_KEYS:
        header.extend([f"lat_median_{p}", f"lat_ci_lower_{p}", f"lat_ci_upper_{p}"])
    header.extend(["throughput_median", "throughput_ci_lower", "throughput_ci_upper"])
    for comp in _FTRACE_COMPS:
        for p in _FTRACE_PCTS:
            pk = p.replace(".", "")
            header.extend([f"{comp}_{pk}_median", f"{comp}_{pk}_ci_lower",
                            f"{comp}_{pk}_ci_upper"])

    rows: list[list] = []
    skipped = 0
    for key, files_with_rounds in sorted(log_groups.items()):
        if len(files_with_rounds) < 2:
            print(f"  [warn] Only {len(files_with_rounds)} round(s) for {key[:3]}… — skipping.")
            skipped += 1
            continue

        result = _aggregate_group(
            [lf for lf, _ in files_with_rounds], _PERCENTILE_KEYS, str(key[:3])
        )
        if result is None:
            skipped += 1
            continue
        lat_data, tput_data = result

        bs_bytes = key[3] * 1024
        iops_data = [(mib * 1024 * 1024) / bs_bytes for mib in tput_data]

        row: list = list(key)
        for p in _PERCENTILE_KEYS:
            med = float(np.median(lat_data[p]))
            lo, hi = bootstrap_median_ci(lat_data[p])
            row.extend([med, lo, hi])
        t_med = float(np.median(iops_data))
        t_lo, t_hi = bootstrap_median_ci(iops_data)
        row.extend([t_med, t_lo, t_hi])

        if key[0] == "on":
            ftrace_data: dict[str, list[float]] = {
                f"{comp}_{p.replace('.', '')}": []
                for comp in _FTRACE_COMPS for p in _FTRACE_PCTS
            }
            matched = 0
            for lf, rnum in sorted(files_with_rounds, key=lambda x: x[1]):
                td = (round_mode_to_trace.get((rnum, key[2]))
                      or round_to_trace.get(rnum))
                if td is None:
                    continue
                matched += 1
                for dk, val in extract_ftrace_stats(td).items():
                    if val is not None and dk in ftrace_data:
                        ftrace_data[dk].append(val)

            if matched < 2:
                print(f"  [warn] <2 trace dirs matched for on/{key[2]} — "
                      "ftrace cols set to None.")
                for _ in _FTRACE_COMPS:
                    for _ in _FTRACE_PCTS:
                        row.extend([None, None, None])
            else:
                for comp in _FTRACE_COMPS:
                    for p in _FTRACE_PCTS:
                        dk = f"{comp}_{p.replace('.', '')}"
                        vals = ftrace_data[dk]
                        if len(vals) >= 2:
                            med = float(np.median(vals))
                            lo, hi = bootstrap_median_ci(vals)
                            row.extend([med, lo, hi])
                        else:
                            row.extend([None, None, None])
        else:
            for _ in _FTRACE_COMPS:
                for _ in _FTRACE_PCTS:
                    row.extend([None, None, None])

        rows.append(row)

    if skipped:
        print(f"  [warn] {skipped} group(s) skipped.")

    _write_csv(out_csv, header, rows)
    return True


# ---------------------------------------------------------------------------
# INTERVENTION CSVs (step3 data)
# ---------------------------------------------------------------------------

# Placement sweep: sqp varies, no min_complete in filename
_PLACE_PAT = re.compile(
    r"ftrace_off_round_\d+_"
    r"op_(?P<op>\w+)__mode_(?P<mode>[\w]+)__bs_(?P<bs>\d+)KB__"
    r"batch_(?P<batch>\d+)__total_(?P<total>\d+)MB__"
    r"uthr(?P<uthr>-?\d+)__sqp(?P<sqp>-?\d+)__"
    r"\d{8}_\d{6}\.log$"
)

# Min-complete sweep: min_complete varies
_MC_PAT = re.compile(
    r"ftrace_off_round_\d+_"
    r"op_(?P<op>\w+)__mode_(?P<mode>[\w]+)__bs_(?P<bs>\d+)KB__"
    r"batch_(?P<batch>\d+)__total_(?P<total>\d+)MB__"
    r"uthr(?P<uthr>-?\d+)__sqp(?P<sqp>-?\d+)__"
    r"min_complete(?P<mc>\d+)__"
    r"\d{8}_\d{6}\.log$"
)

_INTERV_PCTS = ["avg", "min", "p50", "p90", "p95", "p99", "p999", "max"]


def _interv_header_no_mc() -> list[str]:
    h = ["op", "mode", "bs_kb", "batch", "total_mb", "uthr", "sqp"]
    for p in _INTERV_PCTS:
        h.extend([f"lat_median_{p}", f"lat_ci_lower_{p}", f"lat_ci_upper_{p}"])
    h.extend(["throughput_median", "throughput_ci_lower", "throughput_ci_upper"])
    return h


def _interv_header_with_mc() -> list[str]:
    h = ["op", "mode", "bs_kb", "batch", "total_mb", "uthr", "sqp", "min_complete"]
    for p in _INTERV_PCTS:
        h.extend([f"lat_median_{p}", f"lat_ci_lower_{p}", f"lat_ci_upper_{p}"])
    h.extend(["throughput_median", "throughput_ci_lower", "throughput_ci_upper"])
    return h


def _build_interv_rows(groups: dict, pct_keys: list[str]) -> list[list]:
    rows = []
    for key, files in sorted(groups.items()):
        result = _aggregate_group(files, pct_keys, str(key[:3]))
        if result is None:
            continue
        lat_data, tput_data = result
        row: list = list(key)
        for p in pct_keys:
            med = float(np.median(lat_data[p]))
            lo, hi = bootstrap_median_ci(lat_data[p])
            row.extend([med, lo, hi])
        t_med = float(np.median(tput_data))
        t_lo, t_hi = bootstrap_median_ci(tput_data)
        row.extend([t_med, t_lo, t_hi])
        rows.append(row)
    return rows


def generate_placement_interv_csv(
    data_dir: Path, out_csv: Path, label: str = "", verbose: bool = False
) -> bool:
    """
    Generate a sqpoll-interv (placement sweep) CSV.
    Files vary sqp; no min_complete in filename.
    """
    lbl = label or data_dir.name
    print(f"\n[interv/{lbl}] Input : {data_dir}")
    print(f"[interv/{lbl}] Output: {out_csv}")

    log_files = [
        f for f in data_dir.glob("ftrace_off_round_*.log")
        if "_control_" not in f.name
    ]
    if not log_files:
        print(f"  [error] No ftrace_off_round_*.log files in {data_dir}")
        return False

    groups: dict = defaultdict(list)
    for lf in log_files:
        m = _PLACE_PAT.match(lf.name)
        if not m:
            if verbose:
                print(f"  [skip] Cannot parse: {lf.name}")
            continue
        g = m.groupdict()
        key = (g["op"], g["mode"], int(g["bs"]), int(g["batch"]),
               int(g["total"]), int(g["uthr"]), int(g["sqp"]))
        groups[key].append(lf)

    print(f"  Found {len(groups)} parameter sets.")
    rows = _build_interv_rows(groups, _INTERV_PCTS)
    _write_csv(out_csv, _interv_header_no_mc(), rows)
    return True


def generate_mc_interv_csv(
    data_dir: Path, out_csv: Path, label: str = "", verbose: bool = False
) -> bool:
    """
    Generate a min-complete intervention CSV.
    Files vary min_complete.
    """
    lbl = label or data_dir.name
    print(f"\n[interv/{lbl}] Input : {data_dir}")
    print(f"[interv/{lbl}] Output: {out_csv}")

    log_files = [
        f for f in data_dir.glob("ftrace_off_round_*.log")
        if "_control_" not in f.name
    ]
    if not log_files:
        print(f"  [error] No ftrace_off_round_*.log files in {data_dir}")
        return False

    groups: dict = defaultdict(list)
    for lf in log_files:
        m = _MC_PAT.match(lf.name)
        if not m:
            if verbose:
                print(f"  [skip] Cannot parse: {lf.name}")
            continue
        g = m.groupdict()
        key = (g["op"], g["mode"], int(g["bs"]), int(g["batch"]),
               int(g["total"]), int(g["uthr"]), int(g["sqp"]), int(g["mc"]))
        groups[key].append(lf)

    print(f"  Found {len(groups)} parameter sets.")
    rows = _build_interv_rows(groups, _INTERV_PCTS)
    _write_csv(out_csv, _interv_header_with_mc(), rows)
    return True


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--only-base", action="store_true", help="Generate only base-exp CSV."
    )
    parser.add_argument(
        "--only-cases", action="store_true", help="Generate only case-exp CSVs."
    )
    parser.add_argument(
        "--only-interv", action="store_true", help="Generate only intervention CSVs."
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    do_base   = not (args.only_cases or args.only_interv)
    do_cases  = not (args.only_base  or args.only_interv)
    do_interv = not (args.only_base  or args.only_cases)

    ok = True

    # ── Base-exp ────────────────────────────────────────────────────────────
    if do_base:
        if not BASE_EXP_DIR.is_dir():
            print(f"[error] Base-exp data directory not found: {BASE_EXP_DIR}")
            ok = False
        else:
            ok &= generate_base_exp_csv(
                BASE_EXP_DIR, BASE_EXP_OUT_DIR / BASE_EXP_CSV_NAME,
                verbose=args.verbose,
            )

        sqp1_src = INTRO_STATS_DIR / SQP1_EXP_CSV_NAME
        sqp1_dst = BASE_EXP_OUT_DIR / SQP1_EXP_CSV_NAME
        print(f"\n[intro_stats] Copying sqp1 sweep CSV")
        print(f"[intro_stats] Source: {sqp1_src}")
        print(f"[intro_stats] Dest  : {sqp1_dst}")
        if not sqp1_src.is_file():
            print(f"  [error] Source not found: {sqp1_src}")
            ok = False
        else:
            sqp1_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sqp1_src, sqp1_dst)
            print(f"  Copied → {sqp1_dst}")

    # ── Case-exp (step1/step2) ───────────────────────────────────────────────
    if do_cases:
        for case_dir, out_name, label in [
            (CASE1_STEP1_DIR, CASE1_CSV_NAME, "case1"),
            (CASE2_STEP1_DIR, CASE2_CSV_NAME, "case2"),
            (CASE_READ_128_STEP1_DIR, CASE_READ_128_CSV_NAME, "case_read_128_batch4"),
            (CASE_READ_4_STEP1_DIR,   CASE_READ_4_CSV_NAME,   "case_read_4_batch1"),
        ]:
            if not case_dir.is_dir():
                print(f"[error] Case-exp data directory not found: {case_dir}")
                ok = False
            else:
                ok &= generate_case_exp_csv(
                    case_dir, CASE_EXP_OUT_DIR / out_name,
                    case_label=label, verbose=args.verbose,
                )

    # ── Interventions (step3) ────────────────────────────────────────────────
    if do_interv:
        # Case 2 — placement sweep (sqp varies, no min_complete)
        if not CASE2_STEP3_PLACE_DIR.is_dir():
            print(f"[error] Placement data dir not found: {CASE2_STEP3_PLACE_DIR}")
            ok = False
        else:
            ok &= generate_placement_interv_csv(
                CASE2_STEP3_PLACE_DIR,
                INTERV_OUT_DIR / CASE2_SQPOLL_PLACEMENT_CSV,
                label="case2_sqpoll_placement", verbose=args.verbose,
            )

        # Case 1 — min_complete sweep (write 128 KB batch=4)
        if not CASE1_STEP3_MC_DIR.is_dir():
            print(f"[error] Case 1 step3 data dir not found: {CASE1_STEP3_MC_DIR}")
            ok = False
        else:
            ok &= generate_mc_interv_csv(
                CASE1_STEP3_MC_DIR,
                INTERV_OUT_DIR / CASE1_MIN_COMPLETE_REF_CSV,
                label="case1_min_complete_ref", verbose=args.verbose,
            )
            ok &= generate_mc_interv_csv(
                CASE1_STEP3_MC_DIR,
                INTERV2_OUT_DIR / CASE1_MIN_COMPLETE_SWEEP_CSV,
                label="case1_min_complete_sweep", verbose=args.verbose,
            )

        # Case 2 — min_complete sweep (write 4 KB batch=32)
        if not CASE2_STEP3_MC_DIR.is_dir():
            print(f"[error] Case 2 step3 data dir not found: {CASE2_STEP3_MC_DIR}")
            ok = False
        else:
            ok &= generate_mc_interv_csv(
                CASE2_STEP3_MC_DIR,
                INTERV_OUT_DIR / CASE2_MIN_COMPLETE_REF_CSV,
                label="case2_min_complete_ref", verbose=args.verbose,
            )
            ok &= generate_mc_interv_csv(
                CASE2_STEP3_MC_DIR,
                INTERV2_OUT_DIR / CASE2_MIN_COMPLETE_SWEEP_CSV,
                label="case2_min_complete_sweep", verbose=args.verbose,
            )

    if ok:
        print("\n[done] All statistical CSVs generated successfully.")
    else:
        print("\n[done] Completed with errors — check warnings above.")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
