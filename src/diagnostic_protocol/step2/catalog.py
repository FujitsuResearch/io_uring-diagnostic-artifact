"""
step2/catalog.py  —  Intervention Handle Catalog
-------------------------------------------------
This is the **user-editable knowledge base** for Step 2 of the diagnostic
protocol.  It defines which intervention handles are plausible candidates for
each (mechanism family, latency focus, search layer) combination.

To apply this protocol to a different system or workload:
  1. Edit CANDIDATE_RULES (see format below and step2/README.md).
  2. If needed, add new family aliases to the MODE_MECHANISMS dict in
     step2/scope.py and update FAMILY_ORDER here.
  3. Re-run run_diagnostic.py; no other files need to change.

Rule format
-----------
Each rule is a dict with the following keys:

  family        (str, required)
    Mechanism family alias (paper §4.6 / Appendix C).
    Must match one of the families that scope.py can produce, or one of the
    aux pseudo-families ("cross_family", "workload_theta").

  focus         (str, required)
    Latency focus tag: "tail_focus" or "median_focus".
    A rule fires only when the Step0 attention analysis identifies this focus.

  layer         (str, required)
    Search layer tag: "uring", "block", "nvme", or "cpu".
    A rule fires only when Step1 layer-support analysis selects this layer.

  handle        (str, required)
    The intervention handle h_c (paper §4.6).  This is the knob or parameter
    whose value is swept in the Step 3 intervention experiment.

  actuated_modes  (list[str], optional)
    Subset of target_modes that this handle directly actuates.  Omit if the
    handle actuates all target_modes equally.  When provided and strictly
    smaller than target_modes, Step 3 response computation uses a
    "local readout" restricted to actuated_modes for interpretability.

  explanation   (str, required)
    Human-readable rationale for why this (family, focus, layer) combination
    maps to this handle.  Appears verbatim in the generated diagnostic report.

Aux pseudo-families
-------------------
"cross_family"   — handles that affect ALL compared modes simultaneously and
                   cannot confirm a family-specific hypothesis (Table C.1).
                   Always injected regardless of scope inference result.

"workload_theta" — handles that change the operating point (θ^work, Table C.2).
                   Treated as auxiliary robustness probes, not primary candidates.

Family ordering (FAMILY_ORDER)
------------------------------
Controls the display order in Step 2 candidate lists.
Lower numbers appear first (higher diagnostic priority).
"""

from __future__ import annotations

from typing import List

# ---------------------------------------------------------------------------
# Family ordering for generate_candidates() output
# ---------------------------------------------------------------------------
FAMILY_ORDER: dict = {
    "iopoll_completion":         0,
    "sqpoll_submission":         1,
    "sqpoll_iopoll_completion":  2,
    "irq_completion":            3,
    "user_space_submission":     4,
    "cross_family":              5,
    "workload_theta":            6,
}

# Pseudo-families for auxiliary / cross-family handles (not in §4.6 S/C taxonomy)
AUX_FAMILIES: dict = {
    "cross_family":   "cross_family_aux",  # Table C.1 cross-family row (θ^real)
    "workload_theta": "workload_aux",      # Table C.2 workload-side auxiliary (θ^work)
}

# ---------------------------------------------------------------------------
# Candidate rule table
# (family, focus, layer) → (handle, actuated_modes, explanation)
# ---------------------------------------------------------------------------
CANDIDATE_RULES: List[dict] = [
    # iopoll_completion (C2a): syscall-context polling completion overhead
    {
        "family":         "iopoll_completion",
        "focus":          "tail_focus",
        "layer":          "uring",
        "handle":         "min_complete",
        "actuated_modes": ["iopoll"],  # min_complete is an iopoll-enter parameter; sqpoll/sqpoll_iopoll are unaffected
        "explanation": (
            "iopoll completion polling may spin excessively when few IOs are ready. "
            "min_complete controls the minimum batch to reap before returning; "
            "tuning it reduces wasted polling cycles under light load. "
            "Tail latency signature is consistent with stochastic polling delay."
        ),
    },
    {
        "family":         "iopoll_completion",
        "focus":          "median_focus",
        "layer":          "uring",
        "handle":         "min_complete",
        "actuated_modes": ["iopoll"],  # min_complete is an iopoll-enter parameter; sqpoll/sqpoll_iopoll are unaffected
        "explanation": (
            "iopoll completion polling overhead affects median latency when polling "
            "frequency is high. min_complete controls minimum batch reap threshold."
        ),
    },
    {
        "family":         "iopoll_completion",
        "focus":          "tail_focus",
        "layer":          "block",
        "handle":         "min_complete",
        "actuated_modes": ["iopoll"],  # min_complete is an iopoll-enter parameter; sqpoll/sqpoll_iopoll are unaffected
        "explanation": (
            "Block-layer tail overhead under iopoll may reflect block queue polling "
            "interaction. min_complete tuning may reduce block polling stalls."
        ),
    },
    {
        "family":         "iopoll_completion",
        "focus":          "median_focus",
        "layer":          "block",
        "handle":         "min_complete",
        "actuated_modes": ["iopoll"],  # min_complete is an iopoll-enter parameter; sqpoll/sqpoll_iopoll are unaffected
        "explanation": (
            "Block-layer median overhead under iopoll. min_complete may be relevant "
            "if block polling introduces consistent additional latency."
        ),
    },

    # irq_completion (C1): IRQ-driven completion path
    {
        "family":         "irq_completion",
        "focus":          "tail_focus",
        "layer":          "nvme",
        "handle":         "irq_affinity",
        "actuated_modes": ["interrupt"],  # IRQ affinity directly affects the interrupt completion path only
        "explanation": (
            "IRQ-driven completion path with nvme-layer tail overhead suggests "
            "interrupt affinity mismatch or CPU migration during completion. "
            "irq_affinity / CPU pinning may reduce tail jitter."
        ),
    },
    {
        "family":         "irq_completion",
        "focus":          "tail_focus",
        "layer":          "block",
        "handle":         "irq_affinity",
        "actuated_modes": ["interrupt"],  # IRQ affinity directly affects the interrupt completion path only
        "explanation": (
            "Block-layer tail under IRQ completion path. Interrupt routing and "
            "block queue isolation may reduce scheduling-induced tail latency."
        ),
    },
    {
        "family":         "irq_completion",
        "focus":          "median_focus",
        "layer":          "uring",
        "handle":         "irq_coalescing",
        "actuated_modes": ["interrupt"],  # IRQ coalescing affects the IRQ-driven completion path only
        "explanation": (
            "uring-layer median overhead under IRQ path may be linked to interrupt "
            "coalescing (NVMe IRQ coalescing setting). "
            "Reducing coalescing increases IRQ frequency but lowers median latency."
        ),
    },
    {
        "family":         "irq_completion",
        "focus":          "tail_focus",
        "layer":          "uring",
        "handle":         "taskrun_policy",
        "actuated_modes": ["interrupt"],  # COOP_TASKRUN directly actuates interrupt path only
        "explanation": (
            "Completion-side task work surfacing (IORING_SETUP_COOP_TASKRUN, "
            "IORING_SETUP_TASKRUN_FLAG, IORING_SETUP_DEFER_TASKRUN) can affect how "
            "quickly completions become visible to the application context under IRQ "
            "completion paths. Tail latency may reflect deferred task-run scheduling."
        ),
    },
    {
        "family":         "irq_completion",
        "focus":          "median_focus",
        "layer":          "uring",
        "handle":         "taskrun_policy",
        "actuated_modes": ["interrupt"],  # COOP_TASKRUN directly actuates interrupt path only
        "explanation": (
            "Completion-side task-run policy (IORING_SETUP_COOP_TASKRUN et al.) "
            "affects steady-state completion delivery latency under non-IOPOLL paths."
        ),
    },

    # sqpoll_submission (S2): SQPOLL-thread submission and coordination
    {
        "family":         "sqpoll_submission",
        "focus":          "tail_focus",
        "layer":          "uring",
        "handle":         "placement_relation",
        "actuated_modes": ["sqpoll", "sqpoll_iopoll"],  # SQ thread exists only in sqpoll/sqpoll_iopoll; iopoll is unaffected
        "explanation": (
            "Relative placement between the user thread and the SQPOLL kernel thread "
            "(sq_thread_cpu + user-thread CPU pinning) can affect cross-core or "
            "cross-NUMA synchronization latency. Tail latency spikes are consistent "
            "with cache-line contention or scheduling interaction at core boundaries."
        ),
    },
    {
        "family":         "sqpoll_submission",
        "focus":          "median_focus",
        "layer":          "uring",
        "handle":         "placement_relation",
        "actuated_modes": ["sqpoll", "sqpoll_iopoll"],  # SQ thread exists only in sqpoll/sqpoll_iopoll; iopoll is unaffected
        "explanation": (
            "Systematic SQPOLL-thread / user-thread placement overhead raises median "
            "latency when threads share a core or span NUMA domains. "
            "Adjusting placement_relation (sq_thread_cpu vs. user-thread pinning) "
            "may reduce steady-state coordination cost."
        ),
    },
    {
        "family":         "sqpoll_submission",
        "focus":          "tail_focus",
        "layer":          "uring",
        "handle":         "sq_thread_idle",
        "actuated_modes": ["sqpoll", "sqpoll_iopoll"],  # sq_thread_idle is a SQPOLL-thread parameter; iopoll is unaffected
        "explanation": (
            "SQPOLL thread wakeup latency: when sq_thread_idle elapses the SQPOLL thread "
            "sleeps; the first I/O after idle triggers IORING_ENTER_SQ_WAKEUP, adding a "
            "kernel-wakeup round-trip to end-to-end latency. This manifests as an "
            "infrequent but high-magnitude tail spike on the first I/O of each burst."
        ),
    },
    {
        "family":         "sqpoll_submission",
        "focus":          "median_focus",
        "layer":          "uring",
        "handle":         "sq_thread_idle",
        "actuated_modes": ["sqpoll", "sqpoll_iopoll"],  # sq_thread_idle is a SQPOLL-thread parameter; iopoll is unaffected
        "explanation": (
            "SQPOLL thread sleep/wake transitions (sq_thread_idle) add median overhead "
            "when the thread goes idle between bursts; related to IORING_ENTER_SQ_WAKEUP "
            "and IORING_ENTER_SQ_WAIT behavior."
        ),
    },

    # user_space_submission (S1): user-space SQ submission
    # submit_batch (to_submit argument) is a valid S1 handle per Table C.1.
    # Whether it is admitted as a primary candidate depends on shared_families:
    # if ALL reference modes also use S1 (e.g. Case 2 where M_c- = {interrupt}),
    # shared_families will contain user_space_submission and the rule is skipped
    # dynamically by generate_candidates().  When M_c- does not include S1 modes
    # (e.g. RocksDB where M_c- = {sqpoll_iopoll}), the rule fires normally.
    {
        "family":         "user_space_submission",
        "focus":          "median_focus",
        "layer":          "uring",
        "handle":         "submit_batch",
        "actuated_modes": ["interrupt", "iopoll"],  # sqpoll/sqpoll_iopoll submit via SQ thread; only interrupt/iopoll call io_uring_enter directly
        "explanation": (
            "User-space SQ submission batch size (to_submit argument of "
            "io_uring_enter(2)). Affects per-enter submission amortisation for "
            "modes that enter the kernel via io_uring_enter (interrupt, iopoll). "
            "Primary candidate when M_c- does not include user_space_submission modes."
        ),
    },
    {
        "family":         "user_space_submission",
        "focus":          "tail_focus",
        "layer":          "uring",
        "handle":         "submit_batch",
        "actuated_modes": ["interrupt", "iopoll"],  # sqpoll/sqpoll_iopoll submit via SQ thread; only interrupt/iopoll call io_uring_enter directly
        "explanation": (
            "User-space SQ submission batch size (to_submit / io_uring_enter). "
            "Tail latency may be affected by submission batching under congested "
            "or bursty workloads on modes that use the user-space submission path."
        ),
    },

    # cross_family auxiliary (Table C.1, cross-family row)
    # ring_capacity affects all compared modes simultaneously and is therefore
    # not a family-specific confirmatory handle.  Always injected as an
    # auxiliary probe regardless of scope (see generate_candidates()).
    {
        "family":  "cross_family",
        "focus":   "tail_focus",
        "layer":   "uring",
        "handle":  "ring_capacity",
        "explanation": (
            "SQ/CQ ring sizing (entries at ring setup; cq_entries via "
            "IORING_SETUP_CQSIZE). Ring-full backpressure can cause tail latency "
            "spikes when the ring is undersized for the tested batch. "
            "Affects all compared modes; treated as a cross-family auxiliary probe "
            "rather than a family-specific confirmatory handle (Table C.1)."
        ),
    },
    {
        "family":  "cross_family",
        "focus":   "median_focus",
        "layer":   "uring",
        "handle":  "ring_capacity",
        "explanation": (
            "SQ/CQ ring capacity (entries / cq_entries). Undersized rings may "
            "introduce consistent per-IO overhead through CQ overflow handling. "
            "Cross-family auxiliary probe (Table C.1)."
        ),
    },

    # workload_theta auxiliary (Table C.2: workload-side auxiliary probe)
    # batch_size changes the operating point and is therefore treated as a secondary
    # scope/robustness probe rather than a primary confirmatory handle (§4.6, Table C.2).
    {
        "family":  "workload_theta",
        "focus":   "tail_focus",
        "layer":   "uring",
        "handle":  "batch_size",
        "explanation": (
            "Application-level I/O batch size (θ^work parameter, Table C.2). "
            "Larger batch sizes amortise per-IO fixed costs and may affect tail latency "
            "through queue depth / batching interaction. "
            "Treated as a workload-side auxiliary scope probe rather than a "
            "primary realization-side confirmatory handle (§4.6)."
        ),
    },
    {
        "family":  "workload_theta",
        "focus":   "median_focus",
        "layer":   "uring",
        "handle":  "batch_size",
        "explanation": (
            "Application-level I/O batch size (θ^work, Table C.2). "
            "Affects median latency through amortisation of submission overhead. "
            "Workload-side auxiliary probe; changes the operating point itself."
        ),
    },

    # sqpoll_iopoll_completion (C2b): SQPOLL-context polling completion
    # No dedicated handles in the current protocol scope.
    # sq_thread_cpu is covered by sqpoll_submission/placement_relation.
    # The family is retained in MODE_MECHANISMS and scope inference so that
    # sqpoll_iopoll_completion appears in the scope list, but generates no candidates.
]
