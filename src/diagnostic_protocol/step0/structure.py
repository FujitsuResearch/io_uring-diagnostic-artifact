"""
step0/structure.py
------------------
Mode-structure analysis: constructs the C / Z / W / D pairwise summary matrices
and finds the best deviating subset via the Φ (Phi) objective, then assigns a
structure label using null-calibrated thresholds.

Paper notation  (Step-0 mode-structure analysis):

  C_{i,j}  = Σ_p  ω_p · ρ_rep,p(i,j)          ≥ 0   reproducibility support
  Z_{i,j}  = sign(Σ_p  ω_p · Δ̃_p(i,j))        ∈ {-1,+1}  aggregate direction
  W_{i,j}  = (C_{i,j} + C_{j,i}) / 2            = C_{i,j}  (since C is symmetric)
  D_{i,j}  = Σ_p ω_p·ρ_rep,p·1[sign(Δ̃_p)=Z] /
             (Σ_p ω_p·ρ_rep,p + ε)              ∈ [0,1] directional stability
           = D_{j,i}  (symmetric)

  Key symmetry facts (derived from paired-run construction):
    ρ_rep,p(i,j) = ρ_rep,p(j,i)  →  C and D are symmetric, W = C
    Z_{j,i} = −Z_{i,j}           →  Z is anti-symmetric

  For candidate subset M⊆Modes  (1 ≤ |M+| ≤ 2):
    C_cross(M+)  = Σ_{i∈M+, j∈M-} W / (|M+||M-| + ε)
    C_within(M+) = Σ_{i<j same side} W / (C(|M+|,2) + C(|M-|,2) + ε)
    P(M+)        = sign(Σ_{i∈M+,j∈M-} W·D·Z)   polarity
    Coh_Z(M+)    = Σ W·D·1[Z=P] / (Σ W·D + ε)  directional coherence ∈ [0,1]
    Φ(M+)        = (C_cross - C_within)/(C_cross + C_within + ε) · Coh_Z

  Label decision (null-calibrated threshold comparison):
    Φ_max_obs  = max over all M+ of Φ(M+)
    ΔΦ_obs     = Φ_(1) - Φ_(2)   (best vs second-best candidate score)
    τ_Φ(θ)    = max(phi_floor,    Q_{1-β}  of {Φ_max_null,b})
    τ_ΔΦ(θ)   = max(delta_floor,  Q_{1-β_Δ}of {ΔΦ_null,b})
    one-vs-all      if Φ_max ≥ τ_Φ  AND  ΔΦ ≥ τ_ΔΦ  AND  |M+*| = 1
    subset-dominant if Φ_max ≥ τ_Φ  AND  ΔΦ ≥ τ_ΔΦ  AND  |M+*| = 2
    mixed/weak      otherwise

  Bootstrap confidence annotation (run-level bootstrap replicates):
    κ_L = fraction of run-level bootstrap replicates with the same label
    CI  for Φ_max_obs and ΔΦ_obs

Null permutation (implementation note):
  For each replicate b, mode identities are permuted independently per run.
  Given pair_diff[(a,b)][pct][r] = Δ_abs(a,b,r,p), the null diff for pair
  (i,j) under per-run permutation π_r is d_null(i,j,r,p) = Δ_abs(π_r(i), π_r(j), r, p),
  looked up from pair_diff with sign adjustment for non-canonical direction.
  rho_null is approximated as the fraction of runs with a consistent sign
  (this avoids passing tau parameters into structure.py but is otherwise
   structurally equivalent to the exact null for the purposes of threshold
   calibration).
"""

from __future__ import annotations

import itertools
import random
import statistics
from typing import Dict, List, Optional, Set, Tuple

EPS = 1e-9  # small constant added to denominators to prevent division by zero

StructureResult = dict


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_pair_diff(
    pair_diff: Dict,
    ma: str, mb: str,
    pct: str, run_id: int,
) -> Optional[float]:
    """
    Look up Δ_abs(ma, mb, run_id, pct) from pair_diff, handling both canonical
    orderings.  Returns None if the value is not present.
    """
    pd = pair_diff.get((ma, mb))
    if pd is not None:
        entry = pd.get(pct, {}).get(run_id)
        if entry is not None:
            return entry[0]
    pd_rev = pair_diff.get((mb, ma))
    if pd_rev is not None:
        entry = pd_rev.get(pct, {}).get(run_id)
        if entry is not None:
            return -entry[0]
    return None

# ---------------------------------------------------------------------------
# Step 1: Aggregate pairwise summaries → C, Z, W, D
# ---------------------------------------------------------------------------

def _aggregate_pairwise_summaries(
    repro_stats: Dict,
    pct_weights: Dict[str, float],
) -> Tuple[
    Dict[Tuple[str, str], float],  # C  (symmetric)
    Dict[Tuple[str, str], int],    # Z  anti-symmetric, ∈ {-1,+1}
    Dict[Tuple[str, str], float],  # W  = C  (since C is symmetric)
    Dict[Tuple[str, str], float],  # D  (symmetric)
    List[str],                     # sorted mode list
]:
    """
    Compute C, Z, W, D from repro_stats (canonical ordered pairs only).

    C_{i,j} = Σ_p ω_p · ρ_rep,p(i,j)         [≥ 0, symmetric]
    Z_{i,j} = sign(Σ_p ω_p · Δ̃_p(i,j))       [anti-symmetric]
    W_{i,j} = (C_{i,j} + C_{j,i}) / 2 = C     [symmetric, kept for clarity]
    D_{i,j} = Σ_p ω_p·ρ_rep_p·1[sign(Δ̃_p)=Z_{i,j}] / (Σ_p ω_p·ρ_rep_p + ε)
    """
    all_modes: Set[str] = set()
    for (ma, mb) in repro_stats:
        all_modes.add(ma)
        all_modes.add(mb)
    modes = sorted(all_modes)

    C: Dict[Tuple[str, str], float] = {}
    Z: Dict[Tuple[str, str], int] = {}
    D: Dict[Tuple[str, str], float] = {}

    for (ma, mb), pct_stats in repro_stats.items():
        c_sum = 0.0
        z_num = 0.0

        # Restrict to admitted percentiles: P_0(m,m';θ) = {p | (m,m',p) ∈ U_0}
        for pct, s in pct_stats.items():
            if not s.get("admitted", False):
                continue
            w = pct_weights.get(pct, 0.5)
            rho = s.get("rho_rep", 0.0)
            rep_diff = s.get("rep_diff_abs")
            c_sum += w * rho
            if rep_diff is not None:
                z_num += w * rep_diff

        # C is symmetric (ρ_rep is invariant to pair ordering)
        C[(ma, mb)] = c_sum
        C[(mb, ma)] = c_sum

        # Z is anti-symmetric; exact cancellation → 0 (directionally non-informative)
        z_canon = 1 if z_num > 0 else (-1 if z_num < 0 else 0)
        Z[(ma, mb)] = z_canon
        Z[(mb, ma)] = -z_canon

        # D: fraction of ω_p·ρ_rep mass where sign(Δ̃_p) agrees with Z_{ma,mb}
        # sign(Δ̃_p) = majority_sign_p (as rep_diff_abs is median of conforming runs)
        # Also restricted to admitted percentiles only.
        d_num = 0.0
        d_den = 0.0
        for pct, s in pct_stats.items():
            if not s.get("admitted", False):
                continue
            w = pct_weights.get(pct, 0.5)
            rho = s.get("rho_rep", 0.0)
            maj = s.get("majority_sign", 0)
            d_den += w * rho
            if maj == z_canon:
                d_num += w * rho
        d_val = d_num / (d_den + EPS)

        # D is symmetric
        D[(ma, mb)] = d_val
        D[(mb, ma)] = d_val

    # Zero-fill any missing directed pairs
    for ma in modes:
        for mb in modes:
            if ma == mb:
                continue
            C.setdefault((ma, mb), 0.0)
            Z.setdefault((ma, mb), 1)
            D.setdefault((ma, mb), 0.0)

    # W = C (since C is symmetric)
    W: Dict[Tuple[str, str], float] = dict(C)

    return C, Z, W, D, modes
# ---------------------------------------------------------------------------
# Step 2: Φ score for one candidate partition
# ---------------------------------------------------------------------------

def _compute_phi(
    S: List[str],
    all_modes: List[str],
    W: Dict[Tuple[str, str], float],
    D: Dict[Tuple[str, str], float],
    Z: Dict[Tuple[str, str], int],
) -> Tuple[float, float, float, float]:
    """
    Compute Φ(S), C_cross, C_within, Coh_Z for candidate deviating set S.

      Φ(S) = (C_cross − C_within) / (C_cross + C_within + ε) · Coh_Z

    Returns (phi, c_cross, c_within, coh_z).
    """
    S_c = [m for m in all_modes if m not in S]
    if not S or not S_c:
        return 0.0, 0.0, 0.0, 0.0

    n_plus = len(S)
    n_minus = len(S_c)

    # C_cross: mean W across the partition boundary
    c_cross = (
        sum(W.get((i, j), 0.0) for i in S for j in S_c)
        / (n_plus * n_minus + EPS)
    )

    # C_within: mean W within each side combined, normalised by C(n+,2)+C(n-,2)
    # EPS in denominator prevents division-by-zero when n_within==0 (no within-pairs),
    # yielding c_within=0.0 without a separate branch.
    n_within = n_plus * (n_plus - 1) // 2 + n_minus * (n_minus - 1) // 2
    w_sum = sum(W.get((i, j), 0.0) for i in S for j in S if i < j)
    w_sum += sum(W.get((i, j), 0.0) for i in S_c for j in S_c if i < j)
    c_within = w_sum / (n_within + EPS)

    # Polarity P(M+): sign of Σ W·D·Z over cross pairs.
    # p_sum == 0 → P_sign = 0 (directionally non-informative); since Z ∈ {-1,+1},
    # no cross pair satisfies Z == 0, so Coh_Z = 0 and Φ = 0 as per the paper.
    p_sum = sum(
        W.get((i, j), 0.0) * D.get((i, j), 0.0) * Z.get((i, j), 1)
        for i in S for j in S_c
    )
    P_sign = 1 if p_sum > 0 else (-1 if p_sum < 0 else 0)

    # Coh_Z: W·D-weighted fraction of cross pairs where Z agrees with P_sign
    wd_total = sum(W.get((i, j), 0.0) * D.get((i, j), 0.0) for i in S for j in S_c)
    wd_agree = sum(
        W.get((i, j), 0.0) * D.get((i, j), 0.0)
        for i in S for j in S_c
        if Z.get((i, j), 1) == P_sign
    )
    coh_z = wd_agree / (wd_total + EPS)

    separation = (c_cross - c_within) / (c_cross + c_within + EPS)
    phi = separation * coh_z
    return phi, c_cross, c_within, coh_z


def _compute_polarity(
    S: List[str],
    all_modes: List[str],
    W: Dict[Tuple[str, str], float],
    D: Dict[Tuple[str, str], float],
    Z: Dict[Tuple[str, str], int],
) -> Tuple[float, str]:
    """
    Polarity P(M+) normalised to (approx) [-1, +1].

    P_raw = Σ_{i∈M+,j∈M-} W·D·Z
    P_val = P_raw / (Σ W·D + ε)

    > +0.15 → slow-dominant  (M+ latency > M-)
    < -0.15 → fast-dominant  (M+ latency < M-)
    |P_val| ≤ 0.15 → mixed-polarity
    """
    S_c = [m for m in all_modes if m not in S]
    if not S or not S_c:
        return 0.0, "mixed-polarity"
    wd_sum = sum(W.get((i, j), 0.0) * D.get((i, j), 0.0) for i in S for j in S_c)
    p_raw = sum(
        W.get((i, j), 0.0) * D.get((i, j), 0.0) * Z.get((i, j), 1)
        for i in S for j in S_c
    )
    p_val = p_raw / (wd_sum + EPS)
    if p_val > 0.15:
        polarity_label = "slow-dominant"
    elif p_val < -0.15:
        polarity_label = "fast-dominant"
    else:
        polarity_label = "mixed-polarity"
    return p_val, polarity_label


def _all_phi_scores(
    all_modes: List[str],
    W: Dict,
    D: Dict,
    Z: Dict,
) -> List[Tuple[float, List[str]]]:
    """
    Compute Φ for every candidate M+ with 1 ≤ |M+| ≤ 2.
    Returns (phi, S) list sorted descending by Φ.
    """
    n = len(all_modes)
    scores: List[Tuple[float, List[str]]] = []
    for size in range(1, min(3, n)):
        for combo in itertools.combinations(all_modes, size):
            S = list(combo)
            phi, _, _, _ = _compute_phi(S, all_modes, W, D, Z)
            scores.append((phi, S))
    scores.sort(key=lambda x: x[0], reverse=True)
    return scores


# ---------------------------------------------------------------------------
# Step 3: Null-permutation calibration
# ---------------------------------------------------------------------------

def _compute_summaries_from_raw(
    pair_diff: Dict,
    pct_weights: Dict[str, float],
    modes: List[str],
    run_perm: Dict[int, Dict[str, str]],
) -> Tuple[Dict, Dict, Dict]:
    """
    Compute surrogate C_null, Z_null, D_null given per-run mode permutations.

    `run_perm[run_id]` maps original_mode → permuted_mode for that run.
    C_null is approximated as the fraction-of-runs sign consistency (surrogate
    for ρ_rep that does not require passing tau parameters).

    Returns (C_null, Z_null, D_null) — all keyed by (str, str) tuples.
    """
    pcts = list(pct_weights.keys())

    C_null: Dict[Tuple[str, str], float] = {}
    Z_null: Dict[Tuple[str, str], int] = {}
    D_null: Dict[Tuple[str, str], float] = {}

    for ma, mb in itertools.combinations(modes, 2):
        c_sum = 0.0
        z_num = 0.0
        maj_by_pct: Dict[str, int] = {}  # pct → majority sign in null

        for pct in pcts:
            w = pct_weights.get(pct, 0.5)
            null_vals: List[float] = []
            for run_id, perm in run_perm.items():
                pm_a = perm[ma]
                pm_b = perm[mb]
                d = _get_pair_diff(pair_diff, pm_a, pm_b, pct, run_id)
                if d is not None:
                    null_vals.append(d)
            if not null_vals:
                continue
            med = statistics.median(null_vals)
            z_p = 1 if med >= 0 else -1
            frac = sum(1 for v in null_vals if (1 if v >= 0 else -1) == z_p) / len(null_vals)
            c_sum += w * frac
            z_num += w * med
            maj_by_pct[pct] = z_p

        C_null[(ma, mb)] = c_sum
        C_null[(mb, ma)] = c_sum

        z_canon = 1 if z_num >= 0 else -1
        Z_null[(ma, mb)] = z_canon
        Z_null[(mb, ma)] = -z_canon

        # D_null: fraction of C mass where local direction agrees with Z_canon
        d_num = 0.0
        for pct, z_p in maj_by_pct.items():
            w = pct_weights.get(pct, 0.5)
            rho_pct = 0.0
            null_vals = []
            for run_id, perm in run_perm.items():
                pm_a, pm_b = perm[ma], perm[mb]
                d = _get_pair_diff(pair_diff, pm_a, pm_b, pct, run_id)
                if d is not None:
                    null_vals.append(d)
            if null_vals:
                med = statistics.median(null_vals)
                rho_pct = sum(
                    1 for v in null_vals if (1 if v >= 0 else -1) == (1 if med >= 0 else -1)
                ) / len(null_vals)
            if z_p == z_canon:
                d_num += w * rho_pct
        d_val = d_num / (c_sum + EPS)
        D_null[(ma, mb)] = d_val
        D_null[(mb, ma)] = d_val

    # Zero-fill
    for ma in modes:
        for mb in modes:
            if ma == mb:
                continue
            C_null.setdefault((ma, mb), 0.0)
            Z_null.setdefault((ma, mb), 1)
            D_null.setdefault((ma, mb), 0.0)

    return C_null, Z_null, D_null


def _null_replicate(
    pair_diff: Dict,
    pct_weights: Dict[str, float],
    modes: List[str],
    run_ids: List[int],
    rng: random.Random,
) -> Tuple[float, float]:
    """
    Generate one null replicate; return (phi_max_null, delta_phi_null).

    Per-run permutation: for each run, randomly reassign mode identities.
    """
    run_perm = {r: dict(zip(modes, rng.sample(modes, len(modes)))) for r in run_ids}
    C_n, Z_n, D_n = _compute_summaries_from_raw(pair_diff, pct_weights, modes, run_perm)
    scores = _all_phi_scores(modes, C_n, D_n, Z_n)  # W_null = C_null
    if not scores:
        return 0.0, 0.0
    phi_max = scores[0][0]
    delta_phi = (scores[0][0] - scores[1][0]) if len(scores) >= 2 else phi_max
    return phi_max, delta_phi


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def find_best_structure(
    repro_stats: Dict,
    pct_weights: Dict[str, float],
    pair_diff: Optional[Dict] = None,
    params: Optional[dict] = None,
) -> StructureResult:
    """
    Find the best deviating subset M+* = argmax Φ(M+), calibrate thresholds
    via null permutation, and assign a structure label.

    Parameters
    ----------
    repro_stats  : output of compute_reproducibility()
    pct_weights  : per-percentile ω_p weights (from config omega_p)
    pair_diff    : raw pairwise diff dict; required for null calibration and
                   bootstrap.  If None, thresholds fall back to phi_floor /
                   delta_floor (no null permutation).
    params       : calibration parameters dict.  Recognised keys:
        phi_null_B              int    null replicates          (default 200)
        phi_null_quantile_beta  float  quantile for τ_Φ        (default 0.95)
        delta_null_quantile_beta_delta float quantile for τ_ΔΦ (default 0.90)
        phi_floor               float  floor for τ_Φ           (default 0.0)
        delta_floor             float  floor for τ_ΔΦ          (default 0.0)
        phi_random_seed         int|None                        (default None)
        tau_phi                 float  direct override for τ_Φ  (skip null)
        tau_delta_phi           float  direct override for τ_ΔΦ (skip null)

    Returns
    -------
    dict with keys:
        modes, best_set, M_plus, phi, delta_phi, c_cross, c_within, coh_z,
        polarity_P, polarity, label, tau_phi, tau_delta_phi, tau_phi_source,
        null_B_used, phi_null_quantile, delta_null_quantile,
        C, Z, W, D  (matrices serialised as "{ma},{mb}": value)
    """
    p = params or {}
    phi_null_B   = int(p.get("phi_null_B", 200))
    beta         = float(p.get("phi_null_quantile_beta", 0.95))
    beta_d       = float(p.get("delta_null_quantile_beta_delta", 0.90))
    phi_floor    = float(p.get("phi_floor", 0.0))
    delta_floor  = float(p.get("delta_floor", 0.0))
    seed         = p.get("phi_random_seed", None)
    override_tau_phi   = p.get("tau_phi", None)
    override_tau_delta = p.get("tau_delta_phi", None)

    rng = random.Random(seed)

    # ── Build C, Z, W, D
    C, Z, W, D, modes = _aggregate_pairwise_summaries(repro_stats, pct_weights)

    # ── Score all candidate subsets (|M+| ∈ {1,2})
    scores = _all_phi_scores(modes, W, D, Z)
    if not scores:
        return _empty_result(modes, C, Z, W, D)

    phi_max_obs = scores[0][0]
    best_S      = scores[0][1]
    delta_phi_obs = (scores[0][0] - scores[1][0]) if len(scores) >= 2 else phi_max_obs
    _, c_cross, c_within, coh_z = _compute_phi(best_S, modes, W, D, Z)

    # ── Auxiliary size-decomposed scores
    size1_scores = [(phi_s, S_s) for phi_s, S_s in scores if len(S_s) == 1]
    size2_scores = [(phi_s, S_s) for phi_s, S_s in scores if len(S_s) == 2]
    phi1_best = size1_scores[0][0] if size1_scores else 0.0
    phi2_best = size2_scores[0][0] if size2_scores else 0.0
    delta_phi_size = phi2_best - phi1_best  # >0 means size-2 preferred

    # Detect symmetric tie: top two size-2 candidates are complementary pairs
    # (A+B vs C+D where {A,B,C,D}=all modes) and within ε of each other
    size2_tie_flag = False
    if len(size2_scores) >= 2 and len(modes) == 4:
        s2_top, s2_second = size2_scores[0], size2_scores[1]
        if abs(s2_top[0] - s2_second[0]) < 1e-6:
            top_set = set(s2_top[1])
            sec_set = set(s2_second[1])
            if top_set | sec_set == set(modes) and not (top_set & sec_set):
                size2_tie_flag = True

    # Build full candidate list for diagnostics (all size-1 and size-2)
    phi_candidates = []
    for phi_s, S_s in scores:
        _, cc_s, cw_s, cohz_s = _compute_phi(S_s, modes, W, D, Z)
        phi_candidates.append({
            "subset": S_s,
            "phi": phi_s,
            "c_cross": cc_s,
            "c_within": cw_s,
            "coh_z": cohz_s,
        })

    # ── Threshold calibration
    tau_phi_source  = "floor"
    phi_null_q      = None
    delta_null_q    = None
    null_B_used     = 0

    if override_tau_phi is not None and override_tau_delta is not None:
        tau_phi       = float(override_tau_phi)
        tau_delta_phi = float(override_tau_delta)
        tau_phi_source = "user_override"

    elif pair_diff is not None and phi_null_B > 0:
        # Collect run_ids from pair_diff
        run_ids_seen: Set[int] = set()
        for pct_data in pair_diff.values():
            for run_data in pct_data.values():
                run_ids_seen.update(run_data.keys())
        run_ids = sorted(run_ids_seen)

        null_phi_maxes: List[float] = []
        null_delta_phis: List[float] = []
        for _ in range(phi_null_B):
            n_phi, n_delta = _null_replicate(pair_diff, pct_weights, modes, run_ids, rng)
            null_phi_maxes.append(n_phi)
            null_delta_phis.append(n_delta)
        null_B_used = phi_null_B

        s_phi = sorted(null_phi_maxes)
        s_d   = sorted(null_delta_phis)
        idx_p = min(int(len(s_phi) * beta), len(s_phi) - 1)
        idx_d = min(int(len(s_d)   * beta_d), len(s_d) - 1)
        phi_null_q   = s_phi[idx_p]
        delta_null_q = s_d[idx_d]

        tau_phi       = max(phi_floor, phi_null_q)
        tau_delta_phi = max(delta_floor, delta_null_q)
        tau_phi_source = "null_calibrated"

    else:
        tau_phi       = phi_floor
        tau_delta_phi = delta_floor
        tau_phi_source = "floor"

    # ── Label decision (null-calibrated threshold comparison)
    # size2_tie_flag with a size-2 best forces mixed/weak regardless of
    # tau_delta_phi, per paper (sn-supplementary §A.2.2): complementary-pair
    # ties collapse delta_phi_obs to ~0, which is already caught when
    # tau_delta_phi > 0 (null-calibrated), but not when tau_delta_phi = 0.0
    # (floor-only fallback).  best_size=1 cases are unaffected because the
    # size-2 complementary tie does not collapse the global delta_phi_obs.
    strong = phi_max_obs >= tau_phi and delta_phi_obs >= tau_delta_phi
    size2_collapse = size2_tie_flag and len(best_S) == 2
    if not strong or size2_collapse:
        label = "mixed/weak"
    elif len(best_S) == 1:
        label = "one-vs-all"
    else:
        label = "subset-dominant"

    # ── Polarity of best_S
    P_val, polarity = _compute_polarity(best_S, modes, W, D, Z)

    # ── Serialise matrices for output
    C_out = {f"{ma},{mb}": v for (ma, mb), v in C.items()}
    Z_out = {f"{ma},{mb}": v for (ma, mb), v in Z.items()}
    W_out = {f"{ma},{mb}": v for (ma, mb), v in W.items()}
    D_out = {f"{ma},{mb}": v for (ma, mb), v in D.items()}

    return {
        "modes":               modes,
        "best_set":            best_S,
        "M_plus":              best_S,
        "phi":                 phi_max_obs,
        "delta_phi":           delta_phi_obs,
        "c_cross":             c_cross,
        "c_within":            c_within,
        "coh_z":               coh_z,
        "polarity_P":          P_val,
        "polarity":            polarity,
        "label":               label,
        "tau_phi":             tau_phi,
        "tau_delta_phi":       tau_delta_phi,
        "tau_phi_source":      tau_phi_source,
        "null_B_used":         null_B_used,
        "phi_null_quantile":   phi_null_q,
        "delta_null_quantile": delta_null_q,
        "phi_candidates":      phi_candidates,
        "phi1_best":           phi1_best,
        "phi2_best":           phi2_best,
        "delta_phi_size":      delta_phi_size,
        "size2_tie_flag":      size2_tie_flag,
        "C":                   C_out,
        "Z":                   Z_out,
        "W":                   W_out,
        "D":                   D_out,
    }


def _empty_result(modes, C, Z, W, D) -> StructureResult:
    return {
        "modes":               modes,
        "best_set":            [],
        "M_plus":              [],
        "phi":                 0.0,
        "delta_phi":           0.0,
        "c_cross":             0.0,
        "c_within":            0.0,
        "coh_z":               0.0,
        "polarity_P":          0.0,
        "polarity":            "mixed-polarity",
        "label":               "mixed/weak",
        "tau_phi":             0.0,
        "tau_delta_phi":       0.0,
        "tau_phi_source":      "floor",
        "null_B_used":         0,
        "phi_null_quantile":   None,
        "delta_null_quantile": None,
        "C":                   {f"{ma},{mb}": v for (ma, mb), v in C.items()},
        "Z":                   {f"{ma},{mb}": v for (ma, mb), v in Z.items()},
        "W":                   {f"{ma},{mb}": v for (ma, mb), v in W.items()},
        "D":                   {f"{ma},{mb}": v for (ma, mb), v in D.items()},
    }

