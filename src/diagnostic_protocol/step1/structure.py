"""
step1/structure.py
------------------
Classify the layer support structure based on G_a scores.

Labels:
  "Single-dominant"            — exactly one layer has G_a >= tau_G
                                  AND its G_a leads the second by >= tau_delta_G
  "Split-support"              — ≥2 layers have G_a >= tau_G
                                  (or top-2 gap < tau_delta_G with both >= tau_G)
  "Unresolved / layer-leaning" — some G_a > 0, top layer leads by gap >= tau_delta_G
                                  but G_(1) < tau_G; top layer returned as weak hint
  "Unresolved / weak-support"  — G_a scores do not satisfy stronger criteria;
                                  covers both diffuse nonzero and all-zero G_a cases
                                  when both preservation checks have passed
  "Invalid, trace-off non-preservation"          — trace-off preservation check failed
  "Invalid, trace-on non-preservation"           — trace-on e2e preservation check failed
  "Invalid, trace-off and trace-on non-preservation" — both checks failed
                                  (layer-support scores are not interpreted)

The function also returns:
  - dominant_layer  : str | None
  - top_layers      : {layer: G_a} sorted desc
  - gap             : G_a[rank1] - G_a[rank2]
"""

from __future__ import annotations

from typing import Dict, List


def classify_layer_support(
    G_c: Dict[str, float],
    tau_G: float,
    tau_delta_G: float,
    is_invalid_off: bool = False,
    is_invalid_on: bool = False,
) -> dict:
    """
    Classify the layer support structure.

    Parameters
    ----------
    G_c            : {layer: G_a_score} from step1/support.py
    tau_G          : minimum G_a score for a layer to be considered strong (default 0.5)
    tau_delta_G    : minimum gap between rank-1 and rank-2 for Single-dominant (default 0.2)
    is_invalid_off : trace-off preservation check failed
    is_invalid_on  : trace-on e2e preservation check failed

    Returns
    -------
    {
        "label":           str,
        "dominant_layer":  str | None,
        "top_layers":      [(layer, G_a), ...] sorted desc by G_a,
        "gap":             float,   # G_a[1st] - G_a[2nd]
        "warnings":        [str],
    }
    """
    warnings: List[str] = []

    sorted_layers = sorted(G_c.items(), key=lambda x: x[1], reverse=True)
    top_layers = [(l, v) for l, v in sorted_layers]

    if is_invalid_off or is_invalid_on:
        if is_invalid_off and is_invalid_on:
            inv_label = "Invalid, trace-off and trace-on non-preservation"
            inv_msg   = "Both trace-off and trace-on e2e preservation checks failed."
        elif is_invalid_off:
            inv_label = "Invalid, trace-off non-preservation"
            inv_msg   = "Trace-off preservation check failed (K^(1,off) > 1 - tau_rep)."
        else:
            inv_label = "Invalid, trace-on non-preservation"
            inv_msg   = "Trace-on e2e preservation check failed (K^(1,on) > 1 - tau_rep)."
        return {
            "label":          inv_label,
            "dominant_layer": None,
            "top_layers":     top_layers,
            "gap":            0.0,
            "tau_G":          tau_G,
            "tau_delta_G":    tau_delta_G,
            "warnings":       [f"Marked {inv_label} — {inv_msg} Layer-support scores are not interpreted."],
        }

    if not G_c:
        return {
            "label":          "Unresolved",
            "dominant_layer": None,
            "top_layers":     [],
            "gap":            0.0,
            "tau_G":          tau_G,
            "tau_delta_G":    tau_delta_G,
            "warnings":       ["No layer data available."],
        }

    g1 = sorted_layers[0][1] if sorted_layers else 0.0
    g2 = sorted_layers[1][1] if len(sorted_layers) > 1 else 0.0
    gap = g1 - g2

    strong_layers = [(l, v) for l, v in sorted_layers if v >= tau_G]

    if len(strong_layers) == 0:
        if g1 > 0.0 and gap >= tau_delta_G:
            label = "Unresolved / layer-leaning"
            dominant = sorted_layers[0][0]
            warnings.append(
                f"Layer-leaning: `{dominant}` leads (G_a={g1:.3f}) but is below "
                f"τ_G={tau_G}; gap={gap:.3f} >= τ_ΔG={tau_delta_G}. "
                "Used as weak prioritization hint in Step2."
            )
        else:
            label = "Unresolved / weak-support"
            dominant = None
            warnings.append(
                f"No layer exceeded τ_G={tau_G} and gap={gap:.3f} < "
                f"τ_ΔG={tau_delta_G}. "
                "Broad candidate set will be generated in Step2."
            )
    elif len(strong_layers) == 1:
        if gap >= tau_delta_G:
            label = "Single-dominant"
            dominant = strong_layers[0][0]
        else:
            # Only one layer above tau_G but gap too small
            label = "Split-support"
            dominant = None
            warnings.append(
                f"Single layer above τ_G but gap={gap:.3f} < τ_ΔG={tau_delta_G}. "
                "Classified as Split-support."
            )
    else:
        # ≥2 layers above tau_G
        if gap >= tau_delta_G:
            # Top layer clearly leads
            label = "Single-dominant"
            dominant = sorted_layers[0][0]
            warnings.append(
                f"Multiple layers above τ_G but top layer leads by gap={gap:.3f} "
                f">= τ_ΔG={tau_delta_G}. Classified as Single-dominant({dominant})."
            )
        else:
            label = "Split-support"
            dominant = None

    return {
        "label":          label,
        "dominant_layer": dominant,
        "top_layers":     top_layers,
        "gap":            gap,
        "tau_G":          tau_G,
        "tau_delta_G":    tau_delta_G,
        "warnings":       warnings,
    }
