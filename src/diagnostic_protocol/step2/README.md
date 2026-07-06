# Step 2 — Candidate Generation

Step 2 generates the set of admissible intervention candidates by intersecting
three protocol-derived dimensions:

| Dimension | Source module | Description |
|-----------|--------------|-------------|
| Mechanism family scope | `scope.py` | Which io_uring kernel mechanism families (S1/S2/C1/C2a/C2b) are implicated given the Step 0 mode-structure result |
| Latency focus | `focus.py` | Whether the Step 0 attention analysis indicates median or tail latency emphasis |
| Search layer | `search_layer.py` | Which instrumentation/tracing layer (uring / block / nvme) the Step 1 layer-support result points to |

Each combination of (family, focus, layer) is matched against the **Intervention
Handle Catalog** (`catalog.py`) to produce the ranked candidate list.

---

## Intervention Handle Catalog (`catalog.py`)

`catalog.py` is the **user-editable knowledge base** for Step 2.
It defines which intervention handles are plausible candidates for each (mechanism family, focus, layer) combination.

The catalog is io_uring-specific for this paper.
To adapt Step 2 to a different system, `catalog.py` is the only Step 2 file that needs to change.
Adapting the full diagnostic protocol to a different system would also require updating `data/schema.py` (the `MODES` and `LAYERS` constants) and the Step 0 / Step 1 modules, which are implemented against the io_uring mode and layer vocabulary.

### Rule format

Each rule in `CANDIDATE_RULES` is a Python dict:

```python
{
    "family":         "<family_alias>",   # mechanism family (see below)
    "focus":          "<focus_tag>",      # "tail_focus" or "median_focus"
                                          #   (write one rule per tag; "uniform" attention fires both)
    "layer":          "<layer_tag>",      # "uring", "block", or "nvme"
                                          #   (write one rule per layer when a handle spans multiple)
    "handle":         "<handle_name>",    # intervention knob / parameter name
    "actuated_modes": ["<mode>", ...],    # optional — modes directly actuated
    "explanation":    "<rationale>",      # appears verbatim in diagnostic report
}
```

A rule fires when all three of (family, focus, layer) match the protocol's inferred values for the current theta condition. Multiple rules for the same `(family, target_modes, reference_modes, handle)` core are deduplicated; evidence tags from all matching rules are merged.

### `actuated_modes` (optional)

When a handle only actuates a proper subset of the candidate's target modes, list those modes in `actuated_modes`. Step 3 will then compute a "local readout" restricted to those modes in addition to the full-set response profile, improving interpretability for asymmetric interventions.

Omit `actuated_modes` when the handle actuates all target modes equally.

### Mechanism family aliases

| Alias | Paper label | Modes involved |
|-------|-------------|----------------|
| `user_space_submission` | S1 | interrupt, iopoll |
| `sqpoll_submission` | S2 | sqpoll, sqpoll_iopoll |
| `irq_completion` | C1 | interrupt, sqpoll |
| `iopoll_completion` | C2a | iopoll |
| `sqpoll_iopoll_completion` | C2b | sqpoll_iopoll |
| `cross_family` | (Appendix C — auxiliary, cross-family row) | all modes — handle affects all compared modes |
| `workload_theta` | (auxiliary — workload-side probe, outside Appendix C catalog) | all modes — handle changes the operating point |

`cross_family` and `workload_theta` are **auxiliary pseudo-families**: they are always injected regardless of scope inference, and their candidates are displayed separately from primary family candidates.

### Adding a new handle

1. Open `step2/catalog.py`.
2. Append one or more rule dicts to `CANDIDATE_RULES`.  A single handle typically has two rules (one for `tail_focus`, one for `median_focus`) and may have additional rules for different layers (`uring`, `block`, `nvme`).
3. If the handle actuates only a subset of modes, add `"actuated_modes"`.
4. Re-run `run_diagnostic.py` — the new handle will appear in Step 2 candidates whenever the family/focus/layer combination is matched.

### Removing or deactivating a handle

Delete (or comment out) the corresponding rule dict in `CANDIDATE_RULES`.

### Adding a new mechanism family

1. Add the new family name to `MODE_MECHANISMS` in `step2/scope.py`, mapping it to the io_uring modes that realize it.
2. Add the family to `FAMILY_ORDER` in `step2/catalog.py` with an appropriate priority value.
3. Add rules referencing the new family to `CANDIDATE_RULES`.

---

## Module overview

| File | Role |
|------|------|
| `catalog.py` | **User-editable.** Intervention handle catalog (`CANDIDATE_RULES`, `FAMILY_ORDER`, `AUX_FAMILIES`) |
| `scope.py` | Protocol logic: map Step 0 mode-structure result → mechanism family scope |
| `focus.py` | Protocol logic: map Step 0 attention label → latency focus tags |
| `search_layer.py` | Protocol logic: map Step 1 layer-support label → search layers |
| `candidates.py` | Algorithm: generate and deduplicate candidate tuples from the above |
