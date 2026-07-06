"""
report/json_export.py
---------------------
Export full diagnostic results as structured JSON and a flat
candidate CSV for further analysis.

JSON schema per theta:
  {
    "theta": {op, bs_kb, batch, uthr, sqp},
    "step0": {
      "U0": [[ma, mb, pct], ...],
      "repro_stats": {...},
      "structure": {...},
      "attention": {...},
      "theta_attention_label": str,
    },
    "step1": {     (optional)
      "validity": {...},
      "layer_support": {...},
      "support_structure": {...},
    },
    "step2": {     (optional)
      "scope": {...},
      "focus_tags": [...],
      "search_layers": [...],
      "candidates": [...],
    },
  }
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List, Optional

from ..data.schema import ConditionKey


def _theta_to_dict(theta: ConditionKey) -> dict:
    return {
        "op":     theta.op,
        "bs_kb":  theta.bs_kb,
        "batch":  theta.batch,
        "uthr":   theta.uthr,
        "sqp":    theta.sqp,
    }


def _make_json_safe(obj: Any) -> Any:
    """Recursively convert objects to JSON-serializable types."""
    if isinstance(obj, dict):
        return {
            (str(k) if not isinstance(k, str) else k): _make_json_safe(v)
            for k, v in obj.items()
        }
    elif isinstance(obj, (list, tuple)):
        return [_make_json_safe(x) for x in obj]
    elif isinstance(obj, set):
        return sorted(_make_json_safe(x) for x in obj)
    elif isinstance(obj, float):
        return round(obj, 6)
    elif isinstance(obj, (int, str, bool)) or obj is None:
        return obj
    else:
        return str(obj)


def build_theta_json(
    theta: ConditionKey,
    step0_data: dict,
    step1_data: Optional[dict] = None,
    step2_data: Optional[dict] = None,
    step3_data: Optional[dict] = None,
) -> dict:
    """
    Build a JSON-serializable dict for one theta result.
    """
    u0_list = sorted([list(t) for t in step0_data["u0"]])

    # Serialize repro_stats keys (tuples → strings)
    repro_serial = {
        f"{ma},{mb}": v
        for (ma, mb), v in step0_data["repro_stats"].items()
    }

    out: dict = {
        "theta": _theta_to_dict(theta),
        "step0": {
            "U0":                    u0_list,
            "U0_size":               len(u0_list),
            "repro_stats":           repro_serial,
            "structure":             step0_data.get("structure_result", {}),
            "attention":             {
                f"{ma},{mb}": v
                for (ma, mb), v in step0_data.get("attention_result", {}).items()
            },
            "theta_attention_label": step0_data.get("theta_attention_label", "None"),
            "tau_policy_used":       step0_data.get("tau_policy_used", "fixed"),
            "tau_meta":              step0_data.get("tau_meta", {}),
        },
    }

    if step1_data:
        validity = dict(step1_data["validity_result"])
        # U0 is a set — convert to sorted list
        u_eff = validity.pop("U0", set())
        validity["U0"] = sorted([list(t) for t in u_eff])

        step1_block: dict = {
            "validity":           validity,
            "layer_support":      step1_data.get("layer_support", {}),
            "support_structure":  step1_data.get("support_structure", {}),
        }
        # Association quality: include summary fields only (exclude per_dir list
        # to keep JSON compact; per_dir is available at runtime via the Python API)
        aq = step1_data.get("association_quality")
        if aq is not None:
            aq_summary: dict = {"n_dirs_scanned": aq.get("n_dirs_scanned", 0), "layers": {}}
            for layer, ldata in aq.get("layers", {}).items():
                aq_summary["layers"][layer] = {
                    "n_dirs":         ldata.get("n_dirs", 0),
                    "mean_unmatched": ldata.get("mean_unmatched"),
                    "max_unmatched":  ldata.get("max_unmatched"),
                    "total_dropped":  ldata.get("total_dropped", 0),
                    "n_dropped_dirs": ldata.get("n_dropped_dirs", 0),
                }
            step1_block["association_quality"] = aq_summary
        out["step1"] = step1_block

    if step2_data:
        out["step2"] = {
            "scope":                step2_data.get("scope_result", {}),
            "focus_tags":           step2_data.get("focus_tags", []),
            "search_layers":        step2_data.get("search_layers", []),
            "candidates":           step2_data.get("candidates", []),
            "focus_warnings":       step2_data.get("focus_warnings", []),
            "search_layer_warnings": step2_data.get("search_layer_warnings", []),
        }

    if step3_data:
        # Serialise candidate_results: T_c tuples contain nested lists → already list-safe
        out["step3"] = {
            "candidate_results": step3_data.get("candidate_results", []),
        }

    return _make_json_safe(out)


def export_json(
    theta_results: List[dict],
    indent: int = 2,
) -> str:
    """Serialise a list of per-theta result dicts to JSON string."""
    return json.dumps(theta_results, indent=indent, ensure_ascii=False)


def export_candidate_csv(theta_results: List[dict]) -> str:
    """
    Produce a flat CSV of all Step2 candidates across all thetas.

    Each row is one intervention-equivalent candidate c = (f, M_c+, M_c-, h_c)
    per paper §4.6 — evidence annotations are summarised as tag counts and
    pipe-separated union fields rather than expanded into separate rows.

    Columns:
      theta_op, theta_bs_kb, theta_batch, theta_uthr, theta_sqp
      candidate_class, family, target_modes (M_c+), reference_modes (M_c-), handle
      focus_tags, search_layers, evidence_count, explanation
    """
    rows: List[dict] = []
    for tr in theta_results:
        theta = tr.get("theta", {})
        candidates = tr.get("step2", {}).get("candidates", [])
        for c in candidates:
            rows.append({
                "theta_op":         theta.get("op", ""),
                "theta_bs_kb":      theta.get("bs_kb", ""),
                "theta_batch":      theta.get("batch", ""),
                "theta_uthr":       theta.get("uthr", ""),
                "theta_sqp":        theta.get("sqp", ""),
                # c_hyp — intervention-equivalent core
                "candidate_class":  c.get("candidate_class", "primary"),
                "family":           c.get("family", ""),
                "target_modes":     "|".join(c.get("target_modes", [])),
                "reference_modes":  "|".join(c.get("reference_modes", [])),
                "handle":           c.get("handle", ""),
                # c_evd summary
                "focus_tags":       "|".join(c.get("focus_tags", [])),
                "search_layers":    "|".join(c.get("search_layers", [])),
                "evidence_count":   len(c.get("evidence_tags", [])),
                "explanation":      c.get("explanation", "").replace("\n", " "),
            })

    if not rows:
        return (
            "theta_op,theta_bs_kb,theta_batch,theta_uthr,theta_sqp,"
            "candidate_class,family,target_modes,reference_modes,handle,"
            "focus_tags,search_layers,evidence_count,explanation\n"
        )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def export_step0_summary_csv(theta_results: List[dict]) -> str:
    """
    Produce a flat CSV summarising Step0 results for every theta.

    Columns:
      theta_op, theta_bs_kb, theta_batch, theta_uthr, theta_sqp,
      u0_size, structure_label, polarity, theta_attention_label,
      tau_policy_used, any_low_confidence, step1_eligible
    """
    rows: List[dict] = []
    for tr in theta_results:
        theta = tr.get("theta", {})
        s0 = tr.get("step0", {})
        structure = s0.get("structure", {})
        tau_meta = s0.get("tau_meta", {})

        any_low_conf = any(
            v.get("low_confidence_flag", False)
            for v in tau_meta.values()
        ) if tau_meta else False

        # step1_eligible: U0 non-empty and structure is not mixed-weak
        u0_size = s0.get("U0_size", 0)
        struct_label = structure.get("label", "")
        step1_eligible = u0_size > 0 and struct_label != "mixed-weak"

        rows.append({
            "theta_op":               theta.get("op", ""),
            "theta_bs_kb":            theta.get("bs_kb", ""),
            "theta_batch":            theta.get("batch", ""),
            "theta_uthr":             theta.get("uthr", ""),
            "theta_sqp":              theta.get("sqp", ""),
            "u0_size":                u0_size,
            "structure_label":        struct_label,
            "polarity":               structure.get("polarity", ""),
            "theta_attention_label":  s0.get("theta_attention_label", ""),
            "tau_policy_used":        s0.get("tau_policy_used", "fixed"),
            "any_low_confidence":     any_low_conf,
            "step1_eligible":         step1_eligible,
        })

    if not rows:
        return ",".join([
            "theta_op", "theta_bs_kb", "theta_batch", "theta_uthr", "theta_sqp",
            "u0_size", "structure_label", "polarity", "theta_attention_label",
            "tau_policy_used", "any_low_confidence", "step1_eligible",
        ]) + "\n"

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def export_step0_compare_csv(theta_results: List[dict]) -> str:
    """
    Produce a comparison CSV for tau_policy=compare runs.

    Columns:
      theta_op, theta_bs_kb, theta_batch, theta_uthr, theta_sqp,
      u0_size_fixed, u0_size_aware, newly_admitted, dropped,
      structure_fixed, structure_aware, any_low_confidence
    """
    rows: List[dict] = []
    for tr in theta_results:
        theta = tr.get("theta", {})
        s0 = tr.get("step0", {})
        compare = s0.get("compare")
        if compare is None:
            continue  # not a compare run
        tau_meta = s0.get("tau_meta", {})
        any_low_conf = any(
            v.get("low_confidence_flag", False)
            for v in tau_meta.values()
        ) if tau_meta else False

        rows.append({
            "theta_op":          theta.get("op", ""),
            "theta_bs_kb":       theta.get("bs_kb", ""),
            "theta_batch":       theta.get("batch", ""),
            "theta_uthr":        theta.get("uthr", ""),
            "theta_sqp":         theta.get("sqp", ""),
            "u0_size_fixed":     compare.get("fixed", {}).get("u0_size", 0),
            "u0_size_aware":     compare.get("uncertainty_aware", {}).get("u0_size", 0),
            "n_newly_admitted":  len(compare.get("newly_admitted", [])),
            "n_dropped":         len(compare.get("dropped", [])),
            "structure_fixed":   compare.get("fixed", {}).get("structure_label", ""),
            "structure_aware":   compare.get("uncertainty_aware", {}).get("structure_label", ""),
            "any_low_confidence": any_low_conf,
        })

    if not rows:
        return ",".join([
            "theta_op", "theta_bs_kb", "theta_batch", "theta_uthr", "theta_sqp",
            "u0_size_fixed", "u0_size_aware", "n_newly_admitted", "n_dropped",
            "structure_fixed", "structure_aware", "any_low_confidence",
        ]) + "\n"

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()
