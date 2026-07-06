"""
step2/search_layer.py
---------------------
Map from Step1 layer support structure to a search-layer set for Step2.

"dominant_layer" from step1/structure.py → single search layer (focused)
"Split-support"              → top-2 layers (both)
"Unresolved / layer-leaning" → all layers, dominant layer listed first as weak hint
"Unresolved / weak-support"  → all layers (no prioritisation)
"Unresolved"                 → all layers (legacy fallback)
"Invalid"                    → all layers (with warning)
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from ..data.schema import LAYERS


def compute_search_layers(
    support_label: str,
    dominant_layer: Optional[str],
    top_layers: List[Tuple[str, float]],
    n_top: int = 2,
) -> Tuple[List[str], List[str]]:
    """
    Determine which layers to include in the Step2 candidate search.

    Parameters
    ----------
    support_label   : "Single-dominant" | "Split-support" | "Unresolved" | "Invalid"
    dominant_layer  : str | None (from step1/structure)
    top_layers      : [(layer, G_c), ...] sorted desc
    n_top           : how many top layers to include for Split-support (default 2)

    Returns
    -------
    (search_layers, warnings)
    """
    warnings: List[str] = []

    if support_label == "Single-dominant" and dominant_layer:
        return [dominant_layer], warnings

    elif support_label == "Split-support":
        layers = [l for l, _ in top_layers[:n_top]]
        if not layers:
            layers = list(LAYERS)
        warnings.append(
            f"Split-support: using top-{n_top} layers {layers} as search layers."
        )
        return layers, warnings

    elif support_label == "Unresolved / layer-leaning":
        leaning = dominant_layer if dominant_layer else (
            top_layers[0][0] if top_layers else None
        )
        layers = list(LAYERS)
        if leaning and leaning in layers:
            layers = [leaning] + [l for l in layers if l != leaning]
        warnings.append(
            f"Step1 → {support_label}: `{leaning}` leads but is below τ_G; "
            "used as weak prioritization hint. All layers retained as search layers."
        )
        return layers, warnings

    elif support_label in ("Unresolved", "Unresolved / weak-support") or support_label.startswith("Invalid"):
        warnings.append(
            f"Step1 → {support_label}: all layers used as search layers. "
            "Candidate set will be broad."
        )
        return list(LAYERS), warnings

    # Fallback
    return list(LAYERS), ["Unknown support label — defaulting to all layers."]
