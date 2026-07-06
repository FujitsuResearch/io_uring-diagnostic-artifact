#!/usr/bin/env python3
"""
generate_sensitivity_tables.py
--------------------------------
Read JSON outputs from run_full_sensitivity_sweep.py and produce:
  Table A  — OFAT main sensitivity table (key metrics + labels per case)
  Table B  — Label stability summary (✓/~/✗ per param per step-case)
  Table C  — 2D interaction tables (3 grids)

Output: src/diagnostic_protocol/intermediate/sensitivity/sensitivity_report.md

Usage (from workspace root):
  python scripts/sensitivity/generate_sensitivity_tables.py
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

ROOT      = Path(__file__).resolve().parent.parent.parent
SENS_BASE = ROOT / "src/diagnostic_protocol/intermediate/sensitivity"

# ---------------------------------------------------------------------------
# OFAT grid definition (must match run_full_sensitivity_sweep.py)
# ---------------------------------------------------------------------------
OFAT_PARAMS = [
    ("tau_rep",     [("0.5", "0.5"), ("0.6", "0.6*"), ("0.7", "0.7")]),
    ("tau_G",       [("0.3", "0.3"), ("0.5", "0.5*"), ("0.7", "0.7")]),
    ("tau_delta_G", [("0.1", "0.1"), ("0.2", "0.2*"), ("0.3", "0.3")]),
    ("tau_R",       [("0.05", "0.05"), ("0.10", "0.10*"), ("0.20", "0.20")]),
    ("tau_delta_R", [("0.08", "0.08"), ("0.15", "0.15*"), ("0.25", "0.25")]),
    ("tau_cov",     [("0.15", "0.15"), ("0.30", "0.30*"), ("0.45", "0.45")]),
    ("omega_p",     [("uniform", "uniform"), ("default", "default*"), ("tail-heavy", "tail-heavy")]),
]

INTERACTION_GRIDS = [
    ("tau_G_x_tau_delta_G",
     ("tau_G",       ["0.3", "0.5", "0.7"]),
     ("tau_delta_G", ["0.1", "0.2", "0.3"])),
    ("tau_R_x_tau_cov",
     ("tau_R",   ["0.05", "0.10", "0.20"]),
     ("tau_cov", ["0.15", "0.30", "0.45"])),
    ("tau_rep_x_tau_R",
     ("tau_rep", ["0.5", "0.6", "0.7"]),
     ("tau_R",   ["0.05", "0.10", "0.20"])),
]

# Paper-friendly parameter names
PARAM_LABELS = {
    "tau_rep":     r"$\tau_{\mathrm{rep}}$",
    "tau_G":       r"$\tau_G$",
    "tau_delta_G": r"$\tau_{\Delta G}$",
    "tau_R":       r"$\tau_R$",
    "tau_delta_R": r"$\tau_{\Delta R}$",
    "tau_cov":     r"$\tau_{\mathrm{cov}}$",
    "omega_p":     r"$\omega_p$ profile",
}

# Default value tags (the middle entry in each OFAT row)
DEFAULTS = {
    "tau_rep": "0.6",
    "tau_G": "0.5",
    "tau_delta_G": "0.2",
    "tau_R": "0.10",
    "tau_delta_R": "0.15",
    "tau_cov": "0.30",
    "omega_p": "default",
}

# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def _load_json(path: Path) -> Any:
    if not path.exists():
        return None
    with open(path) as f:
        return json.load(f)


def load_base(ofat_dir: Path) -> dict | None:
    """Load diagnostic_results.json for a base-case sweep point."""
    p = ofat_dir / "diagnostic_results.json"
    data = _load_json(p)
    if not data or not isinstance(data, list):
        return None
    item = data[0]
    s0 = item.get("step0", {})
    s1 = item.get("step1", {})
    s3 = item.get("step3", {})

    struct   = s0.get("structure", {})
    validity = s1.get("validity", {})
    support  = s1.get("support_structure", {})

    step3 = {}
    for cr in s3.get("candidate_results", []):
        handle = cr.get("handle", "")
        summ   = cr.get("summary") or {}
        step3[handle] = {
            "label":   cr.get("outcome", {}).get("label", "—"),
            "R_star":  summ.get("R_star"),
            "delta_R": summ.get("delta_R"),
            "R_cov":   summ.get("R_cov"),
        }
    return {
        "u0_size":        s0.get("U0_size"),
        "struct_label":   struct.get("label", "—"),
        "polarity":       struct.get("polarity", "—"),
        "K_off":          validity.get("K"),
        "K_on":           validity.get("K_on"),
        "is_invalid_off": validity.get("is_invalid_off"),
        "is_invalid_on":  validity.get("is_invalid_on"),
        "layer_label":    support.get("label", "—"),
        "step3":          step3,
    }


def load_rocksdb(json_path: Path) -> dict | None:
    """Load RocksDB summary.json."""
    data = _load_json(json_path)
    if not data:
        return None
    s1 = data.get("step1", {})
    s3 = data.get("step3", {})
    return {
        "u0_size":        data.get("step0", {}).get("u0_size"),
        "struct_label":   data.get("step0", {}).get("structure", "—"),
        "K_off":          s1.get("K_off"),
        "K_on":           s1.get("K_on"),
        "is_invalid_off": s1.get("is_invalid_off"),
        "is_invalid_on":  s1.get("is_invalid_on"),
        "layer_label":    s1.get("layer_label", "—"),
        "step3": {
            "min_complete":   s3.get("min_complete", {}),
            "taskrun_policy": s3.get("taskrun_policy", {}),
        },
    }


def _fmt_f(v, fmt=".3f") -> str:
    if v is None:
        return "—"
    try:
        return format(float(v), fmt)
    except (TypeError, ValueError):
        return str(v)


def _validity_str(m: dict | None, case: str) -> str:
    """Return 'Valid/Invalid (K_off=X, K_on=Y)' string."""
    if m is None:
        return "missing"
    inv = m.get("is_invalid_off") or m.get("is_invalid_on")
    label = "Invalid" if inv else "Valid"
    k_off = _fmt_f(m.get("K_off"))
    k_on  = _fmt_f(m.get("K_on"))
    if case == "case1":
        # Case1: only K_on is diagnostic (K_off near 0)
        return f"{label} (K_on={k_on})"
    return f"{label} (K_off={k_off}, K_on={k_on})"


def _step3_str(step3: dict, handle: str) -> str:
    r = step3.get(handle)
    if r is None:
        return "—"
    label  = r.get("label", "—")
    r_star = r.get("R_star")
    if label in ("Skipped", "—"):
        return label
    return f"{label} (R*={_fmt_f(r_star, '.4f')})"


# ---------------------------------------------------------------------------
# Data loading helpers
# ---------------------------------------------------------------------------

def load_ofat_data() -> dict[str, dict[str, dict[str, dict | None]]]:
    """Return {param: {val_tag: {case: metrics}}}."""
    result = {}
    for param_name, values in OFAT_PARAMS:
        result[param_name] = {}
        for val_tag, _ in values:
            tag_dir = SENS_BASE / "ofat" / param_name / val_tag
            result[param_name][val_tag] = {
                "case1":   load_base(tag_dir / "case1"),
                "case2":   load_base(tag_dir / "case2"),
                "rocksdb": load_rocksdb(tag_dir / "rocksdb" / "summary.json"),
            }
    return result


def load_interaction_data() -> dict[str, dict[str, dict[str, dict | None]]]:
    """Return {grid_name: {cell_tag: {case: metrics}}}."""
    result = {}
    for grid_name, (nameA, valsA), (nameB, valsB) in INTERACTION_GRIDS:
        result[grid_name] = {}
        for va in valsA:
            for vb in valsB:
                cell_tag = f"{nameA}{va}_{nameB}{vb}"
                tag_dir  = SENS_BASE / "interaction" / grid_name / cell_tag
                result[grid_name][cell_tag] = {
                    "case1":   load_base(tag_dir / "case1"),
                    "case2":   load_base(tag_dir / "case2"),
                    "rocksdb": load_rocksdb(tag_dir / "rocksdb" / "summary.json"),
                }
    return result


# ---------------------------------------------------------------------------
# Table A: OFAT main sensitivity table
# ---------------------------------------------------------------------------

def _missing(m: dict | None) -> bool:
    return m is None


def build_table_a_markdown(ofat: dict) -> str:
    lines = ["# Table A: OFAT Main Sensitivity Table\n"]
    lines.append(
        "| Param | Value | "
        "Case1: Step1 validity | Case1: Step3 min_complete | "
        "Case2: Step1 validity | Case2: Step3 placement_relation | "
        "RocksDB: Step1 validity | RocksDB: Step3 min_complete | RocksDB: Step3 taskrun_policy |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|")

    for param_name, values in OFAT_PARAMS:
        for val_tag, disp_tag in values:
            d = ofat[param_name][val_tag]
            c1, c2, rb = d["case1"], d["case2"], d["rocksdb"]
            row = [
                PARAM_LABELS.get(param_name, param_name),
                disp_tag,
                _validity_str(c1, "case1") if not _missing(c1) else "missing",
                _step3_str(c1["step3"] if c1 else {}, "min_complete"),
                _validity_str(c2, "case2") if not _missing(c2) else "missing",
                _step3_str(c2["step3"] if c2 else {}, "placement_relation"),
                _validity_str(rb, "rocksdb") if not _missing(rb) else "missing",
                _step3_str(rb["step3"] if rb else {}, "min_complete"),
                _step3_str(rb["step3"] if rb else {}, "taskrun_policy"),
            ]
            lines.append("| " + " | ".join(row) + " |")

    return "\n".join(lines)

# ---------------------------------------------------------------------------
# Table B: Label stability summary
# ---------------------------------------------------------------------------

STABILITY_COLS = [
    ("case1", "Step1",      lambda m: m and (m.get("is_invalid_off") or m.get("is_invalid_on")),
                             "Case 1 Step 1 validity"),
    ("case1", "Step3 mc",   lambda m: m and m.get("step3", {}).get("min_complete", {}).get("label"),
                             "Case 1 Step 3 mc"),
    ("case2", "Step1",      lambda m: m and (m.get("is_invalid_off") or m.get("is_invalid_on")),
                             "Case 2 Step 1 validity"),
    ("case2", "Step3 pr",   lambda m: m and m.get("step3", {}).get("placement_relation", {}).get("label"),
                             "Case 2 Step 3 pr"),
    ("rocksdb", "Step1",    lambda m: m and (m.get("is_invalid_off") or m.get("is_invalid_on")),
                             "RocksDB Step 1"),
    ("rocksdb", "Step3 mc", lambda m: m and m.get("step3", {}).get("min_complete", {}).get("label"),
                             "RocksDB Step 3 mc"),
    ("rocksdb", "Step3 tp", lambda m: m and m.get("step3", {}).get("taskrun_policy", {}).get("label"),
                             "RocksDB Step 3 tp"),
]


def _stability_mark(default_val: Any, low_val: Any, high_val: Any) -> str:
    """
    ✓  — label identical across all three values
    ~  — label unchanged but default_val differs from low/high (numeric shift only)
    ✗  — label changes (different string values)
    ?  — data missing
    """
    if low_val is None or high_val is None or default_val is None:
        return "?"
    if low_val == default_val == high_val:
        return "✓"
    # For booleans (is_invalid flags): any change → ✗
    if isinstance(default_val, bool) or isinstance(low_val, bool):
        return "✗" if (low_val != default_val or high_val != default_val) else "✓"
    # For strings (labels): any change → ✗
    if isinstance(default_val, str):
        return "✗" if (low_val != default_val or high_val != default_val) else "✓"
    # Numeric: always "~" if not identical (but we don't reach here from label extraction)
    return "~"


def build_table_b(ofat: dict) -> str:
    """Return Markdown Table B (label stability summary)."""
    col_headers = [c[3] for c in STABILITY_COLS]

    # Header
    md_lines = [
        "# Table B: Label Stability Summary\n",
        "✓ = label stable across all 3 values  |  ✗ = label changes  |  ? = data missing\n",
        "| Parameter | " + " | ".join(col_headers) + " |",
        "|" + "---|" * (len(col_headers) + 1),
    ]

    for param_name, values in OFAT_PARAMS:
        val_tags = [vt for vt, _ in values]
        default_tag = DEFAULTS[param_name]

        marks = []
        for case_key, _step_label, extractor, _col_label in STABILITY_COLS:
            low_m    = ofat[param_name][val_tags[0]].get(case_key)
            default_m = ofat[param_name][default_tag].get(case_key)
            high_m   = ofat[param_name][val_tags[2]].get(case_key)

            low_v  = extractor(low_m)
            def_v  = extractor(default_m)
            high_v = extractor(high_m)
            marks.append(_stability_mark(def_v, low_v, high_v))

        pname = PARAM_LABELS.get(param_name, param_name)
        md_lines.append("| " + pname + " | " + " | ".join(marks) + " |")

    return "\n".join(md_lines)


# ---------------------------------------------------------------------------
# Table C: 2D interaction tables
# ---------------------------------------------------------------------------

def build_table_c(interaction: dict) -> str:
    """Return Markdown Table C (2D interaction grids)."""
    md_blocks = ["# Table C: 2D Interaction Tables\n"]

    for grid_name, (nameA, valsA), (nameB, valsB) in INTERACTION_GRIDS:
        grid_data = interaction.get(grid_name, {})
        labelA = PARAM_LABELS.get(nameA, nameA)
        labelB = PARAM_LABELS.get(nameB, nameB)

        # --- Markdown ---
        md_blocks.append(f"\n## {grid_name.replace('_', ' ')}\n")
        md_blocks.append(
            f"Rows: {labelA} ∈ {{{', '.join(valsA)}}}  |  "
            f"Cols: {labelB} ∈ {{{', '.join(valsB)}}}\n"
        )

        for case, handle in [("case1", "min_complete"), ("case2", "placement_relation"),
                              ("rocksdb", "min_complete")]:
            md_blocks.append(f"\n### {case} — {handle}\n")
            header = f"| {labelA} \\ {labelB} | " + " | ".join(valsB) + " |"
            md_blocks.append(header)
            md_blocks.append("|" + "---|" * (len(valsB) + 1))
            for va in valsA:
                row_cells = [va]
                for vb in valsB:
                    cell_tag = f"{nameA}{va}_{nameB}{vb}"
                    m = grid_data.get(cell_tag, {}).get(case)
                    row_cells.append(_step3_str(m["step3"] if m else {}, handle))
                md_blocks.append("| " + " | ".join(row_cells) + " |")

    return "\n".join(md_blocks)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    print("Loading OFAT data...")
    ofat = load_ofat_data()

    missing_ofat = sum(
        1 for p, vals in OFAT_PARAMS
        for vt, _ in vals
        for case in ("case1", "case2", "rocksdb")
        if ofat[p][vt][case] is None
    )
    if missing_ofat:
        print(f"  WARNING: {missing_ofat} OFAT data points are missing (run sweep first).")

    print("Loading interaction data...")
    interaction = load_interaction_data()

    missing_int = sum(
        1 for gn, (nA, vA), (nB, vB) in INTERACTION_GRIDS
        for va in vA
        for vb in vB
        for case in ("case1", "case2", "rocksdb")
        if interaction[gn].get(f"{nA}{va}_{nB}{vb}", {}).get(case) is None
    )
    if missing_int:
        print(f"  WARNING: {missing_int} interaction data points are missing.")

    print("Building tables...")
    ta_md = build_table_a_markdown(ofat)
    tb_md = build_table_b(ofat)
    tc_md = build_table_c(interaction)

    out_md = SENS_BASE / "sensitivity_report.md"
    SENS_BASE.mkdir(parents=True, exist_ok=True)
    with open(out_md, "w") as f:
        f.write("# Sensitivity Analysis Report\n\n")
        f.write(ta_md + "\n\n")
        f.write("---\n\n" + tb_md + "\n\n")
        f.write("---\n\n" + tc_md + "\n")

    print(f"Written: {out_md}")


if __name__ == "__main__":
    main()
