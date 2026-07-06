#!/usr/bin/env bash
#
# run_step0_sweep.sh
#
# Purpose:
#   Full orchestrated sweep for RocksDB WAL io_uring plugin experiments.
#   Covers device initialization (TRIM + mkfs.xfs), tmpfs setup for DB path,
#   optional fio random preconditioning, and a 15-round (default) sweep with
#   per-round control runs.
#
#   Sweep parameters (default): vs=16384,65536 (131072 excluded due to FAIL)
#   Each condition is run once per round; 15 rounds => 15 independent samples.
#
# Usage:
#   sudo ./run_step0_sweep.sh \
#       --bin /path/to/wal_bench \
#       --device /dev/nvme0n1 \
#       [OPTIONS]
#
# Required:
#   --bin PATH          path to wal_bench binary
#   --device DEV        NVMe block device for WAL (e.g., /dev/nvme0n1)
#
# Optional:
#   --mount DIR         WAL device mount point        (default: /mnt/rocksdb_wal)
#   --wal-dir DIR       WAL directory inside mount    (default: <mount>/wal)
#   --db-path DIR       tmpfs DB base path            (default: /mnt/tmpfs_rocksdb/rocksdb_db)
#   --tmpfs-mount DIR   tmpfs mount point             (default: /mnt/tmpfs_rocksdb)
#   --tmpfs-size SIZE   tmpfs size passed to mount    (default: 16G)
#   --rounds N          number of sweep rounds        (default: 15)
#   --systems LIST      comma-separated system list   (default: default,direct,uring,uring_sqpoll,uring_iopoll,uring_sqpoll_iopoll)
#   --batch-sizes LIST  batch sizes                   (default: 16,32,64)
#   --value-sizes LIST  value sizes in bytes          (default: 16384,65536)
#   --threads LIST      thread counts                 (default: 1,2,4,8)
#   --batches-per-thread N  (default: 2000)
#   --affinity N        enable worker CPU affinity, base core N  (default: 1)
#   --sqpoll-cpu N      pin sqpoll kthread to CPU N   (default: 8)
#   --base-seed N       RNG seed base; round r uses base+r*997  (default: 1000)
#   --out-dir DIR       output directory              (default: ./results/sweep_YYYYMMDD_HHMMSS)
#   --precond           run fio 4x random write preconditioning after TRIM
#   --skip-device-init  skip TRIM/mkfs/mount (device already initialized)
#   --skip-tmpfs        skip tmpfs creation (already mounted)
#   --dry-run           print binary invocations without executing them
#
# Output layout:
#   OUT_DIR/
#     metadata.txt
#     merged.csv                 <- all main-sweep rows concatenated
#     _progress.txt              <- timestamped run log
#     round_01/
#       control_start.csv
#       control_start.stdout
#       main.csv
#       main.stdout
#       control_end.csv
#       control_end.stdout
#     round_02/ ...
#
# Estimated runtime (default params, 6 systems x 3 batch x 4 threads x 2 vs):
#   144 conditions/round x ~5 s avg x 15 rounds ≈ 180 min (environment dependent)
#
# Note:
#   - Device init (TRIM, mkfs) and tmpfs creation require root. The script uses
#     sudo for those operations only; the benchmark binary runs as the invoking user.
#   - WAL dir is cleaned (rm -f) at the start of each round to prevent accumulation.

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
WAL_DIR=""           # derived from MOUNT_POINT if empty
DB_PATH="/mnt/tmpfs_rocksdb/rocksdb_db"
TMPFS_MOUNT="/mnt/tmpfs_rocksdb"
TMPFS_SIZE="16G"
N_ROUNDS=15
SYSTEMS="default,direct,uring,uring_sqpoll,uring_iopoll,uring_sqpoll_iopoll"
BATCH_SIZES="16,32,64"
VALUE_SIZES="16384,65536"
THREADS="1,2,4,8"
BATCHES_PER_THREAD=2000
AFFINITY=1
SQPOLL_CPU=8
BASE_SEED=1000
OUT_DIR=""
DO_PRECOND=false
SKIP_DEVICE_INIT=false
SKIP_TMPFS=false
DRY_RUN=false

# Control run parameters (lightweight: default mode, small batch, single thread)
CTRL_SYSTEMS="default"
CTRL_BATCH_SIZES="8"
CTRL_VALUE_SIZES="4096"
CTRL_THREADS="1"
CTRL_BATCHES_PER_THREAD=100

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
usage() {
  sed -n '15,60p' "$0" | sed 's/^# //' | sed 's/^#//'
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bin)                BIN="$2";                 shift 2 ;;
    --device)             DEVICE="$2";              shift 2 ;;
    --mount)              MOUNT_POINT="$2";         shift 2 ;;
    --wal-dir)            WAL_DIR="$2";             shift 2 ;;
    --db-path)            DB_PATH="$2";             shift 2 ;;
    --tmpfs-mount)        TMPFS_MOUNT="$2";         shift 2 ;;
    --tmpfs-size)         TMPFS_SIZE="$2";          shift 2 ;;
    --rounds)             N_ROUNDS="$2";            shift 2 ;;
    --systems)            SYSTEMS="$2";             shift 2 ;;
    --batch-sizes)        BATCH_SIZES="$2";         shift 2 ;;
    --value-sizes)        VALUE_SIZES="$2";         shift 2 ;;
    --threads)            THREADS="$2";             shift 2 ;;
    --batches-per-thread) BATCHES_PER_THREAD="$2";  shift 2 ;;
    --affinity)           AFFINITY="$2";            shift 2 ;;
    --sqpoll-cpu)         SQPOLL_CPU="$2";          shift 2 ;;
    --base-seed)          BASE_SEED="$2";           shift 2 ;;
    --out-dir)            OUT_DIR="$2";             shift 2 ;;
    --precond)            DO_PRECOND=true;          shift ;;
    --skip-device-init)   SKIP_DEVICE_INIT=true;   shift ;;
    --skip-tmpfs)         SKIP_TMPFS=true;          shift ;;
    --dry-run)            DRY_RUN=true;             shift ;;
    -h|--help)            usage ;;
    *)
      echo "[error] Unknown option: $1" >&2
      echo "  Use --help for usage." >&2
      exit 1
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
if [[ -z "$BIN" ]]; then
  echo "[error] --bin is required. Specify the path to wal_bench." >&2
  exit 1
fi
if [[ -z "$DEVICE" ]] && ! $SKIP_DEVICE_INIT; then
  echo "[error] --device is required unless --skip-device-init is given." >&2
  exit 1
fi
if ! $DRY_RUN; then
  if [[ ! -x "$BIN" ]]; then
    echo "[error] Binary not found or not executable: $BIN" >&2
    exit 1
  fi
fi

# Derive WAL_DIR from mount point if not explicitly given
if [[ -z "$WAL_DIR" ]]; then
  WAL_DIR="${MOUNT_POINT}/wal"
fi

if [[ -z "$OUT_DIR" ]]; then
  OUT_DIR="$(pwd)/results/sweep_$(date +%Y%m%d_%H%M%S)"
fi

mkdir -p "$OUT_DIR"
PROGRESS_LOG="$OUT_DIR/_progress.txt"

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$PROGRESS_LOG"
}

# ---------------------------------------------------------------------------
# Print configuration
# ---------------------------------------------------------------------------
log "================================================================"
log "  run_step0_sweep.sh"
log "================================================================"
log "  binary           : $BIN"
log "  device           : ${DEVICE:-(skipped)}"
log "  mount            : $MOUNT_POINT"
log "  wal-dir          : $WAL_DIR"
log "  db-path          : $DB_PATH"
log "  tmpfs-mount      : $TMPFS_MOUNT"
log "  tmpfs-size       : $TMPFS_SIZE"
log "  rounds           : $N_ROUNDS"
log "  systems          : $SYSTEMS"
log "  batch-sizes      : $BATCH_SIZES"
log "  value-sizes      : $VALUE_SIZES"
log "  threads          : $THREADS"
log "  batches/thread   : $BATCHES_PER_THREAD"
log "  affinity base    : $AFFINITY"
log "  sqpoll-cpu       : $SQPOLL_CPU"
log "  base-seed        : $BASE_SEED"
log "  precond          : $DO_PRECOND"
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
  log "================================================================"
  log "PHASE 0: Device initialization"
  log "================================================================"

  if [[ ! -b "$DEVICE" ]]; then
    log "[error] $DEVICE does not exist or is not a block device"
    exit 1
  fi

  # Resolve symlinks (e.g. /dev/disk/by-id/...) so mount-output grep matches
  DEVICE_REAL="$(realpath "$DEVICE")"
  if [[ "$DEVICE_REAL" != "$DEVICE" ]]; then
    log "  [0.0] Resolved $DEVICE -> $DEVICE_REAL"
  fi

  # Unmount if currently mounted
  log "  [0.1] Unmounting $DEVICE if currently mounted..."
  if mount | grep -qE "^${DEVICE_REAL}( |p)"; then
    sudo umount "$MOUNT_POINT" 2>/dev/null || {
      log "  [warn] Normal umount failed; attempting force..."
      sudo umount -f "$MOUNT_POINT" 2>/dev/null || true
    }
  fi

  # TRIM (SNIA v2.1)
  log "  [0.2] TRIM: blkdiscard $DEVICE (FTL reset per SNIA v2.1)"
  if $DRY_RUN; then
    log "  [dry-run] sudo blkdiscard $DEVICE"
  else
    sudo blkdiscard "$DEVICE"
    sleep 2
    log "  [0.2] TRIM completed"
  fi

  # Optional fio random preconditioning (4x device capacity, SNIA v2.1 step 2)
  if $DO_PRECOND; then
    log "  [0.3] fio random preconditioning (4x device capacity, 4K randwrite)"
    if $DRY_RUN; then
      log "  [dry-run] fio --name=precond --filename=$DEVICE --ioengine=io_uring --direct=1 \\"
      log "               --rw=randwrite --bs=4k --iodepth=128 --numjobs=1 \\"
      log "               --size=100% --loops=4 --group_reporting=1"
    else
      fio --name=precond_snia \
          --filename="$DEVICE" \
          --ioengine=io_uring --direct=1 \
          --rw=randwrite --bs=4k \
          --iodepth=128 --numjobs=1 \
          --size=100% --loops=4 \
          --group_reporting=1 \
          --eta=auto --status-interval=30 \
          2>&1 | tee "$OUT_DIR/precond_fio.log" || true
      log "  [0.3] fio preconditioning completed"
    fi
  fi

  # mkfs.xfs
  log "  [0.4] mkfs.xfs -f $DEVICE"
  if $DRY_RUN; then
    log "  [dry-run] sudo mkfs.xfs -f $DEVICE"
  else
    sudo mkfs.xfs -f "$DEVICE" > /dev/null 2>&1
    log "  [0.4] xfs filesystem created"
  fi

  # Create mount point and mount
  log "  [0.5] Mount $DEVICE at $MOUNT_POINT"
  if $DRY_RUN; then
    log "  [dry-run] sudo mkdir -p $MOUNT_POINT"
    log "  [dry-run] sudo mount -o noatime,nodiratime $DEVICE $MOUNT_POINT"
  else
    if [[ ! -d "$MOUNT_POINT" ]]; then
      sudo mkdir -p "$MOUNT_POINT"
    fi
    sudo mount -o noatime,nodiratime "$DEVICE" "$MOUNT_POINT"
    sleep 1

    if ! mount | grep -qE "^${DEVICE_REAL}( |p)"; then
      log "[error] Mount verification failed for $DEVICE (real: $DEVICE_REAL)"
      exit 1
    fi
    log "  [0.5] Mount verified"

    # Set ownership so the benchmark binary can write without sudo
    CURRENT_USER="$(id -un)"
    sudo chown "${CURRENT_USER}:${CURRENT_USER}" "$MOUNT_POINT"
    sudo chmod 755 "$MOUNT_POINT"
    log "  [0.5] Ownership set to $CURRENT_USER"
  fi

  # Create WAL directory under mount
  if ! $DRY_RUN; then
    mkdir -p "$WAL_DIR"
    log "  [0.6] WAL directory ready: $WAL_DIR"
    df -h "$MOUNT_POINT" | tail -1 | sed 's/^/         /'
  fi

  # [0.7] Post-mkfs filesystem warmup
  # Writes 1 GiB sequentially to bring the XFS journal and NVMe FTL out of the
  # post-TRIM / post-mkfs initial state before any measurement begins.
  # Without this, Round 1 may see structurally different write costs (first
  # journal activation, FTL first-write penalty) relative to later rounds.
  log "  [0.7] Post-mkfs filesystem warmup (1 GiB sequential write)"
  if $DRY_RUN; then
    log "  [dry-run] dd if=/dev/zero of=${MOUNT_POINT}/warmup.bin bs=1M count=1024 conv=fdatasync"
    log "  [dry-run] rm -f ${MOUNT_POINT}/warmup.bin && sync"
  else
    dd if=/dev/zero of="${MOUNT_POINT}/warmup.bin" bs=1M count=1024 conv=fdatasync \
      2>&1 | grep -E 'copied|records' | sed 's/^/         /' || true
    rm -f "${MOUNT_POINT}/warmup.bin"
    sync
    log "  [0.7] Post-mkfs warmup complete"
  fi

  log "PHASE 0: Device initialization complete"
fi

# ---------------------------------------------------------------------------
# PHASE 1: tmpfs setup for DB path
# ---------------------------------------------------------------------------
if ! $SKIP_TMPFS; then
  log ""
  log "================================================================"
  log "PHASE 1: tmpfs setup"
  log "================================================================"

  if $DRY_RUN; then
    log "  [dry-run] sudo mkdir -p $TMPFS_MOUNT"
    log "  [dry-run] sudo mount -t tmpfs -o size=$TMPFS_SIZE tmpfs $TMPFS_MOUNT"
  else
    # Unmount existing tmpfs if present to ensure fresh state
    if mountpoint -q "$TMPFS_MOUNT" 2>/dev/null; then
      log "  [1.1] Existing tmpfs at $TMPFS_MOUNT — unmounting for fresh state..."
      sudo umount "$TMPFS_MOUNT" 2>/dev/null || {
        log "  [warn] Could not unmount existing tmpfs; proceeding with existing mount"
      }
    fi

    sudo mkdir -p "$TMPFS_MOUNT"
    sudo mount -t tmpfs -o "size=${TMPFS_SIZE}" tmpfs "$TMPFS_MOUNT"
    sleep 1

    if ! mountpoint -q "$TMPFS_MOUNT"; then
      log "[error] tmpfs mount verification failed at $TMPFS_MOUNT"
      exit 1
    fi

    # Set ownership
    CURRENT_USER="$(id -un)"
    sudo chown "${CURRENT_USER}:${CURRENT_USER}" "$TMPFS_MOUNT"
    sudo chmod 755 "$TMPFS_MOUNT"

    log "  [1.1] tmpfs mounted: $TMPFS_MOUNT (size=$TMPFS_SIZE)"
    df -h "$TMPFS_MOUNT" | tail -1 | sed 's/^/         /'
  fi

  log "PHASE 1: tmpfs setup complete"
fi

# ---------------------------------------------------------------------------
# PHASE 2: Write metadata
# ---------------------------------------------------------------------------
log ""
log "================================================================"
log "PHASE 2: Writing experiment metadata"
log "================================================================"

cat > "$OUT_DIR/metadata.txt" <<EOF
Experiment Metadata: run_step0_sweep.sh
===================================================
Binary:              $BIN
Device:              ${DEVICE:-(not specified)}
Mount point:         $MOUNT_POINT
WAL directory:       $WAL_DIR
DB path (tmpfs):     $DB_PATH
tmpfs mount:         $TMPFS_MOUNT
tmpfs size:          $TMPFS_SIZE

Measurement rounds:  $N_ROUNDS
Systems:             $SYSTEMS
Batch sizes:         $BATCH_SIZES
Value sizes (B):     $VALUE_SIZES  (131072 excluded: all-FAIL at batch=64,threads=8)
Threads:             $THREADS
Batches/thread:      $BATCHES_PER_THREAD
Affinity base CPU:   $AFFINITY
sqpoll CPU:          $SQPOLL_CPU
Base seed:           $BASE_SEED

Device init:         $(! $SKIP_DEVICE_INIT && echo "yes (TRIM + mkfs.xfs + 1 GiB warmup)" || echo "skipped")
fio preconditioning: $DO_PRECOND
tmpfs init:          $(! $SKIP_TMPFS && echo "yes" || echo "skipped")

Timestamp:           $(date)
Host:                $(hostname)
Kernel:              $(uname -r)
EOF

log "  metadata.txt written to $OUT_DIR"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
MERGED_CSV="$OUT_DIR/merged.csv"
MERGED_INITIALIZED=false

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
  # run_benchmark <csv_out> <stdout_out> <extra_args...>
  local csv_out="$1"
  local stdout_out="$2"
  shift 2

  if $DRY_RUN; then
    echo "[dry-run] $BIN $* --output $csv_out"
    return
  fi

  "$BIN" "$@" --output "$csv_out" \
    >"$stdout_out" 2>&1
}

# ---------------------------------------------------------------------------
# PHASE 3: Multi-round sweep
# ---------------------------------------------------------------------------
log ""
log "================================================================"
log "PHASE 3: $N_ROUNDS-round sweep"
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

  # ---- Clean WAL directory before each round ----------------------------
  log "  [${round}] Cleaning WAL directory: $WAL_DIR"
  if ! $DRY_RUN; then
    rm -f "${WAL_DIR:?}"/* 2>/dev/null || true
    sync
  else
    log "  [dry-run] rm -f ${WAL_DIR}/*"
  fi

  # ---- Control run (start) -----------------------------------------------
  log "  [${round}] control_start (default mode, lightweight)..."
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
    || log "[warn] control_start failed for round $round (see $ROUND_DIR/control_start.stdout)"

  # ---- Main sweep --------------------------------------------------------
  log "  [${round}] main sweep (systems=$SYSTEMS)..."
  if $DRY_RUN; then
    echo "[dry-run] $BIN \\"
    echo "    --systems            $SYSTEMS \\"
    echo "    --batch-sizes        $BATCH_SIZES \\"
    echo "    --value-sizes        $VALUE_SIZES \\"
    echo "    --threads            $THREADS \\"
    echo "    --batches-per-thread $BATCHES_PER_THREAD \\"
    echo "    --seed               $SEED \\"
    echo "    --repeats            1 \\"
    echo "    --wal-dir            $WAL_DIR \\"
    echo "    --db-path            ${DB_PATH}_main_r${round} \\"
    echo "    --affinity           $AFFINITY \\"
    echo "    --sqpoll-cpu         $SQPOLL_CPU \\"
    echo "    --output             $ROUND_DIR/main.csv"
  else
    "$BIN" \
      --systems            "$SYSTEMS" \
      --batch-sizes        "$BATCH_SIZES" \
      --value-sizes        "$VALUE_SIZES" \
      --threads            "$THREADS" \
      --batches-per-thread "$BATCHES_PER_THREAD" \
      --seed               "$SEED" \
      --repeats            1 \
      --wal-dir            "$WAL_DIR" \
      --db-path            "${DB_PATH}_main_r${round}" \
      --affinity           "$AFFINITY" \
      --sqpoll-cpu         "$SQPOLL_CPU" \
      --output             "$ROUND_DIR/main.csv" \
      >"$ROUND_DIR/main.stdout" 2>&1 || {
        log "[error] main sweep failed for round $round (see $ROUND_DIR/main.stdout)"
        log "[error] Aborting."
        exit 1
      }

    append_to_merged "$ROUND_DIR/main.csv" "round $round main"
    MAIN_ROWS="$(tail -n +2 "$ROUND_DIR/main.csv" 2>/dev/null | wc -l)"
    log "  [${round}] main sweep done — $MAIN_ROWS rows"
  fi

  # ---- Control run (end) -------------------------------------------------
  log "  [${round}] control_end (default mode, lightweight)..."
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
    || log "[warn] control_end failed for round $round (see $ROUND_DIR/control_end.stdout)"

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
  if $DRY_RUN; then
    log "Dry-run complete — no CSV written."
  else
    log "[warn] merged.csv was not created (all rounds may have failed)."
  fi
fi
log "  elapsed    : ${ELAPSED_MIN}m ${ELAPSED_SEC}s"
log "================================================================"
