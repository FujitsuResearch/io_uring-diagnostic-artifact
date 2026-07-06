"""
Diagnostic protocol output reference values.

Verified numerical outputs of the four-step diagnostic protocol, compared
against analysis/*/diagnostic_results.json by verify_protocol.py.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Per-case verified values
# ---------------------------------------------------------------------------

VERIFIED_VALUES: dict[str, dict] = {
    "case1": {
        # Step 0  (admitted-only C_{m,m'} formula; paper body typo used all-P)
        "step0_phi":        1.0000,
        "step0_delta_phi":  0.9877,
        "step0_tau_phi":    0.0992,
        "step0_U0_size":    12,
        "step0_structure":  "one-vs-all",
        "step0_attention":  "uniform",
        # Step 1 (trace-on non-preservation → Invalid)
        "step1_K_off":      0.121,
        "step1_K_on":       0.950,
        "step1_result":     "Invalid",
        # Step 3 — iopoll_completion / min_complete
        "step3_candidate":  "iopoll_completion/min_complete",
        "step3_delta_R":    3.3888,
        "step3_R_cov":      0.6667,
        "step3_v_star":     4,
        "step3_verdict":    "Supported",
        # Step 3 mean gap at key control values (µs, iopoll − reference)
        "step3_delta_bar_v1": +65.23,    # v=1 (baseline)
        "step3_delta_bar_v4": -155.82,   # v=4 (reversal)
    },
    "case2": {
        # Step 0  (admitted-only C_{m,m'} formula; paper body typo used all-P)
        "step0_phi":        0.7498,
        "step0_delta_phi":  0.6601,
        "step0_tau_phi":    0.0739,
        "step0_U0_size":    16,
        "step0_structure":  "one-vs-all",
        "step0_attention":  "uniform",
        # Step 1 (Valid) — values updated 2026-05-22 for G_{p,a} denominator fix
        "step1_K_off":      0.281,
        "step1_K_on":       0.134,
        "step1_result":     "Valid",
        "step1_ga_uring":   0.2767,
        "step1_ga_block":   0.0,
        "step1_ga_nvme":    0.1095,
        "step1_gap":        0.1672,
        "step1_label":      "Unresolved / weak-support",
        # Step 3 — placement_relation (sqpoll_submission)
        "step3_placement_candidate":   "sqpoll_submission/placement_relation",
        "step3_placement_delta_R":     6.8498,
        "step3_placement_R_cov":       0.5,
        "step3_placement_v_star":      48,
        "step3_placement_verdict":     "Supported",
        "step3_placement_delta_bar_v1":  +95.46,   # v=1 (same-core, gap amplified)
        "step3_placement_delta_bar_v48": +7.76,    # v=48 (other-socket, ~39% reduction)
        # Step 3 — iopoll_completion / min_complete
        "step3_mc_candidate":  "iopoll_completion/min_complete",
        "step3_mc_delta_R":    0.0692,
        "step3_mc_v_star":     4,   # paper: mc increases 1→4, best reduction at mc=4
        "step3_mc_verdict":    "Inconclusive",
    },
    "rocksdb": {
        # Step 0 — selected condition
        "step0_theta":      "bs=16, th=8, vs=16KB",
        "step0_phi":        0.4819,
        "step0_delta_phi":  0.2819,
        "step0_U0_size":    17,
        "step0_structure":  "one-vs-all",
        "step0_m_plus":     "sqpoll_iopoll",
        "step0_polarity":   "fast",
        "step0_attention":  "uniform",
        # Step 1
        "step1_K":          0.1059,
        "step1_ga_uring":   0.2228,
        "step1_ga_block":   0.0,
        "step1_ga_nvme":    0.0,
        "step1_structure":  "Unresolved / layer-leaning",  # paper: "below single-dominant threshold"
        # Step 3 — iopoll_completion / min_complete
        "step3_mc_delta_R":       0.0030,
        "step3_mc_R_star":        0.0016,
        "step3_mc_verdict":       "Inconclusive",
        # Step 3 — irq_completion / taskrun_policy
        "step3_taskrun_delta_R":  0.0800,
        "step3_taskrun_verdict":  "Inconclusive",
        # Step 1 — trace association quality (Supplementary Table S6, tab:supp_trace_assoc_quality)
        "step1_aq_uring_mean":  0.0000,
        "step1_aq_uring_max":   0.0000,
        "step1_aq_block_mean":  0.000063,
        "step1_aq_block_max":   0.000159,
        "step1_aq_nvme_mean":   0.0000,
        "step1_aq_nvme_max":    0.0000002,
    },
}
