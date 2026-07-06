# RocksDB WAL io_uring Plugin

## Directory Structure

```
src/rocksdb/
├── plugin/                              # Custom WAL filesystem plugins
│   ├── direct_wal_fs/                   #   O_DIRECT + pwrite/fsync implementation
│   ├── uring_wal_fs/                    #   O_DIRECT + io_uring implementation
│   └── plugin_sanity/                   #   Phase 0 correctness check (plugin invocation verification)
├── wal_bench.cc                           #   Baseline / sweep binary (§5.4)
├── wal_bench_mincomp.cc                   #   Intervention: min_complete (Step 3)
├── wal_bench_taskrun.cc                   #   Intervention: taskrun_policy (Step 3)
└── sweep/                                 #   WAL sweep scripts
    ├── run_step0_sweep.sh                 #   Step 0 baseline sweep
    ├── run_step1_ftrace.sh                #   Step 1 ftrace comparison sweep
    ├── run_step3_min_complete_interv.sh   #   Step 3: min_complete intervention
    ├── run_step3_taskrun_policy_interv.sh #   Step 3: taskrun_policy intervention
    ├── ftrace_hist_start.sh
    └── ftrace_hist_clear.sh
```

## Prerequisites

| Dependency | Check |
|------------|-------|
| RocksDB v10.10.1 (built and installed) | `ls $ROCKSDB_LIB/librocksdb.a` |
| liburing | `pkg-config --modversion liburing` |
| libtbb | `dpkg -l libtbb-dev` or `rpm -q tbb-devel` |
| g++ (C++20) | `g++ --version` (GCC ≥ 10 recommended) |

> **RocksDB source tree is not required.**
> All `#include` directives use the public API (`rocksdb/db.h` etc.), so only the installed `librocksdb.a` and `include/` from `cmake --install` are needed.
>
> See `environment/build-instructions.md` for RocksDB build instructions.

## Environment Variables

All build scripts require these two variables:

| Variable | Meaning | Typical value |
|----------|---------|---------------|
| `ROCKSDB_INCLUDE` | Directory containing `rocksdb/db.h` | `<install-prefix>/include/` |
| `ROCKSDB_LIB` | Directory containing `librocksdb.a` | `<install-prefix>/lib/` |

```bash
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j$(nproc)
cmake --install build --prefix /path/to/install

export ROCKSDB_INCLUDE=/path/to/install/include
export ROCKSDB_LIB=/path/to/install/lib
```

Plugin-internal headers (`rocksdb/plugin/uring_wal_fs/uring_wal_fs.h` etc.) are resolved via `-I<artifact_root>/src`, which the build scripts set automatically.

## Build

```bash
# Run from artifact root
export ROCKSDB_INCLUDE=/path/to/install/include
export ROCKSDB_LIB=/path/to/install/lib

make -C src/rocksdb wal_bench            # baseline / sweep binary
make -C src/rocksdb wal_bench_mincomp   # Step 3: min_complete intervention
make -C src/rocksdb wal_bench_taskrun   # Step 3: taskrun_policy intervention
```

Dry-run check:

```bash
src/rocksdb/wal_bench --dry-run
```

## Running the Sweeps

All scripts must be run from the **artifact root**. An NVMe device and sudo are required.

### Device configuration (env.local)

```bash
cp src/rocksdb/sweep/env.local.example src/rocksdb/sweep/env.local
# edit: set DEV=/dev/nvme0n1
```

### Step 0 — Baseline sweep (input for §5.4)

Measures WAL write latency across all modes (interrupt / sqpoll / iopoll / sqpoll_iopoll).
Device initialization (TRIM → mkfs.xfs → mount) runs automatically.

```bash
sudo src/rocksdb/sweep/run_step0_sweep.sh \
    --bin src/rocksdb/wal_bench \
    --device /dev/nvme0n1
```

Output: `results/sweep_<timestamp>/`

> Step 0 can also be run from the artifact root via `bash scripts/run/rocksdb_wal_sweep.sh`.
> It reads `DEV` and `BIN` from `src/rocksdb/sweep/env.local` automatically; additional arguments are forwarded to `run_step0_sweep.sh`.

### Step 1 — ftrace comparison sweep (ftrace input for §5.4)

Alternates ftrace-off and ftrace-on rounds (4 rounds by default).

```bash
sudo src/rocksdb/sweep/run_step1_ftrace.sh \
    --bin src/rocksdb/wal_bench \
    --device /dev/nvme0n1
```

Output: `results/rocksdb_wal_ftrace_<timestamp>/`

### Step 3 — Intervention sweeps (input for §5.4 interventions)

**min_complete intervention:**

```bash
make -C src/rocksdb wal_bench_mincomp
sudo src/rocksdb/sweep/run_step3_min_complete_interv.sh \
    --bin src/rocksdb/wal_bench_mincomp \
    --device /dev/nvme0n1
```

Output: `results/rocksdb_interv_min_complete_<timestamp>/`

**taskrun_policy intervention:**

```bash
make -C src/rocksdb wal_bench_taskrun
sudo src/rocksdb/sweep/run_step3_taskrun_policy_interv.sh \
    --bin src/rocksdb/wal_bench_taskrun \
    --device /dev/nvme0n1
```

Output: `results/rocksdb_interv_taskrun_policy_<timestamp>/`

## plugin_sanity/

`plugin_sanity/` contains a Phase 0 correctness check that verifies the WAL plugin
is actually invoked by RocksDB (counter verification and read-back test).
This is independent of the paper's sweep experiments.

| Binary | Purpose |
|--------|---------|
| `phase0_sanity` | Plugin invocation check (CounterFS wrapper, unit + RocksDB test modes) |

Build:

```bash
export ROCKSDB_INCLUDE=/path/to/install/include
export ROCKSDB_LIB=/path/to/install/lib
bash src/rocksdb/plugin/plugin_sanity/build_phase0.sh
```
