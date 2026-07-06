# io_uring Latency Diagnostic Protocol — Step0 → Step3

Automated Python implementation of the diagnostic framework described in the paper
(§4–5 and §A–§B of the paper).

---

## Directory Structure

```
artifact/src/diagnostic_protocol/
├── config/
│   ├── params.json            # All threshold parameters (§4 primary thresholds)
│   └── params_appendix.json   # §A parameters (uncertainty-aware τ_p estimation, null-permutation calibration)
├── data/
│   ├── schema.py              # [Protocol core] ConditionKey, RunRecord, LayerRecord, InterventionRecord
│   │                          #   shared by all workloads (microbenchmark and RocksDB)
│   ├── loader.py              # [Microbenchmark loader] parsers for the per-round log/trace format;
│   │                          #   used as the baseline loader for microbenchmark data
│   └── rocksdb_loader.py      # [RocksDB loader] load_sweep_records / load_ftrace_records /
│                              #   load_min_complete_records / load_taskrun_policy_records;
│                              #   reads merged.csv sweep format; used by run_rocksdb.py
├── step0/
│   ├── pairwise.py            # Δ_abs, Δ_rel per (run, mode-pair, pct)
│   ├── reproducibility.py     # rho_rep, rho_sign, majority_sign, U0(θ)
│   ├── structure.py           # C/Z/D matrices, Φ(M+), mode structure label
│   └── attention.py           # I_med / I_tail indicators, S*_g group direction, pair + θ focus label
│   └── tau_estimator.py       # τ_p^{eff} estimation (uncertainty-aware / fixed / compare policies)
├── step1/
│   ├── validity.py            # K(θ), Invalid flag, U1
│   ├── support.py             # rho_sign_pc, M_hat, g_pc, G_c per layer
│   ├── structure.py           # Single-dominant / Split-support / Unresolved / Invalid
│   └── association_quality.py # Trace-measurement association quality (unmatched-rate diagnostics)
├── step2/
│   ├── scope.py               # Mode structure → mechanism family scope
│   ├── focus.py               # Attention label → percentile focus tags
│   ├── search_layer.py        # Layer support → search-layer set
│   ├── catalog.py             # Static handle catalog (family, knob, realization vocabulary)
│   └── candidates.py          # Admissible candidate tuples filtered against catalog
├── step3/
│   ├── validity.py            # K^(3)(θ): baseline ordering preservation at v0
│   ├── response_metrics.py    # R_c^(v), ΔR_c, R_cov_c per candidate
│   └── classification.py      # Step-3 label: Supported / Partially supported / Inconclusive / Invalid
├── report/
│   ├── markdown.py            # Per-θ Markdown report builder
│   └── json_export.py         # Structured JSON + CSV export
├── intermediate/              # Auto-generated outputs (.gitignore target)
├── run_diagnostic.py          # CLI entry point (microbenchmark: Step0–Step3)
└── run_rocksdb.py             # CLI entry point (RocksDB WAL: Step0 over all 36 θ summary, then Step0–Step3 for TARGET θ)
└── README.md                  # This file
```

Sensitivity sweep scripts are located in `scripts/sensitivity/`:

```
scripts/sensitivity/
├── run_full_sensitivity_sweep.py  # OFAT + 2D interaction sensitivity sweep (microbench + RocksDB)
└── generate_sensitivity_tables.py # Aggregate sweep outputs into summary tables
```

---

## Quick Start

All commands are run from the **`artifact/`** directory.

> For complete paper-case reproduction (Steps 0–3), use the convenience scripts: `bash scripts/reproduce/diagnostic.sh` (microbenchmark) or `bash scripts/reproduce/diagnostic_rocksdb.sh` (RocksDB).
> The commands below illustrate partial runs and development use.

### Step0 only (microbenchmark base sweep)

```bash
cd /path/to/artifact
source .venv/bin/activate

python src/diagnostic_protocol/run_diagnostic.py \
  --step0-dir data/microbench/step0_base_sweep \
  --steps 0 \
  --output-dir src/diagnostic_protocol/intermediate
```

### Step0 + Step1 + Step2 for Case 1 (write 128KB batch=4)

```bash
python src/diagnostic_protocol/run_diagnostic.py \
  --step0-dir data/microbench/step0_base_sweep \
  --step1-dir data/microbench/case1/step1 \
  --steps 0,1,2 \
  --theta write:128:4:1:2 \
  --output-dir src/diagnostic_protocol/intermediate
```

### Step0 + Step1 + Step2 for Case 2 (write 4KB batch=32)

```bash
python src/diagnostic_protocol/run_diagnostic.py \
  --step0-dir data/microbench/step0_base_sweep \
  --step1-dir data/microbench/case2/step1 \
  --steps 0,1,2 \
  --theta write:4:32:1:2 \
  --output-dir src/diagnostic_protocol/intermediate
```

### RocksDB WAL diagnostic (Step0 all-θ summary + Step0–Step3 for TARGET θ)

```bash
python src/diagnostic_protocol/run_rocksdb.py
```

Or via the convenience script:

```bash
bash scripts/reproduce/diagnostic_rocksdb.sh
```

---

## Outputs

All outputs are written to `--output-dir`:

| File | Description |
|------|-------------|
| `diagnostic_report.md` | Human-readable per-θ Markdown report (includes τ_p^{eff} metadata per θ) |
| `diagnostic_results.json` | Full structured JSON with all intermediate values |
| `step0_compare.csv` | Comparison of fixed vs uncertainty_aware τ per θ (`--tau-policy compare` only) |

---

## Configuration

Primary thresholds are in `config/params.json`. Supplementary §S1–§S2 calibration parameters (uncertainty-aware τ_p^{eff} estimation and null-permutation structure calibration) are in `config/params_appendix.json`, loaded automatically alongside `params.json`.

### `config/params.json` — paper §4 primary thresholds

| Parameter | Default | Description |
|-----------|---------|-------------|
| `diff_metric` | `"abs"` | Threshold metric for Step0/Step1 admission gate. Paper primary: `"abs"` (`\|Δ\| ≥ τ_p`). `"rel"`: relative gap. `"both"`: both criteria must be satisfied. Override via `--diff-metric` |
| `tau_p` | `{"50":1,...,"99.9":10}` | Per-percentile absolute threshold τ_p^{base} (μs); also serves as the floor for τ_p^{eff} |
| `tau_rep` | `0.6` | Reproducibility-frequency threshold. Step0: U0 admission gate (rho_rep ≥ tau_rep). Step1/Step3: preservation validity gate (K ≤ 1 − tau_rep). Step1: layer-support sign-consistency gate (rho_sign_pa ≥ tau_rep) |
| `omega_p` | `{"50":1.0,"90":0.5,"95":0.5,"99":1.0,"99.9":0.24}` | Percentile weights applied in Step0 mode-structure scoring (C/Z matrices), Step1 G_a layer-support aggregation, and Step3 response aggregation |
| `tau_G` | `0.5` | Minimum G_a for a layer to be considered strong (τ_G(θ) in §A.6.3) |
| `tau_delta_G` | `0.2` | Minimum gap between rank-1 and rank-2 G_a for Single-dominant (τ_ΔG(θ) in §A.6.3) |
| `tau_R` | `0.10` | Minimum R_c^(v) for a handle value to count as meaningful reduction (Step 3 §A.7.2) |
| `tau_delta_R` | `0.15` | Minimum ΔR_c for the intervention to be considered diagnostically active (Step 3 §A.7.2) |
| `tau_cov` | `0.30` | Minimum R_cov_c for the Supported label (Step 3 §A.7.2) |

### `config/params_appendix.json` — §S1–§S2 calibration parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `tau_policy` | `"uncertainty_aware"` | τ_p estimation policy: `"fixed"` (use tau_p as-is), `"uncertainty_aware"` (τ_p^{eff} per §S1), `"compare"` (run both). Override via `--tau-policy` |
| `tau_resolution_floor` | `{"50":0,...}` | Per-percentile τ_p^{res}: measurement-resolution floor (§S1) |
| `tau_pooled_grouping` | `"op_pct"` | Grouping unit for pooled baseline: `"op_pct"` (same op × pct) or `"global"` (§S1) |
| `phi_null_B` | `1000` | Null permutation replicates for τ_Φ / τ_ΔΦ calibration (§S2). Set to 0 to disable |
| `phi_null_quantile_beta` | `0.95` | Upper quantile of null Φ_max distribution for τ_Φ (§S2) |
| `delta_null_quantile_beta_delta` | `0.90` | Upper quantile of null ΔΦ distribution for τ_ΔΦ (§S2) |
| `phi_floor` | `0.0` | Practical lower bound for τ_Φ regardless of null calibration |
| `delta_floor` | `0.0` | Practical lower bound for τ_ΔΦ regardless of null calibration |
| `phi_random_seed` | `null` | Random seed for null permutation reproducibility. `null` = non-deterministic |

### Fixed implementation constants (not configurable)

| Constant | Value | Description |
|----------|-------|-------------|
| `tau_min_runs_for_local` | `5` | Min runs required to use local IQR-based uncertainty term; below this, falls back to pooled or template (§S1) |
| tie resolution policy | `"non_reproducible"` | Default tie resolution for majority-sign. Override via `--tie-handling` CLI flag |

---

## Input Data Formats

### Base-exp raw logs (`--step0-dir`)
- Filename: `round_{N}_op_{op}__mode_{mode}__bs_{bs}KB__batch_{b}__total_{t}MB__uthr{u}__sqp{s}__{ts}.log`
- Key fields parsed: `p50`, `p90`, `p95`, `p99`, `p99.9` (μs), `throughput=... MiB/s`

### Case-exp logs (`--step1-dir`)
- `ftrace_off_round_{N}_op_...log` — odd rounds (1,3,...,19) — ftrace disabled
- `ftrace_on_round_{N}_op_...log` — even rounds (2,4,...,20) — ftrace enabled
- Per-mode trace directories: `ftrace_on_round_{N}_mode_{mode}_ftrace_results_{ts}.trace/`
  - Contains `uring_latency_distribution.txt`, `block_latency_direct_distribution.txt`, `block_latency_remote_distribution.txt`, `nvme_latency_distribution.txt`

### Trace histogram format
Linear-bucket section in `*_latency_distribution.txt` (example from Case 1, 10 μs buckets):
```
{ lat: ~ 20-29 } hitcount:      16599
{ lat: ~ 30-39 } hitcount:      90072
{ lat: ~ 40-49 } hitcount:     132658
```
Bucket width varies by case (set at recording time):
- **Case 1** (write 128KB batch=4): 10 μs buckets, range 0–2000 μs
- **Case 2** (write 4KB batch=32): 2 μs buckets, range 0–500 μs
- **RocksDB WAL**: 10 μs buckets, range 0–2000 μs

Percentiles are approximated via **linear interpolation within each bucket**.

> ⚠️ **Approximation note**: Trace histogram percentiles use linear bucket interpolation, which is an approximation of the per-IO reconstructed percentile used in the paper. Accuracy depends on the distribution shape within each bucket. Use per-round histogram data (even-numbered rounds) for the highest accuracy.

---

## Step Descriptions

### Step0: Reproducible Mode Difference Observation

Uses per-round raw logs from the base_exp sweep to identify mode pairs with statistically reproducible latency differences.

Key outputs:
- **U0(θ)**: set of (mode_a, mode_b, percentile) triples with `rho_rep >= tau_rep`
- **Mode structure**: C/Z/D matrices → Φ(M+) maximisation → `one-vs-all` / `subset-dominant` / `mixed-weak`
- **Attention label**: `Median-only` / `Tail-only` / `uniform` / `Sign-flip`

### Step1: Layer Support Analysis

Uses per-round case_exp ftrace measurements to quantify per-layer contribution.

Key outputs:
- **K(θ)**: reproducibility degradation under ftrace overhead; Invalid when K > 1 − tau_rep
- **G_a(θ)** per layer: weighted layer support score ∈ [0,1]
- **Layer structure**: `Single-dominant(layer)` / `Split-support` / `Unresolved` / `Invalid`

### Step2: Candidate Mechanism Set

Combines Step0 and Step1 results to produce admissible mechanism candidates.

Key outputs:
- **Scope**: mechanism families derived from mode structure + M+
- **Focus**: percentile regime tags from attention label
- **Search layers**: from layer support structure
- **C_adm(θ)**: set of candidates; each represented as `(f, M_c^+, M_c^-, h_c)` — mechanism family, affected mode set (target/slower side), reference mode set, and associated intervention handle

### Step3: Intervention-Based Verification

Uses intervention sweep data to verify each Step2 candidate by measuring how the mode gap changes as a handle value is varied from its baseline.

Key outputs:
- **K^(3)(θ)**: baseline ordering preservation check at baseline handle value v0; labeled **Invalid** if the Step-0 phenomenon is not preserved under the intervention procedure
- **R_c^(v)(θ)**: normalized reduction response per tested handle value v; positive = gap reduced
- **ΔR_c**: response span (max_v R_c^(v) − min_v R_c^(v) over all tested handle values)
- **R_cov_c**: fraction of admitted tuples showing meaningful reduction (≥ τ_R)
- **Step3 label** per candidate: `Supported` / `Partially supported` / `Refuted` / `Inconclusive` / `Invalid`
  (thresholds τ_R, τ_ΔR, τ_cov defined in `config/params.json`; formal rules in Appendix §A.7)

---

> For expected outputs per case, see the top-level [README](../../README.md) or the pre-generated `analysis/caseN/diagnostic_report.md`.

---

## Implementation Notes

**Majority-sign tie resolution** (`--tie-handling`):
The `tie_handling` parameter controls what happens when the majority-sign vote for a (mode_a, mode_b, percentile) triple is tied. Default: `"non_reproducible"`.

| Value | Behaviour |
|-------|-----------|
| `"non_reproducible"` | Tie → sign=0, treated as non-reproducible (safe default) |
| `"positive"` | Tie → sign=+1 |
| `"negative"` | Tie → sign=-1 |
| `"skip"` | Tie → triple excluded from U0 entirely |

**τ_p^{eff} uncertainty term b_p(θ)** (`tau_policy=uncertainty_aware`):
The paper (§S1) describes b_p(θ) as a "bootstrap/variability-aware uncertainty term."
The current implementation approximates b_p(θ) as the **IQR (Q3 − Q1) of per-run latencies across same-condition runs**, taking the maximum IQR across all modes present under θ at percentile p.

- **Why IQR**: IQR is a robust, always-available proxy for same-condition spread; it requires no resampling and is stable with as few as `tau_min_runs_for_local` (default 5) runs.
- **Relationship to paper**: The paper formula `τ_p^{eff} = max(τ_p^{base}, b_p, τ_p^{res})` is implemented directly. The IQR-based b_p is the simplified instantiation.
- **Fallback hierarchy**: (1) local IQR if n_runs ≥ `tau_min_runs_for_local`; (2) pooled baseline IQR (75th pct across same op × pct); (3) template default (`tau_p`).
- **low_confidence_flag**: set when n_runs < `tau_min_runs_for_local × 2`, even if Level 1 estimation succeeds, indicating the estimate may be noisy.

---

## Adapting to a New Workload

`schema.py` defines the shared data model (`RunRecord`, `LayerRecord`, etc.) and `step0/`–`step3/` implement the protocol logic.  Neither needs modification for a new workload. The only parts that are workload-specific are:

| What to implement | Where | Notes |
|---|---|---|
| **Loader** | new file under `data/` | Read your data source → populate `RunRecord` / `LayerRecord` / `InterventionRecord`. See `data/loader.py` (microbenchmark per-round logs) and `data/rocksdb_loader.py` (RocksDB merged.csv sweep format) as reference implementations. |
| **Mode name aliases** | loader / entry script | Map workload-specific mode names to canonical names: `interrupt`, `sqpoll`, `iopoll`, `sqpoll_iopoll`. |
| **`ConditionKey` field mapping** | loader / entry script | Define what `op`, `bs_kb`, `batch`, `uthr`, `sqp` represent in your workload. Fields can be repurposed (e.g., RocksDB uses `sqp` to store `value_size_kb`). |
| **`tau_p` scale** | `config/params.json` or entry script | Default values assume µs-scale microbenchmark latency. Scale up proportionally for workloads with higher absolute latency (e.g., RocksDB WAL uses ×100 values). |
