#!/usr/bin/env python3
"""
verify_supplement_s5.py — Verify Supplementary Table S5 (RocksDB WAL Step-0 sweep)

Runs run_rocksdb.py --output-sweep-json to obtain the 36-condition all-theta
Step-0 results and compares them against the values tabulated in
sn-supplementary.tex (Table S5, tab:supp_rocksdb_step0).

Also verifies the average Φ over all 36 conditions stated in §5.4 prose.

Usage:
    python3 scripts/reproduce/verify_supplement_s5.py

Exits 0 if all checks pass, 1 otherwise.
"""

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

# ---------------------------------------------------------------------------
# Reference values from sn-supplementary.tex Table S5 (tab:supp_rocksdb_step0)
# Keys: "batch/uthr/sqp_kb"
# Values: (u0_size, phi, delta_phi, label_short, M_plus_list, polarity_short)
#
#   label_short:   "one" → one-vs-all,  "mix" → mixed/weak
#   polarity_short: "slow" → slow-dominant, "fast" → fast-dominant
#   M_plus_list:   sorted list of mode strings, None for mixed/weak rows
#                  where M_plus is not the primary check
#
# TeX source notation: slow/fast without "-dominant", one/mix abbreviation.
# Artifact JSON: "one-vs-all"/"mixed/weak" and "slow-dominant"/"fast-dominant".
# ---------------------------------------------------------------------------

TABLE_S2 = {
    # condition: (u0, phi, delta_phi, label, M_plus or None, polarity or None)
    "16/1/4":  (15, 0.3085, 0.0923, "one", ["uring_sqpoll"],          "slow"),
    "16/2/4":  (23, 0.1611, 0.0738, "one", ["uring_sqpoll"],          "slow"),
    "16/4/4":  (21, 0.2321, 0.0139, "mix", None,                      None),
    "16/8/4":  (28, 0.1108, 0.0324, "mix", None,                      None),
    "32/1/4":  (19, 0.2796, 0.1149, "one", ["uring_sqpoll"],          "slow"),
    "32/2/4":  (22, 0.3206, 0.2051, "one", ["uring_iopoll"],          "slow"),
    "32/4/4":  (20, 0.2462, 0.0000, "mix", None,                      None),
    "32/8/4":  (19, 0.1621, 0.0415, "mix", None,                      None),
    "64/1/4":  (21, 0.2800, 0.1108, "one", ["uring_iopoll"],          "slow"),
    "64/2/4":  (28, 0.0713, 0.0000, "mix", None,                      None),
    "64/4/4":  (18, 0.2945, 0.2251, "one", ["uring_iopoll"],          "slow"),
    "64/8/4":  (20, 0.3846, 0.1782, "one", ["uring_sqpoll_iopoll"],   "fast"),
    "16/1/16": (23, 0.2702, 0.0248, "mix", None,                      None),
    "16/2/16": (27, 0.1120, 0.0000, "mix", None,                      None),
    "16/4/16": (19, 0.1124, 0.0167, "mix", None,                      None),
    "16/8/16": (17, 0.4819, 0.2819, "one", ["uring_sqpoll_iopoll"],   "fast"),
    "32/1/16": (22, 0.2522, 0.1443, "one", ["uring_iopoll"],          "slow"),
    "32/2/16": (22, 0.1037, 0.0041, "mix", None,                      None),
    "32/4/16": (24, 0.3957, 0.3332, "one", ["uring_sqpoll_iopoll"],   "fast"),
    "32/8/16": (18, 0.1645, 0.1066, "one", ["uring_sqpoll_iopoll"],   "fast"),
    "64/1/16": (25, 0.3325, 0.0000, "mix", None,                      None),
    "64/2/16": (21, 0.3258, 0.0000, "mix", None,                      None),
    "64/4/16": (27, 0.1503, 0.1196, "one", ["uring_sqpoll"],          "slow"),
    "64/8/16": (23, 0.1262, 0.0000, "mix", None,                      None),
    "16/1/32": (22, 0.1802, 0.1179, "one", ["uring_iopoll"],          "slow"),
    "16/2/32": (20, 0.2727, 0.1849, "one", ["uring_iopoll"],          "slow"),
    "16/4/32": (23, 0.2428, 0.2063, "one", ["uring_sqpoll_iopoll"],   "fast"),
    "16/8/32": (23, 0.1488, 0.1314, "one", ["uring_sqpoll_iopoll"],   "fast"),
    "32/1/32": (24, 0.3339, 0.0000, "mix", None,                      None),
    "32/2/32": (25, 0.1040, 0.0000, "mix", None,                      None),
    "32/4/32": (24, 0.3581, 0.2863, "one", ["uring_sqpoll"],          "slow"),
    "32/8/32": (22, 0.2680, 0.0000, "mix", None,                      None),
    "64/1/32": (22, 0.2040, 0.0000, "mix", None,                      None),
    "64/2/32": (27, 0.0812, 0.0419, "mix", None,                      None),
    "64/4/32": (21, 0.1846, 0.0000, "mix", None,                      None),
    "64/8/32": (25, 0.1062, 0.0116, "mix", None,                      None),
}

# §5.4 prose: "average structure score over the RocksDB sweep is Φ = 0.2268"
MEAN_PHI_PAPER = 0.2268

PHI_TOL = 5e-4   # 4-decimal-place table → ±0.00005 rounding + numeric noise

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _label_short(label_full: str) -> str:
    """Convert artifact label to one/mix shorthand."""
    return "one" if label_full == "one-vs-all" else "mix"


def _polarity_short(pol_full: str) -> str | None:
    """Convert artifact polarity to slow/fast shorthand, or None."""
    if pol_full == "slow-dominant":
        return "slow"
    if pol_full == "fast-dominant":
        return "fast"
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    script_dir = Path(__file__).parent
    repo_root = script_dir.parent.parent
    run_rocksdb = repo_root / "src" / "diagnostic_protocol" / "run_rocksdb.py"

    if not run_rocksdb.exists():
        print(f"ERROR: cannot find {run_rocksdb}", file=sys.stderr)
        return 1

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        sweep_json = tf.name

    print(f"[verify_s5] Running run_rocksdb.py --output-sweep-json {sweep_json}")
    result = subprocess.run(
        [sys.executable, str(run_rocksdb), "--output-sweep-json", sweep_json],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print("ERROR: run_rocksdb.py failed:", file=sys.stderr)
        print(result.stderr[-2000:], file=sys.stderr)
        return 1

    data = json.loads(Path(sweep_json).read_text())
    conditions = {c["condition"]: c for c in data["conditions"]}
    mean_phi = data["mean_phi"]

    failures: list[str] = []
    passed = 0

    # ------------------------------------------------------------------
    # Check each of the 36 conditions
    # ------------------------------------------------------------------
    for cond_key, (ref_u0, ref_phi, ref_dphi, ref_lbl,
                    ref_mplus, ref_pol) in TABLE_S2.items():
        if cond_key not in conditions:
            failures.append(f"  MISSING condition {cond_key} in sweep output")
            continue

        c = conditions[cond_key]
        ok = True

        # u0_size (exact integer)
        if c["u0_size"] != ref_u0:
            failures.append(
                f"  {cond_key}: u0_size  got={c['u0_size']}  expected={ref_u0}"
            )
            ok = False

        # phi
        if abs(c["phi"] - ref_phi) > PHI_TOL:
            failures.append(
                f"  {cond_key}: phi      got={c['phi']:.4f}  expected={ref_phi:.4f}"
            )
            ok = False

        # delta_phi
        if abs(c["delta_phi"] - ref_dphi) > PHI_TOL:
            failures.append(
                f"  {cond_key}: delta_phi got={c['delta_phi']:.4f}  expected={ref_dphi:.4f}"
            )
            ok = False

        # label
        got_lbl = _label_short(c["label"])
        if got_lbl != ref_lbl:
            failures.append(
                f"  {cond_key}: label    got={c['label']}  expected={ref_lbl}"
            )
            ok = False

        # M_plus — only checked for one-vs-all rows
        if ref_mplus is not None and ref_lbl == "one":
            got_mplus = sorted(c["M_plus"])
            exp_mplus = sorted(ref_mplus)
            if got_mplus != exp_mplus:
                failures.append(
                    f"  {cond_key}: M_plus   got={got_mplus}  expected={exp_mplus}"
                )
                ok = False

        # polarity — only checked for one-vs-all rows
        if ref_pol is not None and ref_lbl == "one":
            got_pol = _polarity_short(c["polarity"])
            if got_pol != ref_pol:
                failures.append(
                    f"  {cond_key}: polarity got={c['polarity']}  expected={ref_pol}-dominant"
                )
                ok = False

        if ok:
            passed += 1

    # ------------------------------------------------------------------
    # Check mean Φ (§5.4 prose)
    # ------------------------------------------------------------------
    mean_phi_tol = 5e-5   # stated to 4 decimal places
    if abs(mean_phi - MEAN_PHI_PAPER) > mean_phi_tol:
        failures.append(
            f"  mean_phi: got={mean_phi:.6f}  expected≈{MEAN_PHI_PAPER:.4f}  "
            f"(tol={mean_phi_tol})"
        )
    else:
        passed += 1
        print(f"  [OK] mean_phi={mean_phi:.4f}  (expected {MEAN_PHI_PAPER})")

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------
    print(f"\n[verify_s5] {passed} checks passed, {len(failures)} failed "
          f"(total={passed + len(failures)})")

    if failures:
        print("\n[verify_s5] FAILURES:")
        for f in failures:
            print(f)
        return 1

    print("[verify_s5] All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
