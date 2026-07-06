#!/usr/bin/env bash
#
# run_step3_min_complete_interv.sh
#
# Purpose:
#   Intervention sweep for the min_complete handle (iopoll_completion family).
#
#   Fixed condition: batch_size=16, threads=8, value_size=16384B, sqpoll_cpu=24
#
#   v2 (2026-04-24): harvest path fix
#    In wal_bench_mincomp v2 and later, --min-complete N is correctly wired to
#    io_uring_enter(min_complete=N) inside HarvestCompletions().
#    v0 = 0 (non-blocking harvest, same behaviour as old implementation) is used as reference.
#
#   Per round structure:
#     All (system, min_complete) combinations are placed in a single flat list
#     and shell-shuffled (shuf) each round before execution. This interleaves
#     reference and intervention conditions within each round, matching the
#     design of run_sweep_st_uring_case1_iopoll_interv.sh.
#
#     Combo list (7 entries per round, shuffled):
#       uring             mc=0   (reference — interrupt path, v0)
#       uring_sqpoll      mc=0   (reference — sqpoll path, v0)
#       uring_sqpoll_iopoll mc=0 (reference — sqpoll+iopoll, v0)
#       uring_iopoll      mc=0   (intervention, v0 = non-blocking)
#       uring_iopoll      mc=1   (intervention)
#       uring_iopoll      mc=4   (intervention)
#       uring_iopoll      mc=16  (intervention)
#
#   Each binary invocation covers exactly one (system, min_complete) pair.
#   Binary-internal shuffle (std::shuffle) is therefore irrelevant at single-
#   condition calls, but the shell shuf provides full round-level randomization.
#
#   The merged CSV contains a min_complete column (from wal_bench_mincomp)
#   to identify which value was used per row. Analysis compares uring_iopoll
#   at each min_complete level against the reference modes from the same round.
#
# Usage:
#   sudo ./run_step3_min_complete_interv.sh \
#       --bin /path/to/wal_bench_mincomp \
#       --device /dev/nvme0n1 \
#       [OPTIONS]
#
# Required:
#   --bin PATH          path to wal_bench_mincomp binary
#   --device DEV        NVMe block device for WAL (e.g., /dev/nvme0n1)
#
# Optional:
#   --mount DIR         WAL device mount point        (default: /mnt/rocksdb_wal)
#   --wal-dir DIR       WAL directory inside mount    (default: <mount>/wal)
#   --db-path DIR       tmpfs DB base path            (default: /mnt/tmpfs_rocksdb/rocksdb_db)
#   --tmpfs-mount DIR   tmpfs mount point             (default: /mnt/tmpfs_rocksdb)
#   --tmpfs-size SIZE   tmpfs size                    (default: 16G)
#   --rounds N          number of sweep rounds        (default: 20)
#   --min-complete-values LIST  comma-separated mc values  (default: 0,1,4,16)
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
#     merged.csv                  <- all rows; min_complete column identifies iopoll variant
#     _progress.txt
#     round_01/
#       uring_mc0.csv / uring_mc0.stdout
#       uring_sqpoll_mc0.csv / uring_sqpoll_mc0.stdout
#       uring_sqpoll_iopoll_mc0.csv / uring_sqpoll_iopoll_mc0.stdout
#       uring_iopoll_mc0.csv / uring_iopoll_mc0.stdout
#       uring_iopoll_mc1.csv / uring_iopoll_mc1.stdout
#       uring_iopoll_mc4.csv / uring_iopoll_mc4.stdout
#       uring_iopoll_mc16.csv / uring_iopoll_mc16.stdout
#       control_start.csv / control_end.csv
#       (execution order within round is randomly shuffled each round)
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
N_ROUNDS=20
MC_VALUES="0,1,4,16"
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
    --min-complete-values)  MC_VALUES="$2";          shift 2 ;;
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
[[ -z "$OUT_DIR" ]] && OUT_DIR="$(pwd)/results/rocksdb_interv_min_complete_$(date +%Y%m%d_%H%M%S)"

mkdir -p "$OUT_DIR"
PROGRESS_LOG="$OUT_DIR/_progress.txt"
MERGED_CSV="$OUT_DIR/merged.csv"
MERGED_INITIALIZED=false

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$PROGRESS_LOG"; }

# Build mc values array from comma-separated list
IFS=',' read -ra MC_ARRAY <<< "$MC_VALUES"

# ---------------------------------------------------------------------------
# Print configuration
# ---------------------------------------------------------------------------
log "================================================================"
log "  run_step3_min_complete_interv.sh"
log "================================================================"
log "  binary           : $BIN"
log "  device           : ${DEVICE:-(skipped)}"
log "  mount            : $MOUNT_POINT"
log "  wal-dir          : $WAL_DIR"
log "  db-path          : $DB_PATH"
log "  rounds           : $N_ROUNDS"
log "  min_complete vals: $MC_VALUES"
log "  batches/thread   : $BATCHES_PER_THREAD"
log "  sqpoll-cpu       : $SQPOLL_CPU"
log "  affinity base    : $AFFINITY"
log "  base-seed        : $BASE_SEED"
log "  fixed condition  : bs=${BATCH_SIZE}, th=${THREADS}, vs=${VALUE_SIZE}B"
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
Experiment: run_step3_min_complete_interv.sh
=========================================================
Binary:              $BIN
Device:              ${DEVICE:-(not specified)}
WAL directory:       $WAL_DIR
DB path (tmpfs):     $DB_PATH

Rounds:              $N_ROUNDS
min_complete values: $MC_VALUES
Batches/thread:      $BATCHES_PER_THREAD
sqpoll CPU:          $SQPOLL_CPU
Affinity base:       $AFFINITY
Base seed:           $BASE_SEED

Fixed condition:     batch_size=${BATCH_SIZE}, threads=${THREADS}, value_size=${VALUE_SIZE}B

Per-round design (flat-shuffled combo list, v2):
  All (system, min_complete) combinations are placed in one list and
  shell-shuffled (shuf) each round. The binary is called once per combo.
  v0 = mc=0 (non-blocking harvest, preserves original behavior).
  harvest_min_complete fix: --min-complete N now wires to HarvestCompletions()
  io_uring_enter(min_complete=N), not EnsureSpaceLocked (v1 bug).
  Reference modes at mc=0 (v0):
    uring, uring_sqpoll, uring_sqpoll_iopoll
  Intervention (mc varied):
    uring_iopoll × {${MC_VALUES}}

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
  # run_benchmark <csv_out> <stdout_out> <extra_args...>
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
log "PHASE 2: $N_ROUNDS-round intervention sweep (min_complete)"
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

  # ---- Flat-shuffled combo sweep -----------------------------------------
  # Build a flat list of all (system, mc) combinations: reference modes at mc=1
  # plus uring_iopoll at each intervention mc value. Shuffle the full list so
  # reference and intervention conditions are interleaved within the round.
  COMBO_LIST=()
  for ref_sys in "uring" "uring_sqpoll" "uring_sqpoll_iopoll"; do
    COMBO_LIST+=("${ref_sys} 0")  # reference at v0=0 (non-blocking harvest)
  done
  for mc in "${MC_ARRAY[@]}"; do
    COMBO_LIST+=("uring_iopoll ${mc}")
  done

  COMBOS_SHUFFLED="$(printf '%s\n' "${COMBO_LIST[@]}" | shuf)"

  while IFS= read -r combo; do
    sys="${combo% *}"
    mc="${combo##* }"
    tag="${sys}_mc${mc}"
    log "  [${round}] ${sys}, min_complete=${mc}..."
    run_benchmark \
      "$ROUND_DIR/${tag}.csv" \
      "$ROUND_DIR/${tag}.stdout" \
      --systems            "${sys}" \
      --min-complete       "${mc}" \
      --batch-sizes        "$BATCH_SIZE" \
      --threads            "$THREADS" \
      --value-sizes        "$VALUE_SIZE" \
      --batches-per-thread "$BATCHES_PER_THREAD" \
      --seed               "$SEED" \
      --repeats            1 \
      --wal-dir            "$WAL_DIR" \
      --db-path            "${DB_PATH}_${tag}_r${round}" \
      --affinity           "$AFFINITY" \
      --sqpoll-cpu         "$SQPOLL_CPU" \
      || { log "[error] ${sys} mc=${mc} failed for round $round"; exit 1; }
  done <<< "$COMBOS_SHUFFLED"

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

  # ---- Merge round CSVs --------------------------------------------------
  for ref_sys in "uring" "uring_sqpoll" "uring_sqpoll_iopoll"; do
    append_to_merged "$ROUND_DIR/${ref_sys}_mc0.csv" "round $round ${ref_sys} mc=0"
  done
  for mc in "${MC_ARRAY[@]}"; do
    append_to_merged "$ROUND_DIR/uring_iopoll_mc${mc}.csv" "round $round uring_iopoll mc=${mc}"
  done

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
