"""
step2/scope.py
--------------
Map from the Step0 mode-structure result to a set of mechanism family scopes.

Each io_uring I/O mode involves different kernel mechanisms:
  interrupt     — submission via SQ ring, completion via IRQ/interrupt handler
  sqpoll        — kernel thread polls SQ ring; completion still via IRQ
  iopoll        — submission via SQ ring, completion via polling (no IRQ)
  sqpoll_iopoll — kernel thread polls SQ + polls for completion

Mechanism family tags produced here (aliases from paper Appendix C / §4.6):
  "user_space_submission"    — S1: user-space SQ submission (interrupt, iopoll)
  "sqpoll_submission"        — S2: SQPOLL-thread submission (sqpoll, sqpoll+iopoll)
  "irq_completion"           — C1: IRQ-driven completion (interrupt, sqpoll)
  "iopoll_completion"        — C2a: syscall-context polling completion (iopoll)
  "sqpoll_iopoll_completion" — C2b: SQPOLL-context polling completion (sqpoll+iopoll)

The scope is computed from:
  - M_plus (the best deviating subset from Step 0 Φ-maximisation; may be the
    slow side or the fast side depending on polarity)
  - the mode-structure label ("one-vs-all", "subset-dominant", "mixed/weak")
  - polarity ("slow-dominant" → M_plus is the slow side;
              "fast-dominant" → M_plus is the fast side, complement is slow)
  - all_modes (observed mode set from U0; used to bound the complement for
    fast-dominant polarity)

Per paper §4.6, M_c^+ in each candidate always corresponds to the side whose
latency is to be reduced (i.e., the slow/high-latency side).  compute_scope()
ensures target_modes == slow side regardless of polarity.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set

# Static mode-to-mechanism mapping (paper §4.6 S/C realization taxonomy,
# Appendix C family aliases)
MODE_MECHANISMS: Dict[str, List[str]] = {
    "interrupt":     ["user_space_submission", "irq_completion"],
    "sqpoll":        ["sqpoll_submission",      "irq_completion"],
    "iopoll":        ["user_space_submission",  "iopoll_completion"],
    "sqpoll_iopoll": ["sqpoll_submission",      "sqpoll_iopoll_completion"],
    # Note: sqpoll_iopoll does NOT list iopoll_completion here.
    # In sqpoll_iopoll, completion harvesting is driven by the SQPOLL kernel
    # thread rather than the user thread; this interaction is fully captured by
    # the sqpoll_iopoll_completion family.  Including iopoll_completion would
    # incorrectly classify it as shared with pure iopoll and prevent it from
    # becoming a primary candidate when comparing iopoll vs sqpoll_iopoll.
}

# When iopoll is in M+ (slower), the prime suspect is its polling overhead
IOPOLL_SLOW_FAMILIES = {"iopoll_completion", "sqpoll_iopoll_completion"}
# When sqpoll is in M+ (slower), the prime suspect is scheduling / thread overhead
SQPOLL_SLOW_FAMILIES = {"sqpoll_submission"}
# When interrupt is in M+ (faster), implies non-interrupt paths being studied
IRQ_FAST_FAMILIES = {"irq_completion"}


def compute_scope(
    M_plus: List[str],
    mode_structure_label: str,
    polarity: str,
    all_modes: Optional[List[str]] = None,
) -> dict:
    """
    Compute mechanism family scope for Step2 candidate generation.

    Parameters
    ----------
    M_plus                   : best deviating subset from Step-0 Φ-maximisation.
                               Under slow-dominant polarity this is the slow side;
                               under fast-dominant polarity this is the fast side.
    mode_structure_label     : "one-vs-all" | "subset-dominant" | "mixed/weak"
    polarity                 : "slow-dominant" | "fast-dominant" | "mixed-polarity"
    all_modes                : full observed mode set from U0.  Used to bound the
                               slow-side complement when polarity is fast-dominant.
                               Defaults to the four standard io_uring modes when None.

    Returns
    -------
    {
        "families":          [str],
        "target_modes":      [str],   # M_c^+ — always the slow (high-latency) side
        "all_mode_mechs":    {mode: [families]},
        "reasoning":         str,
    }

    Note: target_modes == M_c^+ per paper §4.6: the side whose latency is to be
    reduced relative to the reference side.  Polarity flipping is applied
    internally so callers always receive the slow side in target_modes.
    """
    # Canonical observed mode list (for complement computation)
    _observed: List[str] = list(all_modes) if all_modes else list(MODE_MECHANISMS.keys())

    families: Set[str] = set()
    reasoning_parts: List[str] = []

    # Resolve M_c^+ = slow (high-latency) side regardless of which side Step 0
    # placed in M_plus.  Under fast-dominant polarity, M_plus is the fast side
    # so the slow side is its complement within the observed mode set.
    if polarity == "fast-dominant":
        slow_side = [m for m in _observed if m not in M_plus]
        reasoning_parts.append(
            f"fast-dominant: M_plus={M_plus} is fast side; "
            f"slow side (M_c^+) = {slow_side}."
        )
    else:
        slow_side = list(M_plus)
        reasoning_parts.append(
            f"slow-dominant/mixed polarity: M_plus is slow side (M_c^+) = {slow_side}."
        )

    effective_target = slow_side

    if mode_structure_label == "mixed/weak":
        # No clear structure → broad scope, all mechanisms
        families = set(f for fl in MODE_MECHANISMS.values() for f in fl)
        reasoning_parts.append(
            "mixed/weak structure: all mechanism families included in scope."
        )
    else:
        for mode in effective_target:
            mechs = MODE_MECHANISMS.get(mode, [])
            families.update(mechs)
            reasoning_parts.append(f"{mode} → {mechs}")

    # Compute shared_families: families that appear in both the slow side (M_c+) AND
    # in ANY reference (M_c-) mode.  Tuning such a family would move M_c+ and at
    # least one reference mode in the same direction, reducing the discriminating
    # power of the intervention for explaining the latency gap.
    # A family is shared if ANY reference mode exercises it (union across M_c-),
    # preventing partial reference overlaps from appearing as primary candidates
    # (e.g. user_space_submission when interrupt ∈ M_c- also uses S1).
    reference_modes_list = [m for m in _observed if m not in effective_target]
    if reference_modes_list:
        families_in_any_ref: Set[str] = set()
        for m in reference_modes_list:
            families_in_any_ref |= set(MODE_MECHANISMS.get(m, []))
    else:
        families_in_any_ref = set()
    shared_families = sorted(families & families_in_any_ref)
    reference_families = sorted(set(f for m in reference_modes_list for f in MODE_MECHANISMS.get(m, [])))

    return {
        "families":          sorted(families),
        "target_modes":      effective_target,
        "all_mode_mechs":    {m: MODE_MECHANISMS.get(m, []) for m in effective_target},
        "reasoning":         " | ".join(reasoning_parts),
        "reference_modes":   reference_modes_list,
        "reference_families": reference_families,
        "shared_families":   shared_families,
    }
