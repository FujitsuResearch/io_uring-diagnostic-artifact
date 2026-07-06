#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  sudo ./run_step1_ftrace.sh \
      --bin /path/to/wal_bench \
      --device /dev/nvme0n1 \
      [OPTIONS]

RocksDB WAL Step-1 controlled comparison sweep.
Fixed condition: batch_size=16, threads=8, value_size=16384 (16 KB), sync=false.
Modes: uring, uring_iopoll, uring_sqpoll, uring_sqpoll_iopoll.

Alternates between Block A (ftrace off) and Block B (ftrace on), one round each.
Per-mode histogram snapshots are saved immediately after each mode measurement in Block B.

Required:
  --bin PATH          path to wal_bench binary
  --device DEV        NVMe block device (e.g., /dev/nvme0n1)

Optional:
  --mount DIR         WAL device mount point        (default: /mnt/rocksdb_wal)
  --wal-dir DIR       WAL directory inside mount    (default: <mount>/wal)
  --db-path DIR       tmpfs DB base path            (default: /mnt/tmpfs_rocksdb/rocksdb_db)
  --rounds N          number of sweep rounds        (default: 4)
  --batches N         batches per thread per mode   (default: 2000)
  --sqpoll-cpu N      pin sqpoll kthread to CPU N   (default: 24)
  --affinity N        worker CPU affinity base      (default: 1)
  --base-seed N       RNG seed base                 (default: 2000)
  --out-dir DIR       output directory              (default: ./results/rocksdb_wal_ftrace_YYYYMMDD_HHMMSS)
  --skip-device-init  skip TRIM/mkfs/mount
  --skip-tmpfs        skip tmpfs creation
  --dry-run           print invocations without executing

Output layout:
  OUT_DIR/
    metadata.txt
    _progress.txt
    ftrace_off_round_N_mode_M_TIMESTAMP.{csv,log}
    ftrace_on_round_N_mode_M_TIMESTAMP.{csv,log}
    ftrace_on_round_N_mode_M_ftrace_results_TIMESTAMP.trace/
      uring_latency_distribution.txt
      block_latency_remote_distribution.txt
      block_latency_direct_distribution.txt
      nvme_latency_distribution.txt
      uring_pairing_hist.txt  block_remote_pairing_hist.txt  ...
    ftrace_off_control_start_round_N_TIMESTAMP.{csv,log}
    ftrace_off_control_end_round_N_TIMESTAMP.{csv,log}

Note:
  - Device init (TRIM, mkfs) and ftrace require root. Use sudo.
  - WAL dir is cleaned at the start of each round.
  - ftrace helpers (stop/save) are shared with src/microbench/ftrace/.
USAGE
}

# ---------------------------------------------------------------------------
# Load local environment (device path etc.) — gitignored, not committed
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.local
[[ -f "${SCRIPT_DIR}/env.local" ]] && source "${SCRIPT_DIR}/env.local"

# Defaults
# ---------------------------------------------------------------------------
BIN=""
DEVICE="${DEVICE:-}"
MOUNT_POINT="/mnt/rocksdb_wal"
WAL_DIR=""
DB_PATH="/mnt/tmpfs_rocksdb/rocksdb_db"
N_ROUNDS=4
BATCHES_PER_THREAD=2000
SQPOLL_CPU=24
AFFINITY=1
BASE_SEED=2000
OUT_DIR=""
SKIP_DEVICE_INIT=false
SKIP_TMPFS=false
DRY_RUN=false

# Fixed condition
BATCH_SIZE=16
THREADS=8
VALUE_SIZE=16384

# Control run (lightweight: default mode, small batch, single thread)
CTRL_BATCHES=100

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

if [[ ${1:-} == "-h" || ${1:-} == "--help" || $# -lt 1 ]]; then
  usage
  exit 0
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bin)               BIN="$2";               shift 2 ;;
    --device)            DEVICE="$2";            shift 2 ;;
    --mount)             MOUNT_POINT="$2";       shift 2 ;;
    --wal-dir)           WAL_DIR="$2";           shift 2 ;;
    --db-path)           DB_PATH="$2";           shift 2 ;;
    --rounds)            N_ROUNDS="$2";          shift 2 ;;
    --batches)           BATCHES_PER_THREAD="$2"; shift 2 ;;
    --sqpoll-cpu)        SQPOLL_CPU="$2";        shift 2 ;;
    --affinity)          AFFINITY="$2";          shift 2 ;;
    --base-seed)         BASE_SEED="$2";         shift 2 ;;
    --out-dir)           OUT_DIR="$2";           shift 2 ;;
    --skip-device-init)  SKIP_DEVICE_INIT=true;  shift ;;
    --skip-tmpfs)        SKIP_TMPFS=true;        shift ;;
    --dry-run)           DRY_RUN=true;           shift ;;
    -h|--help)           usage; exit 0 ;;
    *) echo "[error] Unknown option: $1" >&2; exit 1 ;;
  esac
done

# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

if [[ -z "$BIN" ]]; then
  echo "[error] --bin is required" >&2; exit 1
fi
if [[ -z "$DEVICE" ]]; then
  echo "[error] --device is required" >&2; exit 1
fi
if ! $DRY_RUN && [[ ! -x "$BIN" ]]; then
  echo "[error] Binary not found or not executable: $BIN" >&2; exit 1
fi

if [[ -z "$WAL_DIR" ]]; then
  WAL_DIR="${MOUNT_POINT}/wal"
fi
if [[ -z "$OUT_DIR" ]]; then
  OUT_DIR="$(pwd)/results/rocksdb_wal_ftrace_$(date +%Y%m%d_%H%M%S)"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# MICROBENCH_FTRACE_DIR="$(cd "${SCRIPT_DIR}/../../microbench/ftrace" && pwd)"

FTRACE_START="${SCRIPT_DIR}/ftrace_hist_start.sh"
FTRACE_CLEAR="${SCRIPT_DIR}/ftrace_hist_clear.sh"
# FTRACE_STOP="${ST_URING_DIR}/ftrace_hist_stop.sh"
# FTRACE_SAVE="${ST_URING_DIR}/ftrace_hist_save.sh"
FTRACE_STOP="${SCRIPT_DIR}/ftrace_hist_stop.sh"
FTRACE_SAVE="${SCRIPT_DIR}/ftrace_hist_save.sh"


for f in "$FTRACE_START" "$FTRACE_CLEAR" "$FTRACE_STOP" "$FTRACE_SAVE"; do
  if [[ ! -f "$f" ]]; then
    echo "[error] Helper not found: $f" >&2; exit 1
  fi
done

mkdir -p "$OUT_DIR"
PROGRESS_LOG="$OUT_DIR/_progress.txt"

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$PROGRESS_LOG"
}

# ---------------------------------------------------------------------------
# Print config
# ---------------------------------------------------------------------------
log "================================================================"
log "  run_step1_ftrace.sh"
log "================================================================"
log "  binary        : $BIN"
log "  device        : $DEVICE"
log "  wal-dir       : $WAL_DIR"
log "  db-path       : $DB_PATH"
log "  rounds        : $N_ROUNDS (alternating ftrace off/on)"
log "  condition     : bs=$BATCH_SIZE, th=$THREADS, vs=$((VALUE_SIZE/1024))KB, sync=false"
log "  batches/thr   : $BATCHES_PER_THREAD"
log "  sqpoll-cpu    : $SQPOLL_CPU"
log "  affinity base : $AFFINITY"
log "  base-seed     : $BASE_SEED"
log "  out-dir       : $OUT_DIR"
log "  dry-run       : $DRY_RUN"
log "================================================================"

# ---------------------------------------------------------------------------
# Device / tmpfs setup (reuse run_step0_sweep.sh patterns)
# ---------------------------------------------------------------------------

if ! $SKIP_DEVICE_INIT; then
  log "PHASE 0: Device initialization"
  if [[ ! -b "$DEVICE" ]]; then
    log "[error] $DEVICE is not a block device"; exit 1
  fi
  DEVICE_REAL="$(realpath "$DEVICE")"
  if mount | grep -qE "^${DEVICE_REAL}( |p)"; then
    sudo umount "$MOUNT_POINT" 2>/dev/null || sudo umount -f "$MOUNT_POINT" 2>/dev/null || true
  fi
  if ! $DRY_RUN; then
    sudo blkdiscard "$DEVICE"; sleep 2
    sudo mkfs.xfs -f "$DEVICE" > /dev/null 2>&1
    sudo mkdir -p "$MOUNT_POINT"
    sudo mount -o noatime,nodiratime "$DEVICE" "$MOUNT_POINT"
    CURRENT_USER="$(id -un)"
    sudo chown "${CURRENT_USER}:${CURRENT_USER}" "$MOUNT_POINT"
    sudo chmod 755 "$MOUNT_POINT"
    mkdir -p "$WAL_DIR"
    dd if=/dev/zero of="${MOUNT_POINT}/warmup.bin" bs=1M count=1024 conv=fdatasync \
      2>&1 | grep -E 'copied|records' | sed 's/^/  /' || true
    rm -f "${MOUNT_POINT}/warmup.bin"; sync
    log "PHASE 0: Device initialization complete"
  else
    log "[dry-run] blkdiscard + mkfs.xfs + mount + warmup"
  fi
fi

if ! $SKIP_TMPFS; then
  log "PHASE 1: tmpfs setup"
  if ! $DRY_RUN; then
    if mountpoint -q /mnt/tmpfs_rocksdb 2>/dev/null; then
      sudo umount /mnt/tmpfs_rocksdb 2>/dev/null || true
    fi
    sudo mkdir -p /mnt/tmpfs_rocksdb
    sudo mount -t tmpfs -o size=16G tmpfs /mnt/tmpfs_rocksdb
    CURRENT_USER="$(id -un)"
    sudo chown "${CURRENT_USER}:${CURRENT_USER}" /mnt/tmpfs_rocksdb
    log "PHASE 1: tmpfs ready"
  else
    log "[dry-run] tmpfs mount"
  fi
fi

# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------
cat > "$OUT_DIR/metadata.txt" <<EOF
Experiment Metadata: run_step1_ftrace.sh
=====================================================
Binary:            $BIN
Device:            $DEVICE
WAL directory:     $WAL_DIR
DB path (tmpfs):   $DB_PATH

Fixed condition:   batch_size=$BATCH_SIZE, threads=$THREADS, value_size=${VALUE_SIZE}B ($(( VALUE_SIZE/1024 )) KB)
Modes:             uring, uring_iopoll, uring_sqpoll, uring_sqpoll_iopoll
sync:              false (wo.sync=false — async WAL, typical production default)
Batches/thread:    $BATCHES_PER_THREAD
sqpoll CPU:        $SQPOLL_CPU
Affinity base:     $AFFINITY
Base seed:         $BASE_SEED
Rounds:            $N_ROUNDS (alternating ftrace off/on per round)

Purpose:           Step-1 layer-support analysis for sweep_20260424_220153
                   Condition selected: bs=16, th=8, vs=16KB
                   Step-0 result:      one-vs-all, fast-dominant({uring_sqpoll_iopoll})
                   Phi=0.1114, DeltaPhi=0.0531, |U0|=27

Timestamp:         $(date)
Host:              $(hostname)
Kernel:            $(uname -r)
EOF
log "metadata.txt written"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Track ftrace state for cleanup
FTRACE_ACTIVE=0

cleanup_ftrace() {
  if [[ $FTRACE_ACTIVE -eq 1 ]]; then
    log "[warn] Cleaning up ftrace on exit"
    "$FTRACE_STOP" "$DEVICE" "$OUT_DIR/_cleanup_ftrace.trace" || true
    FTRACE_ACTIVE=0
  fi
}
trap cleanup_ftrace EXIT

modes=(uring uring_iopoll uring_sqpoll uring_sqpoll_iopoll)

run_benchmark() {
  # run_benchmark <mode> <csv_out> <log_out> [extra_args...]
  local mode="$1"
  local csv_out="$2"
  local log_out="$3"
  shift 3

  if $DRY_RUN; then
    log "[dry-run] $BIN --systems $mode --batch-sizes $BATCH_SIZE --value-sizes $VALUE_SIZE --threads $THREADS --batches-per-thread $BATCHES_PER_THREAD --sqpoll-cpu $SQPOLL_CPU --affinity $AFFINITY --output $csv_out $*"
    return 0
  fi

  "$BIN" \
    --systems            "$mode" \
    --batch-sizes        "$BATCH_SIZE" \
    --value-sizes        "$VALUE_SIZE" \
    --threads            "$THREADS" \
    --batches-per-thread "$BATCHES_PER_THREAD" \
    --seed               "$1" \
    --repeats            1 \
    --wal-dir            "$WAL_DIR" \
    --db-path            "$2" \
    --affinity           "$AFFINITY" \
    --sqpoll-cpu         "$SQPOLL_CPU" \
    --output             "$csv_out" \
    >"$log_out" 2>&1 || {
      log "[error] Benchmark failed for mode=$mode (see $log_out)"
      return 1
    }
}

run_control() {
  # Control: default mode, lightweight
  local prefix="$1"
  local seed="$2"
  local db_tag="$3"
  local ts; ts="$(date +%Y%m%d_%H%M%S)"
  local csv_out="$OUT_DIR/${prefix}control_${ts}.csv"
  local log_out="$OUT_DIR/${prefix}control_${ts}.log"

  log "  control run (default, bs=8, th=1, vs=4KB) …"
  if $DRY_RUN; then
    log "[dry-run] $BIN --systems default --batch-sizes 8 --value-sizes 4096 --threads 1 --batches-per-thread $CTRL_BATCHES --output $csv_out"
    return 0
  fi
  "$BIN" \
    --systems            "default" \
    --batch-sizes        "8" \
    --value-sizes        "4096" \
    --threads            "1" \
    --batches-per-thread "$CTRL_BATCHES" \
    --seed               "$seed" \
    --repeats            1 \
    --wal-dir            "$WAL_DIR" \
    --db-path            "${DB_PATH}_${db_tag}" \
    --affinity           "$AFFINITY" \
    --output             "$csv_out" \
    >"$log_out" 2>&1 || log "[warn] Control run failed (see $log_out)"
}

# ---------------------------------------------------------------------------
# PHASE 3: Alternating off/on sweep
# ---------------------------------------------------------------------------
log ""
log "================================================================"
log "PHASE 3: $N_ROUNDS-round ftrace off/on sweep"
log "================================================================"

block_types=("A" "B")   # A=ftrace off, B=ftrace on

for round in $(seq 1 "$N_ROUNDS"); do
  current_block="${block_types[$(( (round-1) % 2 ))]}"
  prefix=$( [[ "$current_block" == "A" ]] && echo "ftrace_off_" || echo "ftrace_on_" )
  SEED=$(( BASE_SEED + round * 997 ))

  log "------------------------------------------------------------"
  log "Round $round / $N_ROUNDS  block=$current_block  seed=$SEED"
  log "------------------------------------------------------------"

  # Clean WAL dir
  log "  Cleaning WAL directory: $WAL_DIR"
  if ! $DRY_RUN; then
    rm -f "${WAL_DIR:?}"/* 2>/dev/null || true
    sync
  fi

  # Start ftrace for block B
  if [[ "$current_block" == "B" ]]; then
    log "  Enabling ftrace (block B)"
    if ! $DRY_RUN; then
      "$FTRACE_START" "$DEVICE" || {
        log "[error] Failed to start ftrace for round $round"; exit 1
      }
      FTRACE_ACTIVE=1
    fi
  fi

  # Control run (start)
  run_control "${prefix}round_${round}_start_" "$SEED" "ctrl_s_r${round}"

  # Sweep modes in randomized order
  mapfile -t shuffled_modes < <(shuf -e "${modes[@]}")
  for mode in "${shuffled_modes[@]}"; do
    if [[ "$current_block" == "B" ]]; then
      log "  Clearing histogram before mode=$mode"
      if ! $DRY_RUN; then
        "$FTRACE_CLEAR" "$DEVICE" || log "[warn] Failed to clear histogram for mode=$mode"
      fi
    fi

    ts="$(date +%Y%m%d_%H%M%S)"
    csv_out="$OUT_DIR/${prefix}round_${round}_mode_${mode}_${ts}.csv"
    log_out="$OUT_DIR/${prefix}round_${round}_mode_${mode}_${ts}.log"
    log "  Running mode=$mode …"
    run_benchmark "$mode" "$csv_out" "$log_out" "$SEED" "${DB_PATH}_${mode}_r${round}"

    if [[ "$current_block" == "B" ]]; then
      save_dir="$OUT_DIR/${prefix}round_${round}_mode_${mode}_ftrace_results_$(date +%Y%m%d_%H%M%S).trace"
      log "  Saving histogram snapshot for mode=$mode"
      if ! $DRY_RUN; then
        "$FTRACE_SAVE" "$DEVICE" "$save_dir" || log "[warn] Failed to save histogram for mode=$mode"
      fi
    fi
  done

  # Control run (end)
  run_control "${prefix}round_${round}_end_" "$SEED" "ctrl_e_r${round}"

  # Stop ftrace at end of block B
  if [[ "$current_block" == "B" ]]; then
    log "  Stopping ftrace (block B)"
    if ! $DRY_RUN; then
      "$FTRACE_STOP" "$DEVICE" || log "[warn] Failed to stop ftrace for round $round"
      FTRACE_ACTIVE=0
    fi
  fi

  log "  Round $round complete"
done

log ""
log "================================================================"
log "All $N_ROUNDS rounds finished."
log "  out-dir: $OUT_DIR"
log "================================================================"
