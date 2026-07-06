"""
verify_supplement_s1.py
-----------------------
Verify the numerical values in Supplementary Table S1 (τ_rep sensitivity
analysis) against the OFAT sensitivity sweep outputs produced by
run_full_sensitivity_sweep.py.

Prerequisites:
    python3 scripts/sensitivity/run_full_sensitivity_sweep.py

Run from the artifact root directory:
    python3 scripts/reproduce/verify_supplement_s1.py

Outputs verification results to stdout (pass/fail per cell) and exits
non-zero if any mismatch is found.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT  = Path(__file__).resolve().parent.parent.parent
SENS_BASE  = REPO_ROOT / "src" / "diagnostic_protocol" / "intermediate" / "sensitivity"
OFAT_BASE  = SENS_BASE / "ofat" / "tau_rep"

# ---------------------------------------------------------------------------
# Table S1 reference values  (paper supplementary §S5.1, tab:tau-rep-sensitivity-metrics)
# Keys: (case, tau_rep_str) -> metric dict
# Tolerances are 0.001 (paper rounds to 2–4 decimal places).
# ---------------------------------------------------------------------------
TABLE_S1: dict[tuple[str, str], dict[str, float]] = {
    # Case 1 — step1 K values and step3 min_complete R*
    ("case1", "0.5"): {"K_off": 0.121, "K_on": 0.950, "R_star_mc": 3.39},
    ("case1", "0.6"): {"K_off": 0.121, "K_on": 0.950, "R_star_mc": 3.39},
    ("case1", "0.7"): {"K_off": 0.056, "K_on": 0.956, "R_star_mc": 2.25},
    # Case 2 — step1 K values, step3 placement_relation R* and min_complete R*
    ("case2", "0.5"): {"K_off": 0.312, "K_on": 0.185, "R_star_pl": 0.41,  "R_star_mc": 0.064},
    ("case2", "0.6"): {"K_off": 0.281, "K_on": 0.134, "R_star_pl": 0.39,  "R_star_mc": 0.069},
    ("case2", "0.7"): {"K_off": 0.233, "K_on": 0.143, "R_star_pl": 0.39,  "R_star_mc": 0.069},
    # RocksDB — step1 K values, step3 min_complete R* and taskrun_policy R*
    ("rocksdb", "0.5"): {"K_off": 0.106, "K_on": 0.147, "R_star_mc": 0.0016, "R_star_tp": 0.0000},
    ("rocksdb", "0.6"): {"K_off": 0.106, "K_on": 0.147, "R_star_mc": 0.0016, "R_star_tp": 0.0000},
    ("rocksdb", "0.7"): {"K_off": 0.094, "K_on": 0.094, "R_star_mc": 0.0016, "R_star_tp": 0.0000},
}

TAU_VALS = ["0.5", "0.6", "0.7"]


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _load_microbench(case: str, tau: str) -> dict[str, Any]:
    """Load diagnostic_results.json for a microbench case at given tau_rep."""
    p = OFAT_BASE / tau / case / "diagnostic_results.json"
    if not p.exists():
        raise FileNotFoundError(
            f"Missing: {p}\n"
            "  Run: python3 scripts/sensitivity/run_full_sensitivity_sweep.py"
        )
    raw = json.loads(p.read_text())
    item = raw if isinstance(raw, dict) else raw[0]
    s1v   = item["step1"]["validity"]
    cands = {c["handle"]: c for c in item["step3"]["candidate_results"]
             if c.get("validity")}
    mc_rs = (cands.get("min_complete", {}).get("summary") or {}).get("R_star")
    pl_rs = (cands.get("placement_relation", {}).get("summary") or {}).get("R_star")
    return {
        "K_off":    s1v.get("K"),
        "K_on":     s1v.get("K_on"),
        "R_star_mc": mc_rs,
        "R_star_pl": pl_rs,
    }


def _load_rocksdb(tau: str) -> dict[str, Any]:
    """Load summary.json for RocksDB at given tau_rep."""
    p = OFAT_BASE / tau / "rocksdb" / "summary.json"
    if not p.exists():
        raise FileNotFoundError(
            f"Missing: {p}\n"
            "  Run: python3 scripts/sensitivity/run_full_sensitivity_sweep.py"
        )
    d  = json.loads(p.read_text())
    s1 = d["step1"]
    s3 = d["step3"]
    mc = s3.get("min_complete", {})
    tp = s3.get("taskrun_policy", {})
    return {
        "K_off":     s1.get("K_off"),
        "K_on":      s1.get("K_on"),
        "R_star_mc": mc.get("R_star"),
        "R_star_tp": tp.get("R_star"),
    }


# ---------------------------------------------------------------------------
# Check helpers
# ---------------------------------------------------------------------------

_HDR = [
    "| τ_rep | Metric | Expected | Actual | Status |",
    "|-------|--------|---------|--------|--------|",
]

_METRIC_LABEL = {
    "K_off":     "K^(1,off)",
    "K_on":      "K^(1,on)",
    "R_star_mc": "R*_c  min_complete",
    "R_star_pl": "R*_c  placement_relation",
    "R_star_tp": "R*_c  taskrun_policy",
}

_TOLERANCE = {
    "K_off":     0.002,
    "K_on":      0.002,
    "R_star_mc": 0.005,
    "R_star_pl": 0.005,
    "R_star_tp": 0.0001,
}


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


def _check_row(tau: str, key: str, expected: float, actual: Any) -> tuple[str, bool]:
    tol = _TOLERANCE.get(key, 0.002)
    try:
        ok = abs(float(actual) - expected) <= tol
    except (TypeError, ValueError):
        ok = False
    label  = _METRIC_LABEL.get(key, key)
    status = "✓ OK" if ok else "✗ MISMATCH"
    row    = f"| `{tau}` | {label} | `{_fmt(expected)}` | `{_fmt(actual)}` | {status} |"
    return row, ok


# ---------------------------------------------------------------------------
# Main verification
# ---------------------------------------------------------------------------

def _section(case_label: str, case_key: str) -> tuple[list[str], int]:
    lines: list[str] = [f"### {case_label}", ""] + _HDR
    mismatch_count = 0

    for tau in TAU_VALS:
        try:
            if case_key == "rocksdb":
                actual = _load_rocksdb(tau)
            else:
                actual = _load_microbench(case_key, tau)
        except FileNotFoundError as exc:
            lines += [f"> ⚠ {exc}", ""]
            mismatch_count += 1
            continue

        ref = TABLE_S1[(case_key, tau)]
        for key, exp_val in ref.items():
            act_val = actual.get(key)
            row, ok = _check_row(tau, key, exp_val, act_val)
            lines.append(row)
            if not ok:
                mismatch_count += 1

    lines.append("")
    return lines, mismatch_count


def main() -> None:
    print("Verifying Supplementary Table S1 (τ_rep sensitivity)…")
    print(f"  Sensitivity outputs: {OFAT_BASE}")
    print()

    all_lines: list[str] = [
        "# Supplementary Table S1 Verification",
        "",
        "Cross-check of `tab:tau-rep-sensitivity-metrics` (τ_rep sensitivity) against",
        "OFAT sweep outputs in `src/diagnostic_protocol/intermediate/sensitivity/`.",
        "",
        "Prerequisite: `python3 scripts/sensitivity/run_full_sensitivity_sweep.py`",
        "",
    ]
    total_mismatches = 0

    for label, key in [("Case 1", "case1"), ("Case 2", "case2"), ("RocksDB", "rocksdb")]:
        section_lines, n = _section(label, key)
        all_lines += section_lines
        total_mismatches += n

    # Summary
    all_lines += ["---", ""]
    if total_mismatches:
        all_lines.append(f"**{total_mismatches} MISMATCH(ES) detected.**")
    else:
        all_lines.append("**All checks passed.**")

    # Print to stdout
    for line in all_lines:
        print(line)

    if total_mismatches:
        sys.exit(1)


if __name__ == "__main__":
    main()
