"""
step3/classification.py
-----------------------
Assign the Step-3 response label (paper §4.7.2 and Appendix A.5).

Labels (mutually exclusive, evaluated in priority order):

  Supported:
    ΔR_c ≥ τ_ΔR  AND  R_cov_c ≥ τ_cov  AND  R_c* ≥ τ_R

  Partially supported:
    ΔR_c ≥ τ_ΔR  AND  R_c* ≥ τ_R  AND  R_cov_c < τ_cov

  Refuted:
    ΔR_c ≥ τ_ΔR  AND  R_c* < τ_R

  Inconclusive:
    otherwise (ΔR_c < τ_ΔR, or insufficient response modulation)

The Step-3 outcome for candidate c is reported as
  O_c(θ) = (v_c*(θ), R_c*(θ), L_c(θ))
where L_c ∈ {Supported, Partially supported, Refuted, Inconclusive, Invalid}.

"Invalid" is not assigned by this function; it is set upstream when the
Step-3 validity check fails (K^(3) > 1 - τ_rep).
"""

from __future__ import annotations

from typing import Optional


def assign_response_label(
    delta_R: float,
    R_cov: float,
    R_star: Optional[float],
    tau_delta_R: float,
    tau_cov: float,
    tau_R: float,
) -> str:
    """
    Assign the Step-3 response label from the three summary metrics.

    Parameters
    ----------
    delta_R    : ΔR_c — response span (max R - min R over tested V(c))
    R_cov      : R_cov_c — fraction of handle values with R_c^(v) ≥ τ_R
    R_star     : R_c* — best-attained reduction (max_v R); None if missing
    tau_delta_R: minimum response span for the intervention to be diagnostically active
    tau_cov    : minimum reduction coverage for "Supported" label
    tau_R      : minimum per-setting reduction that counts as "meaningful"

    Returns
    -------
    One of: "Supported", "Partially supported", "Refuted", "Inconclusive"
    """
    if R_star is None:
        return "Inconclusive"

    diagnostically_active = delta_R >= tau_delta_R

    if not diagnostically_active:
        return "Inconclusive"

    if R_star >= tau_R and R_cov >= tau_cov:
        return "Supported"

    if R_star >= tau_R and R_cov < tau_cov:
        return "Partially supported"

    # delta_R ≥ tau_delta_R  AND  R_star < tau_R
    return "Refuted"
