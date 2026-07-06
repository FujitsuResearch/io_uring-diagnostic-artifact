"""
step3/validity.py
-----------------
Step 3 validity check: verify that the baseline mode ordering from U0 is preserved
under the intervention environment at baseline handle value v0.

Step-3 validity criterion (baseline ordering preservation at handle v0):

  K^(3)(θ) ≡ 1 - ρ̄^(v0)_rep(θ)

  where ρ̄^(v0)_rep(θ) = (1/|T_c(θ)|) Σ_{((m+,m-),p) ∈ T_c(θ)} ρ^(v0)_rep_p(m+,m-; θ)

  is the reproducibility average measured at the baseline handle value v0 (no
  handle change applied) over the candidate-relevant admitted tuples T_c(θ).

  Validity criterion:
    K^(3)(θ) ≤ 1 - τ_rep  ⟺  ρ̄^(v0)_rep(θ) ≥ τ_rep

  When violated the candidate evaluation is marked Invalid.

  When only a single run exists at v0 (all run_ids are identical or equal to 0),
  ρ_rep cannot be estimated properly (n=1 ⇒ ρ_rep = 1.0 trivially).  In that case
  the check is skipped with a warning and is_invalid is set to False.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Dict, List, Set, Tuple

from ..data.schema import InterventionRecord, ConditionKey, PERCENTILES
from ..step0.reproducibility import majority_sign

# Type alias for T_c entries: ((mode_a, mode_b), pct, sign_multiplier)
TcEntry = Tuple[Tuple[str, str], str, int]


def compute_step3_validity(
    Tc: List[TcEntry],
    v0_records: List[InterventionRecord],
    theta: ConditionKey,
    tau_abs: Dict[str, float],
    tau_rep: float,
) -> dict:
    """
    Compute K^(3)(θ) and validity status for one candidate under v0.

    Parameters
    ----------
    Tc          : candidate-relevant admitted tuple set from response_metrics.build_Tc
                  List of ((mode_a, mode_b), pct, sign_multiplier)
    v0_records  : InterventionRecords at baseline handle value v0 for this theta
    theta       : the condition being evaluated
    tau_abs     : per-percentile absolute threshold (same as Step 0)
    tau_rep     : unified reproducibility-frequency threshold

    Returns
    -------
    {
        "K3":         float,   # K^(3)(θ) = 1 - ρ̄^(v0)_rep
        "rho_bar_v0": float,   # ρ̄^(v0)_rep(θ)
        "is_invalid": bool,
        "n_runs_v0":  int,     # distinct run_ids at v0 (over all T_c modes)
        "single_run_warning": bool,  # True when validity check was trivial (n=1)
        "rho_rep_per_entry": List[{"pair": str, "pct": str, "rho_rep": float}],
        "warnings":   List[str],
    }
    """
    warnings: List[str] = []

    # Index v0 records: mode → run_id → {pct: latency_us}
    by_mode_run: Dict[str, Dict[int, Dict[str, float]]] = defaultdict(dict)
    for rec in v0_records:
        if rec.theta == theta:
            by_mode_run[rec.mode][rec.run_id] = rec.latency_us

    # Detect all run_ids present across all modes in T_c
    all_run_ids: Set[int] = set()
    for (ma, mb), _pct, _sign in Tc:
        all_run_ids |= set(by_mode_run.get(ma, {}).keys())
        all_run_ids |= set(by_mode_run.get(mb, {}).keys())
    n_runs_v0 = len(all_run_ids)

    single_run = n_runs_v0 <= 1
    if single_run:
        warnings.append(
            f"Only {n_runs_v0} distinct run_id(s) found at v0 for this candidate. "
            "Step-3 validity check requires ≥2 repeated runs at v0; check is skipped "
            "and is_invalid is set to False."
        )
        return {
            "K3":              0.0,
            "rho_bar_v0":      1.0,
            "is_invalid":      False,
            "n_runs_v0":       n_runs_v0,
            "single_run_warning": True,
            "rho_rep_per_entry": [],
            "warnings":        warnings,
        }

    # Compute ρ_rep per T_c entry
    rho_vals: List[float] = []
    rho_rep_per_entry: List[dict] = []

    for (ma, mb), pct, sign in Tc:
        runs_a = by_mode_run.get(ma, {})
        runs_b = by_mode_run.get(mb, {})
        common_runs = sorted(set(runs_a.keys()) & set(runs_b.keys()))
        if not common_runs:
            continue

        tau_a = tau_abs.get(pct, tau_abs.get("99", 10.0))

        diffs = []
        for r in common_runs:
            la = runs_a[r].get(pct)
            lb = runs_b[r].get(pct)
            if la is None or lb is None:
                continue
            # Apply sign so that positive diff = m+ is slower than m-
            diffs.append(sign * (la - lb))

        if not diffs:
            continue

        maj = majority_sign(diffs)
        if maj == 0:
            rho_rep = 0.0
        else:
            n_conform = sum(
                1 for d in diffs
                if (1 if d > 0 else (-1 if d < 0 else 0)) == maj
                and abs(d) >= tau_a
            )
            rho_rep = n_conform / len(diffs)

        rho_vals.append(rho_rep)
        rho_rep_per_entry.append({"pair": f"{ma},{mb}", "pct": pct, "rho_rep": rho_rep})

    if not rho_vals:
        warnings.append(
            "No common run_ids found across any T_c pair at v0. "
            "Cannot compute K^(3); treating as invalid."
        )
        return {
            "K3":              1.0,
            "rho_bar_v0":      0.0,
            "is_invalid":      True,
            "n_runs_v0":       n_runs_v0,
            "single_run_warning": False,
            "rho_rep_per_entry": rho_rep_per_entry,
            "warnings":        warnings,
        }

    rho_bar_v0 = statistics.mean(rho_vals)
    K3 = 1.0 - rho_bar_v0
    k_threshold = 1.0 - tau_rep
    is_invalid = K3 > k_threshold

    if is_invalid:
        warnings.append(
            f"K^(3) = {K3:.3f} > 1 - τ_rep = {k_threshold:.3f}: "
            "baseline reproducibility degraded under intervention environment. "
            "Candidate evaluation marked Invalid."
        )

    return {
        "K3":              K3,
        "rho_bar_v0":      rho_bar_v0,
        "is_invalid":      is_invalid,
        "n_runs_v0":       n_runs_v0,
        "single_run_warning": False,
        "rho_rep_per_entry": rho_rep_per_entry,
        "warnings":        warnings,
    }
