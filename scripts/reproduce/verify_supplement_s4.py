"""
verify_supplement_s4.py
-----------------------
Verify the numerical values in Supplementary Table S4 (tab:supp_micro_step0_survey,
microbenchmark Step-0 survey, 12 conditions) against the artifact diagnostic
protocol output.

The script runs Step 0 only (no trace data required) across all 12 base-sweep
conditions in data/microbench/step0_base_sweep/ and compares |U₀|, Φ, ΔΦ, the
structural label, and M⁺ against the reference values listed in Table S4 of the
supplementary material.

Run from the artifact root directory:
    python3 scripts/reproduce/verify_supplement_s4.py

No prerequisites beyond the base-sweep data (data/microbench/step0_base_sweep/).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT  = Path(__file__).resolve().parent.parent.parent
STEP0_DIR  = REPO_ROOT / "data" / "microbench" / "step0_base_sweep"
DIAG_SCRIPT = REPO_ROOT / "src" / "diagnostic_protocol" / "run_diagnostic.py"

# ---------------------------------------------------------------------------
# Table S4 reference values  (supplementary tab:supp_micro_step0_survey)
# Keys: "op/bs_kb/batch"  (e.g. "read/4/1")
# Values:
#   u0        – number of admitted mode-pair/percentile observations
#   phi       – best structure score Φ  (None for mix/weak with |U₀|=0)
#   delta_phi – Φ margin ΔΦ            (None for mix/weak with |U₀|=0)
#   label     – "one" or "mix"
#   m_plus    – list of deviating modes (None for mix/weak)
#   polarity  – "slow" | "fast" | None
# Tolerances: Φ/ΔΦ within 0.002; |U₀| exact.
# ---------------------------------------------------------------------------
TABLE_S3: dict[str, dict[str, Any]] = {
    # ── read operations ────────────────────────────────────────────────────
    "read/4/1":   {"u0":  3, "phi": 1.000, "delta_phi": 1.000,
                   "label": "one", "m_plus": ["iopoll"],    "polarity": "fast"},
    "read/4/4":   {"u0":  0, "phi": None,  "delta_phi": None,
                   "label": "mix", "m_plus": None,          "polarity": None},
    "read/4/32":  {"u0":  6, "phi": 1.000, "delta_phi": 1.000,
                   "label": "one", "m_plus": ["interrupt"],  "polarity": "fast"},
    "read/128/1": {"u0":  5, "phi": 1.000, "delta_phi": 0.500,
                   "label": "one", "m_plus": ["iopoll"],    "polarity": "slow"},
    "read/128/4": {"u0": 15, "phi": 1.000, "delta_phi": 0.998,
                   "label": "one", "m_plus": ["iopoll"],    "polarity": "slow"},
    "read/128/32":{"u0":  0, "phi": None,  "delta_phi": None,
                   "label": "mix", "m_plus": None,          "polarity": None},
    # ── write operations ───────────────────────────────────────────────────
    "write/4/1":  {"u0":  8, "phi": 0.385, "delta_phi": 0.135,
                   "label": "one", "m_plus": ["iopoll"],    "polarity": "fast"},
    "write/4/4":  {"u0":  5, "phi": 0.455, "delta_phi": 0.000,
                   "label": "mix", "m_plus": None,          "polarity": None},
    "write/4/32": {"u0": 16, "phi": 0.750, "delta_phi": 0.660,
                   "label": "one", "m_plus": ["interrupt"], "polarity": "fast"},
    "write/128/1":{"u0":  3, "phi": 1.000, "delta_phi": 0.896,
                   "label": "one", "m_plus": ["iopoll"],    "polarity": "fast"},
    "write/128/4":{"u0": 12, "phi": 1.000, "delta_phi": 0.988,
                   "label": "one", "m_plus": ["iopoll"],    "polarity": "slow"},
    "write/128/32":{"u0": 0, "phi": None,  "delta_phi": None,
                    "label": "mix", "m_plus": None,         "polarity": None},
}


# ---------------------------------------------------------------------------
# Run step-0 for all conditions
# ---------------------------------------------------------------------------

def _run_step0(tmp_dir: str) -> list[dict]:
    """
    Invoke run_diagnostic.py --steps 0 for all base-sweep conditions and return
    the list of per-theta result dicts.
    """
    result = subprocess.run(
        [sys.executable, str(DIAG_SCRIPT),
         "--step0-dir", str(STEP0_DIR),
         "--steps", "0",
         "--output-dir", tmp_dir],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    if result.returncode != 0:
        print("ERROR: run_diagnostic.py failed:")
        print(result.stderr[-1000:] if result.stderr else "(no stderr)")
        sys.exit(1)
    out_json = Path(tmp_dir) / "diagnostic_results.json"
    if not out_json.exists():
        print(f"ERROR: {out_json} not produced.")
        sys.exit(1)
    return json.loads(out_json.read_text())


# ---------------------------------------------------------------------------
# Comparison helpers
# ---------------------------------------------------------------------------

_HDR = [
    "| Metric | Expected | Actual | Status |",
    "|--------|---------|--------|--------|",
]


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


def _check(metric: str, expected: Any, actual: Any,
           tol: float | None = None) -> tuple[str, bool]:
    if tol is None:
        ok = str(actual) == str(expected)
    else:
        try:
            ok = abs(float(actual) - float(expected)) <= tol
        except (TypeError, ValueError):
            ok = False
    status = "✓ OK" if ok else "✗ MISMATCH"
    return f"| {metric} | `{_fmt(expected)}` | `{_fmt(actual)}` | {status} |", ok


def _compare_condition(cond_key: str, ref: dict[str, Any],
                       item: dict) -> tuple[list[str], int]:
    """Return (markdown_rows, mismatch_count) for one condition."""
    s0  = item.get("step0", {})
    st  = s0.get("structure", {})
    u0  = s0.get("U0_size")
    phi = st.get("phi")
    dph = st.get("delta_phi")
    lbl = st.get("label", "")
    mpl = st.get("M_plus") or []
    pol = st.get("polarity")

    # Normalise label to "one" / "mix"
    lbl_norm = "one" if lbl.startswith("one") else "mix"

    rows: list[str] = []
    miss = 0

    row, ok = _check("|U₀|", ref["u0"], u0)
    rows.append(row); miss += not ok

    if ref["phi"] is not None:
        row, ok = _check("Φ", ref["phi"], phi, tol=0.002)
        rows.append(row); miss += not ok
        row, ok = _check("ΔΦ", ref["delta_phi"], dph, tol=0.002)
        rows.append(row); miss += not ok

    row, ok = _check("label", ref["label"], lbl_norm)
    rows.append(row); miss += not ok

    if ref["m_plus"] is not None:
        row, ok = _check("M⁺", sorted(ref["m_plus"]), sorted(mpl))
        rows.append(row); miss += not ok

    if ref["polarity"] is not None:
        # JSON stores "fast-dominant" / "slow-dominant"; normalise to "fast"/"slow"
        pol_norm = pol.split("-")[0] if pol else pol
        row, ok = _check("polarity", ref["polarity"], pol_norm)
        rows.append(row); miss += not ok

    return rows, miss


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    if not STEP0_DIR.exists():
        print(f"ERROR: step0 data directory not found: {STEP0_DIR}")
        sys.exit(1)

    print("Verifying Supplementary Table S4 (microbenchmark Step-0 survey)…")
    print(f"  Step-0 data: {STEP0_DIR}")
    print("  Running diagnostic Step 0 for all 12 conditions…")

    with tempfile.TemporaryDirectory(prefix="s3_verify_") as tmp:
        items = _run_step0(tmp)

    # Index results by "op/bs_kb/batch"
    computed: dict[str, dict] = {}
    for item in items:
        t = item.get("theta", {})
        key = f"{t.get('op')}/{t.get('bs_kb')}/{t.get('batch')}"
        computed[key] = item

    print(f"  {len(computed)} conditions computed.\n")

    all_lines: list[str] = [
        "# Supplementary Table S4 Verification",
        "",
        "Cross-check of `tab:supp_micro_step0_survey` (microbenchmark Step-0 survey)",
        "against artifact computation over `data/microbench/step0_base_sweep/`.",
        "",
    ]
    total_mismatches = 0

    case_labels = {
        "write/4/32":  " ← Case 2",
        "write/128/4": " ← Case 1",
    }

    for cond_key, ref in TABLE_S3.items():
        suffix = case_labels.get(cond_key, "")
        all_lines += [f"### `{cond_key}`{suffix}", ""] + _HDR

        if cond_key not in computed:
            all_lines += [f"> ⚠ Condition not found in computed output.", ""]
            total_mismatches += 1
            continue

        rows, miss = _compare_condition(cond_key, ref, computed[cond_key])
        all_lines += rows
        all_lines.append("")
        total_mismatches += miss

    all_lines += ["---", ""]
    if total_mismatches:
        all_lines.append(f"**{total_mismatches} MISMATCH(ES) detected.**")
    else:
        all_lines.append("**All checks passed.**")

    for line in all_lines:
        print(line)

    if total_mismatches:
        sys.exit(1)


if __name__ == "__main__":
    main()
