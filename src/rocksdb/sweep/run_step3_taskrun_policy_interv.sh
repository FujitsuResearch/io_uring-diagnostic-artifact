#!/usr/bin/env bash
#
# run_step3_taskrun_policy_interv.sh
#
# Purpose:
#   Intervention sweep for the taskrun_policy handle (irq_completion family).
#
#   Fixed condition: batch_size=16, threads=8, value_size=16384B, sqpoll_cpu=24
#
#   Systems per round:
#     Treatment (interrupt path, COOP_TASKRUN ON vs OFF):
#       uring           — interrupt, no taskrun flags (baseline)
#       uring_coop      — interrupt + IORING_SETUP_COOP_TASKRUN  (Linux >= 5.19)
#     Treatment (sqpoll path, baseline):
#       uring_sqpoll    — sqpoll, no taskrun flags (baseline)
#     Reference (handle not applicable / unaffected):
#       uring_iopoll        — iopoll (completion via polling, no IRQ taskrun path)
#       uring_sqpoll_iopoll — sqpoll + iopoll (M_c- reference, fastest mode)
#
#   5 systems run in a single wal_bench_taskrun invocation per round
#   (internal shuffle ensures interleaved measurement).
#
#   Note: uring_defer / sqpoll_coop / sqpoll_defer variants require per-thread
#   IoUringContext refactor (SINGLE_ISSUER constraint) and are excluded from this sweep.
#
# Usage:
#   sudo ./run_step3_taskrun_policy_interv.sh \
#       --bin /path/to/wal_bench_taskrun \
#       --device /dev/nvme0n1 \
#       [OPTIONS]
#
# Required:
#   --bin PATH          path to wal_bench_taskrun binary
#   --device DEV        NVMe block device for WAL (e.g., /dev/nvme0n1)
#
# Optional:
#   --mount DIR         WAL device mount point        (default: /mnt/rocksdb_wal)
#   --wal-dir DIR       WAL directory inside mount    (default: <mount>/wal)
#   --db-path DIR       tmpfs DB base path            (default: /mnt/tmpfs_rocksdb/rocksdb_db)
#   --tmpfs-mount DIR   tmpfs mount point             (default: /mnt/tmpfs_rocksdb)
#   --tmpfs-size SIZE   tmpfs size                    (default: 16G)
#   --rounds N          number of sweep rounds        (default: 10)
#   --batches-per-thread N      (default: 2000)
#   --sqpoll-cpu N      pin sqpoll kthread to CPU N   (default: 24)
#   --affinity N        worker CPU affinity base core (default: 1)
#   --base-seed N       RNG seed base                 (default: 1000)
#   --out-dir DIR       output directory              (default: auto timestamped)
#   --skip-device-init  skip TRIM/mkfs/mount
#   --skip-tmpfs        skip tmpfs creation
#   --dry-run           print invocations without executing
#
# Output layout:
#   OUT_DIR/
#     metadata.txt
#     merged.csv                  <- all rows; mode column distinguishes systems
#     _progress.txt
#     round_01/
#       main.csv / main.stdout
#       control_start.csv / control_end.csv
#     round_02/ ...

set -euo pipefail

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
TMPFS_MOUNT="/mnt/tmpfs_rocksdb"
TMPFS_SIZE="16G"
N_ROUNDS=10
BATCHES_PER_THREAD=2000
SQPOLL_CPU=24
AFFINITY=1
BASE_SEED=1000
OUT_DIR=""
SKIP_DEVICE_INIT=false
SKIP_TMPFS=false
DRY_RUN=false

# Fixed intervention condition
BATCH_SIZE=16
THREADS=8
VALUE_SIZE=16384

# All systems in one invocation (wal_bench_taskrun shuffles internally)
SYSTEMS="uring,uring_coop,uring_sqpoll,uring_iopoll,uring_sqpoll_iopoll"

# Control run parameters
CTRL_SYSTEMS="default"
CTRL_BATCH_SIZES="8"
CTRL_VALUE_SIZES="4096"
CTRL_THREADS="1"
CTRL_BATCHES_PER_THREAD=100

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
usage() {
  sed -n '15,65p' "$0" | sed 's/^# //' | sed 's/^#//'
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bin)                  BIN="$2";                shift 2 ;;
    --device)               DEVICE="$2";             shift 2 ;;
    --mount)                MOUNT_POINT="$2";        shift 2 ;;
    --wal-dir)              WAL_DIR="$2";            shift 2 ;;
    --db-path)              DB_PATH="$2";            shift 2 ;;
    --tmpfs-mount)          TMPFS_MOUNT="$2";        shift 2 ;;
    --tmpfs-size)           TMPFS_SIZE="$2";         shift 2 ;;
    --rounds)               N_ROUNDS="$2";           shift 2 ;;
    --batches-per-thread)   BATCHES_PER_THREAD="$2"; shift 2 ;;
    --sqpoll-cpu)           SQPOLL_CPU="$2";         shift 2 ;;
    --affinity)             AFFINITY="$2";           shift 2 ;;
    --base-seed)            BASE_SEED="$2";          shift 2 ;;
    --out-dir)              OUT_DIR="$2";            shift 2 ;;
    --skip-device-init)     SKIP_DEVICE_INIT=true;  shift ;;
    --skip-tmpfs)           SKIP_TMPFS=true;        shift ;;
    --dry-run)              DRY_RUN=true;           shift ;;
    -h|--help)              usage ;;
    *)
      echo "[error] Unknown option: $1" >&2
      echo "  Use --help for usage." >&2
      exit 1 ;;
  esac
done

# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
if [[ -z "$BIN" ]]; then
  echo "[error] --bin is required." >&2; exit 1
fi
if [[ -z "$DEVICE" ]] && ! $SKIP_DEVICE_INIT; then
  echo "[error] --device is required unless --skip-device-init is given." >&2; exit 1
fi
if ! $DRY_RUN && [[ ! -x "$BIN" ]]; then
  echo "[error] Binary not found or not executable: $BIN" >&2; exit 1
fi

[[ -z "$WAL_DIR" ]] && WAL_DIR="${MOUNT_POINT}/wal"
[[ -z "$OUT_DIR" ]] && OUT_DIR="$(pwd)/results/rocksdb_interv_taskrun_policy_$(date +%Y%m%d_%H%M%S)"

mkdir -p "$OUT_DIR"
PROGRESS_LOG="$OUT_DIR/_progress.txt"
MERGED_CSV="$OUT_DIR/merged.csv"
MERGED_INITIALIZED=false

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$PROGRESS_LOG"; }

# ---------------------------------------------------------------------------
# Print configuration
# ---------------------------------------------------------------------------
log "================================================================"
log "  run_step3_taskrun_policy_interv.sh"
log "================================================================"
log "  binary           : $BIN"
log "  device           : ${DEVICE:-(skipped)}"
log "  mount            : $MOUNT_POINT"
log "  wal-dir          : $WAL_DIR"
log "  db-path          : $DB_PATH"
log "  rounds           : $N_ROUNDS"
log "  batches/thread   : $BATCHES_PER_THREAD"
log "  sqpoll-cpu       : $SQPOLL_CPU"
log "  affinity base    : $AFFINITY"
log "  base-seed        : $BASE_SEED"
log "  fixed condition  : bs=${BATCH_SIZE}, th=${THREADS}, vs=${VALUE_SIZE}B"
log "  systems          : $SYSTEMS"
log "  skip-device-init : $SKIP_DEVICE_INIT"
log "  skip-tmpfs       : $SKIP_TMPFS"
log "  dry-run          : $DRY_RUN"
log "  out-dir          : $OUT_DIR"
log "================================================================"

# ---------------------------------------------------------------------------
# PHASE 0: Device initialization (TRIM + mkfs.xfs + mount)
# ---------------------------------------------------------------------------
if ! $SKIP_DEVICE_INIT; then
  log ""
  log "PHASE 0: Device initialization"

  if [[ ! -b "$DEVICE" ]]; then
    log "[error] $DEVICE does not exist or is not a block device"; exit 1
  fi
  DEVICE_REAL="$(realpath "$DEVICE")"
  [[ "$DEVICE_REAL" != "$DEVICE" ]] && log "  [0.0] Resolved $DEVICE -> $DEVICE_REAL"

  log "  [0.1] Unmounting $DEVICE if currently mounted..."
  if mount | grep -qE "^${DEVICE_REAL}( |p)"; then
    sudo umount "$MOUNT_POINT" 2>/dev/null || sudo umount -f "$MOUNT_POINT" 2>/dev/null || true
  fi

  log "  [0.2] TRIM: blkdiscard $DEVICE"
  if $DRY_RUN; then
    log "  [dry-run] sudo blkdiscard $DEVICE"
  else
    sudo blkdiscard "$DEVICE"; sleep 2
    log "  [0.2] TRIM completed"
  fi

  log "  [0.4] mkfs.xfs -f $DEVICE"
  if $DRY_RUN; then
    log "  [dry-run] sudo mkfs.xfs -f $DEVICE"
  else
    sudo mkfs.xfs -f "$DEVICE" > /dev/null 2>&1
    log "  [0.4] xfs filesystem created"
  fi

  log "  [0.5] Mount $DEVICE at $MOUNT_POINT"
  if $DRY_RUN; then
    log "  [dry-run] sudo mount -o noatime,nodiratime $DEVICE $MOUNT_POINT"
  else
    [[ ! -d "$MOUNT_POINT" ]] && sudo mkdir -p "$MOUNT_POINT"
    sudo mount -o noatime,nodiratime "$DEVICE" "$MOUNT_POINT"
    sleep 1
    CURRENT_USER="$(id -un)"
    sudo chown "${CURRENT_USER}:${CURRENT_USER}" "$MOUNT_POINT"
    sudo chmod 755 "$MOUNT_POINT"
    mkdir -p "$WAL_DIR"
    log "  [0.5] Mount verified; WAL dir: $WAL_DIR"
  fi

  log "  [0.7] Post-mkfs warmup (1 GiB sequential write)"
  if $DRY_RUN; then
    log "  [dry-run] dd if=/dev/zero of=${MOUNT_POINT}/warmup.bin bs=1M count=1024 conv=fdatasync"
  else
    dd if=/dev/zero of="${MOUNT_POINT}/warmup.bin" bs=1M count=1024 conv=fdatasync \
      2>&1 | grep -E 'copied|records' | sed 's/^/         /' || true
    rm -f "${MOUNT_POINT}/warmup.bin"; sync
    log "  [0.7] Warmup complete"
  fi
fi

# ---------------------------------------------------------------------------
# PHASE 1: tmpfs setup
# ---------------------------------------------------------------------------
if ! $SKIP_TMPFS; then
  log ""
  log "PHASE 1: tmpfs setup"
  if $DRY_RUN; then
    log "  [dry-run] sudo mount -t tmpfs -o size=$TMPFS_SIZE tmpfs $TMPFS_MOUNT"
  else
    if mountpoint -q "$TMPFS_MOUNT" 2>/dev/null; then
      sudo umount "$TMPFS_MOUNT" 2>/dev/null || true
    fi
    sudo mkdir -p "$TMPFS_MOUNT"
    sudo mount -t tmpfs -o "size=${TMPFS_SIZE}" tmpfs "$TMPFS_MOUNT"
    sleep 1
    CURRENT_USER="$(id -un)"
    sudo chown "${CURRENT_USER}:${CURRENT_USER}" "$TMPFS_MOUNT"
    sudo chmod 755 "$TMPFS_MOUNT"
    log "  [1.1] tmpfs mounted: $TMPFS_MOUNT (size=$TMPFS_SIZE)"
  fi
fi

# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------
cat > "$OUT_DIR/metadata.txt" <<EOF
Experiment: run_step3_taskrun_policy_interv.sh
===========================================================
Binary:              $BIN
Device:              ${DEVICE:-(not specified)}
WAL directory:       $WAL_DIR
DB path (tmpfs):     $DB_PATH

Rounds:              $N_ROUNDS
Batches/thread:      $BATCHES_PER_THREAD
sqpoll CPU:          $SQPOLL_CPU
Affinity base:       $AFFINITY
Base seed:           $BASE_SEED

Fixed condition:     batch_size=${BATCH_SIZE}, threads=${THREADS}, value_size=${VALUE_SIZE}B

Systems per round:
  Treatment (interrupt, COOP_TASKRUN ON vs OFF):  uring, uring_coop
  Treatment (sqpoll baseline):                    uring_sqpoll
  Reference (unaffected):                         uring_iopoll, uring_sqpoll_iopoll

Note: defer variants excluded (require per-thread IoUringContext for SINGLE_ISSUER).

Timestamp:           $(date)
Host:                $(hostname)
Kernel:              $(uname -r)
EOF

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
append_to_merged() {
  local src_csv="$1"
  local label="$2"
  if [[ ! -s "$src_csv" ]]; then
    log "[warn] CSV empty or missing: $src_csv ($label) — skipped"
    return
  fi
  if ! $MERGED_INITIALIZED; then
    cp "$src_csv" "$MERGED_CSV"
    MERGED_INITIALIZED=true
    log "[merge] initialized merged.csv from $label"
  else
    tail -n +2 "$src_csv" >> "$MERGED_CSV"
    log "[merge] appended $label -> merged.csv ($(tail -n +2 "$src_csv" | wc -l) rows)"
  fi
}

run_benchmark() {
  local csv_out="$1"
  local stdout_out="$2"
  shift 2
  if $DRY_RUN; then
    echo "[dry-run] $BIN $* --output $csv_out"
    return
  fi
  "$BIN" "$@" --output "$csv_out" >"$stdout_out" 2>&1
}

# ---------------------------------------------------------------------------
# PHASE 2: Multi-round sweep
# ---------------------------------------------------------------------------
log ""
log "================================================================"
log "PHASE 2: $N_ROUNDS-round intervention sweep (taskrun_policy)"
log "================================================================"

SWEEP_START="$(date +%s)"

for round in $(seq 1 "$N_ROUNDS"); do
  ROUND_TAG="$(printf 'round_%02d' "$round")"
  ROUND_DIR="$OUT_DIR/$ROUND_TAG"
  mkdir -p "$ROUND_DIR"

  SEED=$(( BASE_SEED + round * 997 ))

  log "------------------------------------------------------------"
  log "Round $round / $N_ROUNDS  (seed=$SEED)"
  log "------------------------------------------------------------"

  # Clean WAL directory
  log "  [${round}] Cleaning WAL directory: $WAL_DIR"
  if ! $DRY_RUN; then
    rm -f "${WAL_DIR:?}"/* 2>/dev/null || true
    sync
  else
    log "  [dry-run] rm -f ${WAL_DIR}/*"
  fi

  # ---- Control run (start) -----------------------------------------------
  log "  [${round}] control_start..."
  run_benchmark \
    "$ROUND_DIR/control_start.csv" \
    "$ROUND_DIR/control_start.stdout" \
    --systems            "$CTRL_SYSTEMS" \
    --batch-sizes        "$CTRL_BATCH_SIZES" \
    --value-sizes        "$CTRL_VALUE_SIZES" \
    --threads            "$CTRL_THREADS" \
    --batches-per-thread "$CTRL_BATCHES_PER_THREAD" \
    --seed               "$SEED" \
    --repeats            1 \
    --wal-dir            "$WAL_DIR" \
    --db-path            "${DB_PATH}_ctrl_s_r${round}" \
    --affinity           "$AFFINITY" \
    || log "[warn] control_start failed for round $round"

  # ---- Main sweep: all treatment + reference systems ---------------------
  # wal_bench_taskrun shuffles conditions internally (seed-controlled).
  # min_complete=1 is the default; only taskrun flags differ per system token.
  log "  [${round}] main sweep (${SYSTEMS})..."
  run_benchmark \
    "$ROUND_DIR/main.csv" \
    "$ROUND_DIR/main.stdout" \
    --systems            "$SYSTEMS" \
    --batch-sizes        "$BATCH_SIZE" \
    --threads            "$THREADS" \
    --value-sizes        "$VALUE_SIZE" \
    --batches-per-thread "$BATCHES_PER_THREAD" \
    --seed               "$SEED" \
    --repeats            1 \
    --wal-dir            "$WAL_DIR" \
    --db-path            "${DB_PATH}_main_r${round}" \
    --affinity           "$AFFINITY" \
    --sqpoll-cpu         "$SQPOLL_CPU" \
    || { log "[error] main sweep failed for round $round (see $ROUND_DIR/main.stdout)"; exit 1; }

  MAIN_ROWS="$(tail -n +2 "$ROUND_DIR/main.csv" 2>/dev/null | wc -l)"
  log "  [${round}] main sweep done — $MAIN_ROWS rows"

  # ---- Control run (end) -------------------------------------------------
  log "  [${round}] control_end..."
  run_benchmark \
    "$ROUND_DIR/control_end.csv" \
    "$ROUND_DIR/control_end.stdout" \
    --systems            "$CTRL_SYSTEMS" \
    --batch-sizes        "$CTRL_BATCH_SIZES" \
    --value-sizes        "$CTRL_VALUE_SIZES" \
    --threads            "$CTRL_THREADS" \
    --batches-per-thread "$CTRL_BATCHES_PER_THREAD" \
    --seed               "$SEED" \
    --repeats            1 \
    --wal-dir            "$WAL_DIR" \
    --db-path            "${DB_PATH}_ctrl_e_r${round}" \
    --affinity           "$AFFINITY" \
    || log "[warn] control_end failed for round $round"

  # ---- Merge round CSV ---------------------------------------------------
  append_to_merged "$ROUND_DIR/main.csv" "round $round main"

  log "  [${round}] round complete"
done

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
SWEEP_END="$(date +%s)"
ELAPSED=$(( SWEEP_END - SWEEP_START ))
ELAPSED_MIN=$(( ELAPSED / 60 ))
ELAPSED_SEC=$(( ELAPSED % 60 ))

log ""
log "================================================================"
if [[ -f "$MERGED_CSV" ]]; then
  TOTAL_ROWS="$(tail -n +2 "$MERGED_CSV" | wc -l)"
  log "All $N_ROUNDS rounds finished."
  log "  merged CSV : $MERGED_CSV"
  log "  total rows : $TOTAL_ROWS"
else
  $DRY_RUN && log "Dry-run complete — no CSV written." \
           || log "[warn] merged.csv was not created."
fi
log "  elapsed    : ${ELAPSED_MIN}m ${ELAPSED_SEC}s"
log "================================================================"
