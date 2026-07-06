#!/usr/bin/env python3
"""
run_full_sensitivity_sweep.py
------------------------------
OFAT + 2D interaction sensitivity sweep for all configurable thresholds.

Parameters swept:
  OFAT (one-factor-at-a-time, each varied while others remain at default):
    tau_rep:     {0.5, 0.6*, 0.7}
    tau_G:       {0.3, 0.5*, 0.7}
    tau_delta_G: {0.1, 0.2*, 0.3}
    tau_R:       {0.05, 0.10*, 0.20}
    tau_delta_R: {0.08, 0.15*, 0.25}
    tau_cov:     {0.15, 0.30*, 0.45}
    omega_p:     {uniform, default*, tail-heavy}

  Interaction grids (2D, 3×3 each):
    tau_G   × tau_delta_G  (Step1 layer support)
    tau_R   × tau_cov      (Step3 response label)
    tau_rep × tau_R        (cross-step: U0 gate vs response threshold)

Cases: Case1, Case2 (base diagnostic protocol), RocksDB.

Output structure:
  src/diagnostic_protocol/intermediate/sensitivity/
    ofat/{param_name}/{value_tag}/case1/diagnostic_results.json
    ofat/{param_name}/{value_tag}/case2/diagnostic_results.json
    ofat/{param_name}/{value_tag}/rocksdb/summary.json
    interaction/{grid_name}/{tag}/case1/...
    interaction/{grid_name}/{tag}/case2/...
    interaction/{grid_name}/{tag}/rocksdb/summary.json

Usage (from workspace root):
  python scripts/sensitivity/run_full_sensitivity_sweep.py
  python scripts/sensitivity/run_full_sensitivity_sweep.py --mode ofat
  python scripts/sensitivity/run_full_sensitivity_sweep.py --mode interaction
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT       = Path(__file__).resolve().parent.parent.parent   # artifact/
SENS_BASE  = ROOT / "src/diagnostic_protocol/intermediate/sensitivity"
PYTHON     = sys.executable
DIAG_SCRIPT = str(ROOT / "src/diagnostic_protocol/run_diagnostic.py")

STEP0_DIR       = str(ROOT / "data/microbench/step0_base_sweep")
CASE1_STEP1_DIR = str(ROOT / "data/microbench/case1/step1")
CASE1_INTERV_DIR = str(ROOT / "data/microbench/case1/step3_min_complete")
CASE2_STEP1_DIR = str(ROOT / "data/microbench/case2/step1")
CASE2_INTERV1_DIR = str(ROOT / "data/microbench/case2/step3_min_complete")
CASE2_INTERV2_DIR = str(ROOT / "data/microbench/case2/step3_placement_relation")

ROCKSDB_SCRIPT = str(ROOT / "src/diagnostic_protocol/run_rocksdb.py")

# ---------------------------------------------------------------------------
# Parameter grids
# ---------------------------------------------------------------------------

# OFAT grid: (param_name, cli_flag, [(value_tag, cli_value), ...])
# The middle entry is the default.
OFAT_PARAMS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("tau_rep",     "--tau-rep",        [("0.5", "0.5"),  ("0.6", "0.6"),  ("0.7", "0.7")]),
    ("tau_G",       "--tau-G",          [("0.3", "0.3"),  ("0.5", "0.5"),  ("0.7", "0.7")]),
    ("tau_delta_G", "--tau-delta-G",    [("0.1", "0.1"),  ("0.2", "0.2"),  ("0.3", "0.3")]),
    ("tau_R",       "--tau-R",          [("0.05", "0.05"), ("0.10", "0.10"), ("0.20", "0.20")]),
    ("tau_delta_R", "--tau-delta-R",    [("0.08", "0.08"), ("0.15", "0.15"), ("0.25", "0.25")]),
    ("tau_cov",     "--tau-cov",        [("0.15", "0.15"), ("0.30", "0.30"), ("0.45", "0.45")]),
    ("omega_p",     "--omega-p-profile", [("uniform", "uniform"), ("default", "default"), ("tail-heavy", "tail-heavy")]),
]

# Interaction grids: (grid_name, (paramA_name, cli_flagA, [valA, ...]), (paramB_name, cli_flagB, [valB, ...]))
INTERACTION_GRIDS: list[tuple[str,
                               tuple[str, str, list[str]],
                               tuple[str, str, list[str]]]] = [
    (
        "tau_G_x_tau_delta_G",
        ("tau_G",       "--tau-G",       ["0.3", "0.5", "0.7"]),
        ("tau_delta_G", "--tau-delta-G", ["0.1", "0.2", "0.3"]),
    ),
    (
        "tau_R_x_tau_cov",
        ("tau_R",   "--tau-R",   ["0.05", "0.10", "0.20"]),
        ("tau_cov", "--tau-cov", ["0.15", "0.30", "0.45"]),
    ),
    (
        "tau_rep_x_tau_R",
        ("tau_rep", "--tau-rep", ["0.5", "0.6", "0.7"]),
        ("tau_R",   "--tau-R",   ["0.05", "0.10", "0.20"]),
    ),
]

# ---------------------------------------------------------------------------
# Command builders
# ---------------------------------------------------------------------------

def _base_flags(extra_flags: list[str]) -> list[str]:
    """Extra CLI flags to inject (param override flags only)."""
    return [f for f in extra_flags if f]  # filter empty strings


def cmd_case1(extra_flags: list[str], out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        PYTHON, DIAG_SCRIPT,
        "--step0-dir", STEP0_DIR,
        "--step1-dir", CASE1_STEP1_DIR,
        "--steps", "0,1,2,3",
        "--theta", "write:128:4:1:2",
        "--interv-dir", f"min_complete:1:{CASE1_INTERV_DIR}",
        "--output-dir", str(out_dir),
    ]
    return cmd + _base_flags(extra_flags)


def cmd_case2(extra_flags: list[str], out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        PYTHON, DIAG_SCRIPT,
        "--step0-dir", STEP0_DIR,
        "--step1-dir", CASE2_STEP1_DIR,
        "--steps", "0,1,2,3",
        "--theta", "write:4:32:1:2",
        "--interv-dir", f"min_complete:1:{CASE2_INTERV1_DIR}",
        "--interv-dir", f"placement_relation:2:{CASE2_INTERV2_DIR}:2",
        "--output-dir", str(out_dir),
    ]
    return cmd + _base_flags(extra_flags)


def cmd_rocksdb(extra_flags: list[str], out_json: Path) -> list[str]:
    out_json.parent.mkdir(parents=True, exist_ok=True)
    cmd = [PYTHON, ROCKSDB_SCRIPT, "--output-json", str(out_json)]
    return cmd + _base_flags(extra_flags)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

_run_count = [0]
_total = [0]


def _run(cmd: list[str], label: str) -> bool:
    _run_count[0] += 1
    print(f"\n[{_run_count[0]}/{_total[0]}] {label}")
    print("  " + " ".join(cmd[-6:]))  # show last few args for brevity
    result = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ERROR (exit {result.returncode}):")
        print(result.stderr[-800:] if result.stderr else "(no stderr)")
        return False
    # Print last few lines of stdout for progress indicator
    out_lines = result.stdout.strip().splitlines()
    for line in out_lines[-4:]:
        print(f"  {line}")
    return True


def _flags_for_param(cli_flag: str, cli_value: str) -> list[str]:
    """Return [] for 'default' omega_p profile (don't pass the flag)."""
    if cli_flag == "--omega-p-profile" and cli_value == "default":
        return []
    return [cli_flag, cli_value]


def _val_tag_label(tag: str) -> str:
    return tag.replace(".", "p").replace("-", "_")


# ---------------------------------------------------------------------------
# OFAT sweep
# ---------------------------------------------------------------------------

def run_ofat() -> None:
    print("\n" + "=" * 60)
    print("OFAT SWEEP")
    print("=" * 60)
    for param_name, cli_flag, values in OFAT_PARAMS:
        for val_tag, cli_val in values:
            tag_dir = SENS_BASE / "ofat" / param_name / val_tag
            extra = _flags_for_param(cli_flag, cli_val)

            _run(cmd_case1(extra, tag_dir / "case1"), f"{param_name}={val_tag} Case1")
            _run(cmd_case2(extra, tag_dir / "case2"), f"{param_name}={val_tag} Case2")
            _run(
                cmd_rocksdb(extra, tag_dir / "rocksdb" / "summary.json"),
                f"{param_name}={val_tag} RocksDB",
            )


# ---------------------------------------------------------------------------
# Interaction sweep
# ---------------------------------------------------------------------------

def run_interaction() -> None:
    print("\n" + "=" * 60)
    print("INTERACTION SWEEP")
    print("=" * 60)
    for grid_name, (nameA, flagA, valsA), (nameB, flagB, valsB) in INTERACTION_GRIDS:
        for va in valsA:
            for vb in valsB:
                cell_tag = f"{nameA}{va}_{nameB}{vb}"
                tag_dir  = SENS_BASE / "interaction" / grid_name / cell_tag
                extra = [flagA, va, flagB, vb]

                _run(cmd_case1(extra, tag_dir / "case1"), f"{grid_name} ({va},{vb}) Case1")
                _run(cmd_case2(extra, tag_dir / "case2"), f"{grid_name} ({va},{vb}) Case2")
                _run(
                    cmd_rocksdb(extra, tag_dir / "rocksdb" / "summary.json"),
                    f"{grid_name} ({va},{vb}) RocksDB",
                )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _count_runs(mode: str) -> int:
    n = 0
    cases = 3  # case1 + case2 + rocksdb
    if mode in ("ofat", "all"):
        for _, _, values in OFAT_PARAMS:
            n += len(values) * cases
    if mode in ("interaction", "all"):
        for _, (_, _, valsA), (_, _, valsB) in INTERACTION_GRIDS:
            n += len(valsA) * len(valsB) * cases
    return n


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run full OFAT + interaction sensitivity sweep."
    )
    parser.add_argument(
        "--mode", default="all", choices=["ofat", "interaction", "all"],
        help="Which sweeps to run (default: all).",
    )
    args = parser.parse_args()

    _total[0] = _count_runs(args.mode)
    print(f"Sensitivity sweep: mode={args.mode}, total runs={_total[0]}")
    print(f"Output base: {SENS_BASE}")

    if args.mode in ("ofat", "all"):
        run_ofat()
    if args.mode in ("interaction", "all"):
        run_interaction()

    print("\n" + "=" * 60)
    print(f"Done: {_run_count[0]}/{_total[0]} runs executed.")
    print(f"Next: python3 scripts/sensitivity/generate_sensitivity_tables.py")
    print("=" * 60)


if __name__ == "__main__":
    main()
