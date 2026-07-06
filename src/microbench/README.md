# Microbenchmark

Scripts for collecting the microbenchmark data used in §5.2 (Case 1) and §5.3 (Case 2).

`uring_bench` is a single binary that covers all experimental conditions.  
The `--min-complete <N>` argument controls the iopoll reaping threshold used in the Step 3 intervention (Case 1).
Baseline sweeps (Steps 0–2) omit this argument; the binary default of `min_complete=1` applies.

## Prerequisites

| Dependency | Check |
|------------|-------|
| `uring_bench` binary (built) | `ls src/microbench/uring_bench` |
| liburing | `pkg-config --modversion liburing` |
| NVMe device | recognized as a block device |
| sudo | required for iopoll / sqpoll modes |

See `environment/build-instructions.md` for build instructions.

## Device configuration (env.local)

Each sweep script reads `src/microbench/sweep/env.local`.
Copy the template and set your device before running:

```bash
cp src/microbench/sweep/env.local.example src/microbench/sweep/env.local
# edit: set DEV=/dev/nvme0n1
```

---

## Step 0 — Baseline sweep

Sweeps all modes × IO sizes × batch sizes for both read and write.
Run `warmup.sh` (TRIM + fio preconditioning) immediately before each sweep.

```bash
cd src/microbench/sweep

sudo ./warmup.sh               # uses DEV from env.local
./run_step0_sweep.sh /dev/nvme0n1 3 results/sweep_$(date +%Y%m%d_%H%M%S) 1 -1
```

Output: `results/sweep_<timestamp>/`

> Step 0 can also be run from the artifact root via `bash scripts/run/microbench_sweep.sh`. It reads `DEV` from `src/microbench/sweep/env.local` automatically; additional arguments are forwarded to `run_all_sweeps.sh`.

---

## Step 1 — ftrace comparison sweep

Alternates ftrace-off and ftrace-on rounds for Case 1 (128 KB write, batch=4)
and Case 2 (4 KB write, batch=32). A short warmup is inserted between rounds automatically.

```bash
cd src/microbench/sweep

# Case 1: 128 KB write, batch=4 (uthr=1, sqp=2)
sudo ./warmup.sh
./run_case1_step1_ftrace.sh /dev/nvme0n1 4 results/sweep_case1_$(date +%Y%m%d_%H%M%S)

# Case 2: 4 KB write, batch=32 (uthr=1, sqp=2)
sudo ./warmup.sh
./run_case2_step1_ftrace.sh /dev/nvme0n1 4 results/sweep_case2_$(date +%Y%m%d_%H%M%S)
```

Output: `results/sweep_case{1,2}_<timestamp>/`

---

## Step 3 — Intervention sweeps

### Case 1 — iopoll + min_complete intervention

Sweeps min_complete=1/2/4 for iopoll; other modes are fixed at min_complete=1.

```bash
cd src/microbench/sweep

sudo ./warmup.sh
./run_case1_step3_iopoll_interv.sh /dev/nvme0n1 4 results/sweep_case1_iopoll_interv_$(date +%Y%m%d_%H%M%S)
```

### Case 2 — sqpoll core placement intervention

Sweeps uthr/sqp core pairs: (1,1), (1,2), (1,24), (1,48).

```bash
sudo ./warmup.sh
./run_case2_step3_sqpoll_interv.sh /dev/nvme0n1 4 results/sweep_case2_sqpoll_interv_$(date +%Y%m%d_%H%M%S)
```

### Case 2 — iopoll + min_complete intervention

```bash
sudo ./warmup.sh
./run_case2_step3_iopoll_interv.sh /dev/nvme0n1 4 results/sweep_case2_iopoll_interv_$(date +%Y%m%d_%H%M%S)
```

Output: `results/sweep_case{1,2}_*_interv_<timestamp>/`

---

## Optional — Supplementary boundary case (§S7.2)

The 128 KB read / batch=4 condition is reported in Supplementary §S7.2 as a
catalog-coverage boundary: Step 0 and Step 1 are both valid, but no NVMe-side
intervention handle in the current catalog applies.

The collection script is in `src/microbench/sweep/optional_exploratory/`.
Collected data should go to `data/microbench/case_read_128_batch4/step1/`.

```bash
cd <artifact_root>

sudo src/microbench/sweep/warmup.sh   # uses DEV from env.local
bash src/microbench/sweep/optional_exploratory/run_case1_read_step1_ftrace.sh \
    /dev/nvme0n1 20 \
    data/microbench/case_read_128_batch4/step1
```
