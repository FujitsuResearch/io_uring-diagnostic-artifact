"""
step2/focus.py
--------------
Map from Step0 attention label to percentile focus tags used in candidate generation.

Attention label → percentile focus tag:
  "Median-only"   → ["median_focus"]
  "Tail-only"     → ["tail_focus"]
  "uniform"       → ["median_focus", "tail_focus"]  (step0/attention.py label)
  "Sign-flip"     → ["median_focus", "tail_focus"]  (both, with warning)
  "None"          → ["median_focus", "tail_focus"]  (fallback: broad)
"""

from __future__ import annotations

from typing import List, Tuple

_FOCUS_MAP = {
    "Median-only":  ["median_focus"],
    "Tail-only":    ["tail_focus"],
    "uniform":      ["median_focus", "tail_focus"],
    "Sign-flip":    ["median_focus", "tail_focus"],
    "None":         ["median_focus", "tail_focus"],
}


def compute_focus(attention_label: str) -> Tuple[List[str], List[str]]:
    """
    Map an attention label to a list of focus tags.

    Returns:
        (focus_tags, warnings)
    """
    tags = _FOCUS_MAP.get(attention_label, ["median_focus", "tail_focus"])
    warnings: List[str] = []
    if attention_label == "Sign-flip":
        warnings.append(
            "Sign-flip attention label: both median and tail focus included. "
            "Investigate percentile-dependent mechanism switching."
        )
    elif attention_label == "None":
        warnings.append(
            "No attention label (no admitted pairs). Defaulting to broad focus."
        )
    return tags, warnings
