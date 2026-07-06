"""
Diagnostic Protocol Output Integrity checker.

Compares key outputs stored in analysis/*/diagnostic_results.json against the
verified reference values (VERIFIED_VALUES in scripts/reproduce/reference_values.py)
and writes a human-readable report to analysis/protocol_values_verified.md.

Run from the artifact root directory:
    python scripts/reproduce/verify_protocol.py

The diagnostic results must already exist (run diagnostic scripts first):
    bash scripts/reproduce/diagnostic.sh
    bash scripts/reproduce/diagnostic_rocksdb.sh
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT    = Path(__file__).resolve().parent.parent.parent
ANALYSIS_DIR = REPO_ROOT / "analysis"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


def _check(metric: str, expected: Any, actual: Any, tol: float | None = None) -> str:
    """Return a Markdown table row with ✓ OK / ✗ MISMATCH status."""
    if tol is None:
        ok = str(actual) == str(expected)
    else:
        try:
            ok = abs(float(actual) - float(expected)) <= tol
        except (TypeError, ValueError):
            ok = False
    status = "✓ OK" if ok else "✗ MISMATCH"
    return f"| {metric} | `{_fmt(expected)}` | `{_fmt(actual)}` | {status} |"


_HDR = [
    "| Metric | Expected | Actual | Status |",
    "|--------|---------|--------|--------|",
]


def _load_json(case_key: str) -> dict:
    path = ANALYSIS_DIR / case_key / "diagnostic_results.json"
    return json.loads(path.read_text())[0]


def _err(msg: str) -> list[str]:
    return [f"> ⚠ {msg}", ""]


def _cands_by_handle(entry: dict) -> dict[str, dict]:
    return {
        c["candidate"]["handle"]: c
        for c in entry["step3"]["candidate_results"]
        if "candidate" in c
    }


def _step3_rows(c: dict, vv: dict, keys: dict[str, str]) -> list[str]:
    summ = c.get("summary") or {}
    outc = c.get("outcome") or {}
    rp   = c.get("response_profile") or {}
    rows: list[str] = []
    for vv_key, label in keys.items():
        if vv_key not in vv:
            continue
        exp = vv[vv_key]
        if "delta_R" in vv_key and "bar" not in vv_key:
            act, tol = summ.get("delta_R"), 0.001
        elif "R_cov" in vv_key:
            act, tol = summ.get("R_cov"), 0.001
        elif "R_star" in vv_key:
            act, tol = summ.get("R_star"), 0.001
        elif "v_star" in vv_key:
            act, tol = outc.get("v_star"), None
        elif "verdict" in vv_key:
            act, tol = outc.get("label"), None
        elif "delta_bar_v" in vv_key:
            v_key = vv_key.split("_v")[-1]
            act, tol = (rp.get(v_key) or {}).get("delta_bar"), 0.1
        else:
            continue
        rows.append(_check(label, exp, act, tol))
    return rows


# ---------------------------------------------------------------------------
# Case 1
# ---------------------------------------------------------------------------

def _section_case1(vv: dict) -> list[str]:
    lines: list[str] = ["### Case 1", ""]
    try:
        e = _load_json("case1")
    except Exception as ex:
        return lines + _err(str(ex))

    s0  = e["step0"]["structure"]
    s1v = e["step1"]["validity"]

    lines += ["#### Step 0 — Reproducibility Gate", ""] + _HDR
    lines += [
        _check("Φ",                   vv["step0_phi"],       s0["phi"],       0.001),
        _check("ΔΦ",                  vv["step0_delta_phi"],  s0["delta_phi"],  0.001),
        _check("τ_Φ (calibrated)",    vv["step0_tau_phi"],    s0["tau_phi"],    0.02),
        _check("U0_size",             vv["step0_U0_size"],    e["step0"]["U0_size"]),
        _check("structure",           vv["step0_structure"],  s0["label"]),
        _check("attention",           vv["step0_attention"],
               e["step0"].get("theta_attention_label", "")),
    ]
    lines.append("")

    result = "Invalid" if s1v.get("is_invalid_on") else "Valid"
    lines += ["#### Step 1 — Preservation Check", ""] + _HDR
    lines += [
        _check("K_off",  vv["step1_K_off"],  s1v.get("K"),    0.001),
        _check("K_on",   vv["step1_K_on"],   s1v.get("K_on"), 0.001),
        _check("result", vv["step1_result"], result),
    ]
    lines.append("")

    c = _cands_by_handle(e).get("min_complete", {})
    lines += ["#### Step 3 — Intervention Response (`min_complete`)", ""] + _HDR
    lines += _step3_rows(c, vv, {
        "step3_delta_R":      "ΔR",
        "step3_R_cov":        "R_cov",
        "step3_v_star":       "v_star",
        "step3_verdict":      "verdict",
        "step3_delta_bar_v1": "Δ̄_c (v=1)",
        "step3_delta_bar_v4": "Δ̄_c (v=4)",
    })
    lines.append("")
    return lines


# ---------------------------------------------------------------------------
# Case 2
# ---------------------------------------------------------------------------

def _section_case2(vv: dict) -> list[str]:
    lines: list[str] = ["### Case 2", ""]
    try:
        e = _load_json("case2")
    except Exception as ex:
        return lines + _err(str(ex))

    s0  = e["step0"]["structure"]
    s1v = e["step1"]["validity"]
    s1s = e["step1"].get("support_structure", {})
    ls  = e["step1"].get("layer_support", {})

    lines += ["#### Step 0 — Reproducibility Gate", ""] + _HDR
    lines += [
        _check("Φ",                   vv["step0_phi"],       s0["phi"],       0.001),
        _check("ΔΦ",                  vv["step0_delta_phi"],  s0["delta_phi"],  0.001),
        _check("τ_Φ (calibrated)",    vv["step0_tau_phi"],    s0["tau_phi"],    0.02),
        _check("U0_size",             vv["step0_U0_size"],    e["step0"]["U0_size"]),
        _check("structure",           vv["step0_structure"],  s0["label"]),
        _check("attention",           vv["step0_attention"],
               e["step0"].get("theta_attention_label", "")),
    ]
    lines.append("")

    result = "Invalid" if s1v.get("is_invalid_on") else "Valid"
    lines += ["#### Step 1 — Preservation & Layer Support", ""] + _HDR
    lines += [
        _check("K_off",       vv["step1_K_off"],    s1v.get("K"),    0.001),
        _check("K_on",        vv["step1_K_on"],     s1v.get("K_on"), 0.001),
        _check("result",      vv["step1_result"],   result),
        _check("G_a (uring)", vv["step1_ga_uring"],
               ls.get("uring", {}).get("G_a", float("nan")), 0.0001),
        _check("G_a (block)", vv["step1_ga_block"],
               ls.get("block", {}).get("G_a", float("nan")), 0.0001),
        _check("G_a (nvme)",  vv["step1_ga_nvme"],
               ls.get("nvme",  {}).get("G_a", float("nan")), 0.0001),
        _check("ΔG (gap)",    vv["step1_gap"],
               s1s.get("gap", float("nan")), 0.0001),
    ]
    lines.append("")

    cands = _cands_by_handle(e)

    c_pl = cands.get("placement_relation", {})
    lines += ["#### Step 3 — Placement Intervention (`placement_relation`)", ""] + _HDR
    lines += _step3_rows(c_pl, vv, {
        "step3_placement_delta_R":       "ΔR",
        "step3_placement_R_cov":         "R_cov",
        "step3_placement_v_star":        "v_star",
        "step3_placement_verdict":       "verdict",
        "step3_placement_delta_bar_v1":  "Δ̄_c (v=1)",
        "step3_placement_delta_bar_v48": "Δ̄_c (v=48)",
    })
    lines.append("")

    c_mc = cands.get("min_complete", {})
    lines += ["#### Step 3 — min_complete Intervention", ""] + _HDR
    lines += _step3_rows(c_mc, vv, {
        "step3_mc_delta_R":  "ΔR",
        "step3_mc_v_star":   "v_star",
        "step3_mc_verdict":  "verdict",
    })
    lines.append("")
    return lines


# ---------------------------------------------------------------------------
# RocksDB
# ---------------------------------------------------------------------------

def _section_rocksdb(vv: dict) -> list[str]:
    lines: list[str] = ["### RocksDB", ""]
    try:
        e = _load_json("rocksdb")
    except Exception as ex:
        return lines + _err(str(ex))

    s0  = e["step0"]["structure"]
    s1v = e["step1"]["validity"]
    s1s = e["step1"].get("support_structure", {})
    ls  = e["step1"].get("layer_support", {})

    raw_mplus     = s0.get("M_plus") or []
    m_plus_actual = raw_mplus[0].replace("uring_", "") if raw_mplus else ""
    polarity_actual = (s0.get("polarity") or "").split("-")[0]

    lines += ["#### Step 0 — Condition Selection", ""] + _HDR
    lines += [
        _check("Φ",         vv["step0_phi"],       s0["phi"],       0.001),
        _check("ΔΦ",        vv["step0_delta_phi"],  s0["delta_phi"],  0.001),
        _check("U0_size",   vv["step0_U0_size"],    e["step0"]["U0_size"]),
        _check("structure", vv["step0_structure"],  s0["label"]),
        _check("M+",        vv["step0_m_plus"],     m_plus_actual),
        _check("polarity",  vv["step0_polarity"],   polarity_actual),
    ]
    lines.append("")

    lines += ["#### Step 1 — Validity & Layer Support", ""] + _HDR
    lines += [
        _check("K",                 vv["step1_K"],         s1v.get("K"),    0.001),
        _check("G_a (uring)",       vv["step1_ga_uring"],
               ls.get("uring", {}).get("G_a", float("nan")), 0.0001),
        _check("G_a (block)",       vv["step1_ga_block"],
               ls.get("block", {}).get("G_a", float("nan")), 0.0001),
        _check("G_a (nvme)",        vv["step1_ga_nvme"],
               ls.get("nvme",  {}).get("G_a", float("nan")), 0.0001),
        _check("support structure", vv["step1_structure"],
               s1s.get("label", "")),
    ]
    lines.append("")

    cands = _cands_by_handle(e)

    c_mc = cands.get("min_complete", {})
    lines += ["#### Step 3 — min_complete Intervention", ""] + _HDR
    lines += _step3_rows(c_mc, vv, {
        "step3_mc_delta_R":  "ΔR",
        "step3_mc_R_star":   "R_star",
        "step3_mc_verdict":  "verdict",
    })
    lines.append("")

    c_tr = cands.get("taskrun_policy", {})
    lines += ["#### Step 3 — taskrun_policy Intervention", ""] + _HDR
    lines += _step3_rows(c_tr, vv, {
        "step3_taskrun_delta_R":  "ΔR",
        "step3_taskrun_verdict":  "verdict",
    })
    lines.append("")

    aq = e["step1"].get("association_quality", {})
    if aq:
        lines += ["#### Step 1 — Trace Association Quality (Table S6, tab:supp_trace_assoc_quality)", ""] + _HDR
        for layer in ["uring", "block", "nvme"]:
            ld = aq.get("layers", {}).get(layer, {})
            mean_u = ld.get("mean_unmatched")
            max_u  = ld.get("max_unmatched")
            lines.append(_check(f"{layer} mean_unmatched",
                                vv.get(f"step1_aq_{layer}_mean"), mean_u, 1e-5))
            lines.append(_check(f"{layer} max_unmatched",
                                vv.get(f"step1_aq_{layer}_max"),  max_u,  1e-5))
        lines.append("")
    return lines


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_report(verified_values: dict) -> list[str]:
    """Return Markdown lines for the full protocol integrity report."""
    lines: list[str] = [
        "# Diagnostic Protocol Output Integrity",
        "",
        "Compares `analysis/*/diagnostic_results.json`"
        " against `VERIFIED_VALUES` in `scripts/reproduce/reference_values.py`.",
        "",
    ]
    lines += _section_case1(verified_values.get("case1", {}))
    lines += _section_case2(verified_values.get("case2", {}))
    lines += _section_rocksdb(verified_values.get("rocksdb", {}))
    return lines


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "reproduce"))
    from reference_values import VERIFIED_VALUES  # type: ignore[import]

    report_lines = build_report(VERIFIED_VALUES)
    text = "\n".join(report_lines) + "\n"

    out_path = ANALYSIS_DIR / "protocol_values_verified.md"
    out_path.write_text(text, encoding="utf-8")
    print(f"  [protocol check] {out_path}")

    # Also print to stdout so CI / terminal can see mismatches directly
    mismatches = [l for l in report_lines if "✗ MISMATCH" in l]
    if mismatches:
        print(f"\n  {len(mismatches)} MISMATCH(ES) detected:")
        for m in mismatches:
            print(f"    {m}")
        sys.exit(1)
    else:
        print("  All checks passed.")


if __name__ == "__main__":
    main()
