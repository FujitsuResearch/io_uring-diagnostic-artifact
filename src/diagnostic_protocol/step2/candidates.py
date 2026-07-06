"""
step2/candidates.py
-------------------
Generate admissible Step2 candidate tuples by intersecting:
  - mechanism family scope  (from scope.py)
  - percentile focus tags   (from focus.py)
  - search layers           (from search_layer.py)

Candidate tuple (c_hyp + c_evd; Step-2 candidate mechanism scoring):
  c_hyp: family, target_modes (M_c+), reference_modes (M_c-), handle (h_c)
  c_evd: scope (inherited), layer, focus

The io_uring-specific intervention handle catalog (CANDIDATE_RULES) is defined
in step2/catalog.py.  Edit that file to add or remove candidate handles.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .catalog import CANDIDATE_RULES, AUX_FAMILIES, FAMILY_ORDER


def _candidate_class(family: str) -> str:
    """Return 'primary', 'cross_family_aux', or 'workload_aux' for a family name."""
    return AUX_FAMILIES.get(family, "primary")


def _rule_matches(rule: dict, family: str, focus: str, layer: str) -> bool:
    return (
        rule["family"] == family
        and rule["focus"] == focus
        and rule["layer"] == layer
    )

# ---------------------------------------------------------------------------
# Static rule table → see step2/catalog.py
# ---------------------------------------------------------------------------


def _rule_matches(rule: dict, family: str, focus: str, layer: str) -> bool:
    return (
        rule["family"] == family
        and rule["focus"] == focus
        and rule["layer"] == layer
    )


def generate_candidates(
    families: List[str],
    focus_tags: List[str],
    search_layers: List[str],
    target_modes: List[str],
    all_modes: Optional[List[str]] = None,
    theta_label: Optional[str] = None,
    shared_families: Optional[List[str]] = None,
) -> List[dict]:
    """
    Generate admissible candidate tuples from the Step2 inputs.

    Each candidate is unique at the intervention-equivalent core level
    (family, target_modes, reference_modes, handle) — paper §4.6:
      "different evidence tags do not generate multiple copies of the
       same intervention-equivalent candidate".

    Evidence annotations (focus, layer) that justified admission are
    collected into ``evidence_tags`` as a list attached to each candidate.
    ``focus_tags`` and ``search_layers`` are the unions of the corresponding
    evidence dimensions across all matched tags; they are used by Step 3 to
    construct P_c^focus (Appendix A.5).

    Parameters
    ----------
    families      : from scope.py
    focus_tags    : from focus.py
    search_layers : from search_layer.py
    target_modes  : M_c+ — affected modes (from scope.py effective_target)
    all_modes     : full mode list used to derive M_c- (reference modes);
                    defaults to the four standard io_uring modes when None
    theta_label   : optional human-readable theta description

    Returns
    -------
    List of candidate dicts (c = (f, M_c+, M_c-, h_c) with evidence annotations):
      {
        # c_hyp — intervention-equivalent core (paper §4.6)
        "family":          str,           # mechanism family (Appendix C alias)
        "target_modes":    [str],         # M_c+ affected modes
        "reference_modes": [str],         # M_c- reference modes
        "handle":          str,           # intervention handle h_c

        # c_evd — evidence annotations
        "evidence_tags":   [{"focus": str, "layer": str}],  # all matched (focus, layer) pairs
        "focus_tags":      [str],         # union of focus tags across evidence_tags
        "search_layers":   [str],         # union of layers across evidence_tags

        # metadata
        "explanation":     str,           # from first matched rule for this core
        "theta":           str | None,
      }
    """
    from ..data.schema import MODES as _DEFAULT_MODES
    _all = list(all_modes) if all_modes is not None else list(_DEFAULT_MODES)
    reference_modes = [m for m in _all if m not in target_modes]

    # Exclude shared families: families present in both the slow side (M_c+) and
    # all reference modes (M_c-).  Tuning such a family moves slow and reference
    # in the same direction and cannot explain the latency difference between them.
    # Aux pseudo-families (cross_family, workload_theta) are never excluded.
    _shared = set(shared_families) if shared_families else set()
    families_primary = [f for f in families if f not in _shared]

    # Aux pseudo-families are always appended so cross-family / workload-aux
    # handles are generated regardless of the scope-derived family list.
    families_with_aux = families_primary + [f for f in AUX_FAMILIES if f not in families_primary]

    # core_key → candidate dict (for dedup and accumulation)
    core_map: Dict[Tuple, dict] = {}

    for family in families_with_aux:
        for focus in focus_tags:
            for layer in search_layers:
                for rule in CANDIDATE_RULES:
                    if not _rule_matches(rule, family, focus, layer):
                        continue
                    core_key = (
                        rule["family"],
                        tuple(sorted(target_modes)),
                        tuple(sorted(reference_modes)),
                        rule["handle"],
                    )
                    if core_key not in core_map:
                        # Propagate actuated_modes when the rule specifies a proper
                        # subset of target_modes that the handle directly actuates.
                        _rule_actuated = rule.get("actuated_modes")
                        _act: Optional[List[str]] = None
                        if _rule_actuated:
                            _act_set = set(_rule_actuated) & set(target_modes)
                            if _act_set and _act_set < set(target_modes):
                                _act = sorted(_act_set)
                        core_map[core_key] = {
                            "family":           rule["family"],
                            "candidate_class":  _candidate_class(rule["family"]),
                            "target_modes":     list(target_modes),
                            "reference_modes":  reference_modes,
                            "handle":           rule["handle"],
                            "evidence_tags":    [],
                            "focus_tags":       [],
                            "search_layers":    [],
                            "explanation":      rule["explanation"],
                            "theta":            theta_label,
                            **({"actuated_modes": _act} if _act is not None else {}),
                        }
                    entry = core_map[core_key]
                    tag = {"focus": focus, "layer": layer}
                    if tag not in entry["evidence_tags"]:
                        entry["evidence_tags"].append(tag)
                    if focus not in entry["focus_tags"]:
                        entry["focus_tags"].append(focus)
                    if layer not in entry["search_layers"]:
                        entry["search_layers"].append(layer)

    candidates = list(core_map.values())
    candidates.sort(key=lambda c: FAMILY_ORDER.get(c["family"], 99))
    return candidates
