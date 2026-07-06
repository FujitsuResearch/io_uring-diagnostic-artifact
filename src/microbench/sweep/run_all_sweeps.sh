#!/usr/bin/env bash
#
# run_all_sweeps.sh
#
# Purpose:
#   Orchestrator: runs all microbenchmark sweeps required for the paper in
#   sequence.  Produces output in the directory layout expected by the
#   diagnostic protocol (src/diagnostic_protocol/).
#
#   Sweep order:
#     1. Step 0 baseline sweep         → step0_base_sweep/
#     2. Case 1 Step 1 (ftrace)        → case1/step1/
#     3. Case 1 Step 3 (iopoll/min_complete intervention) → case1/step3_min_complete/
#     4. Case 2 Step 1 (ftrace)        → case2/step1/
#     5. Case 2 Step 3 (iopoll/min_complete intervention) → case2/step3_min_complete/
#     6. Case 2 Step 3 (sqpoll/placement_relation intervention) → case2/step3_placement_relation/
#
# Usage:
#   sudo ./run_all_sweeps.sh /dev/<blockdev> [N_ROUNDS] [OUT_DIR_BASE]
#
# Parameters:
#   /dev/<blockdev>  NVMe block device to use (e.g. /dev/nvme0n1)
#   N_ROUNDS         rounds per sweep (default: 20)
#   OUT_DIR_BASE     base output directory
#                    (default: results/all_sweeps_YYYYMMDD_HHMMSS)
#
# Output layout:
#   OUT_DIR_BASE/
#     step0_base_sweep/         <- Step 0 baseline
#     case1/step1/              <- Case 1 Step 1 ftrace
#     case1/step3_min_complete/ <- Case 1 Step 3 intervention
#     case2/step1/              <- Case 2 Step 1 ftrace
#     case2/step3_min_complete/ <- Case 2 Step 3 iopoll intervention
#     case2/step3_placement_relation/ <- Case 2 Step 3 sqpoll intervention
#     _sweep_all.log            <- timestamped progress log
#
# Estimated runtime (N_ROUNDS=20, single NVMe drive):
#   Step 0:      ~90 min  (mode × batch × io-size × read/write × 20 rounds)
#   Case 1 step1:~60 min  (20 rounds × 2 blocks × 4 modes)
#   Case 1 step3:~30 min  (20 rounds × 6 combinations)
#   Case 2 step1:~60 min  (20 rounds × 2 blocks × 4 modes)
#   Case 2 step3 iopoll: ~30 min
#   Case 2 step3 sqpoll: ~40 min
#   Total: ~5–6 hours (hardware and configuration dependent)
#
# Notes:
#   - A full-drive warmup (blkdiscard + fio preconditioning) is run before
#     each major sweep phase via warmup.sh.
#   - Requires root for blkdiscard and ftrace access.
#   - set -euo pipefail: any sub-script failure aborts the orchestrator.

set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  sudo ./run_all_sweeps.sh [--dry-run] [--modes MODE,...] /dev/<blockdev> [N_ROUNDS] [OUT_DIR_BASE]

  /dev/<blockdev>  NVMe block device (e.g. /dev/nvme0n1). WARNING: blkdiscard
                   is run before each sweep phase -- data on the device will
                   be destroyed.
  N_ROUNDS         rounds per sweep            (default: 20)
  OUT_DIR_BASE     base output directory        (default: results/all_sweeps_YYYYMMDD_HHMMSS)

Flags:
  --dry-run        Print sub-script invocations and verify all script paths
                   exist without executing anything. No device or root required.
  --modes MODE,... Restrict io_uring modes to a comma-separated subset
                   (interrupt, sqpoll, iopoll, sqpoll_iopoll). When iopoll and
                   sqpoll_iopoll are excluded, phases 3 and 5 (iopoll-only
                   intervention scripts) are automatically skipped. Use this
                   for loop-device smoke tests: --modes interrupt,sqpoll
  -h / --help      Show this message.

Example (real run):
  sudo ./run_all_sweeps.sh /dev/nvme0n1 20 results/all_sweeps_$(date +%Y%m%d_%H%M%S)

Example (loop-device smoke test, iopoll phases skipped):
  ./run_all_sweeps.sh --modes interrupt,sqpoll /dev/loop7 1 /tmp/out_loop

Example (dry-run, no device needed):
  ./run_all_sweeps.sh --dry-run /dev/nvme0n1
USAGE
}

# ---------------------------------------------------------------------------
# Pre-scan: extract --dry-run / --help before positional parsing
# ---------------------------------------------------------------------------
DRY_RUN=false
MODES_FILTER=""
POSITIONAL=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)   DRY_RUN=true; shift ;;
    -h|--help)   usage; exit 0 ;;
    --modes)     MODES_FILTER="$2"; shift 2 ;;
    --modes=*)   MODES_FILTER="${1#--modes=}"; shift ;;
    *)           POSITIONAL+=("$1"); shift ;;
  esac
done
# Restore positional args (without flags)
set -- "${POSITIONAL[@]+"${POSITIONAL[@]}"}"

if [[ $# -lt 1 ]]; then
  usage
  exit 0
fi

DEV="$1"
N_ROUNDS="${2:-20}"
TS=$(date +%Y%m%d_%H%M%S)
OUT_DIR_BASE="${3:-results/all_sweeps_${TS}}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Build --modes flag array and iopoll-phase guard used by both dry-run and real run
MODES_ARGS=()
if [[ -n "$MODES_FILTER" ]]; then
  MODES_ARGS=(--modes "$MODES_FILTER")
fi
_has_iopoll() {
  # True when no filter is set, or when the filter includes iopoll/sqpoll_iopoll
  [[ -z "$MODES_FILTER" ]] || [[ "$MODES_FILTER" == *iopoll* ]]
}

# ---------------------------------------------------------------------------
# Dry-run mode: verify script paths and print invocations, then exit
# ---------------------------------------------------------------------------
if $DRY_RUN; then
  echo "[dry-run] run_all_sweeps.sh"
  echo "[dry-run] Device:   $DEV"
  echo "[dry-run] Rounds:   $N_ROUNDS"
  echo "[dry-run] Out base: $OUT_DIR_BASE"
  if [[ -n "$MODES_FILTER" ]]; then
    echo "[dry-run] Modes:    $MODES_FILTER"
  fi
  echo ""

  missing=0
  check_script() {
    if [[ -x "${SCRIPT_DIR}/$1" ]]; then
      echo "[dry-run]   OK  ${SCRIPT_DIR}/$1"
    else
      echo "[dry-run]   MISSING  ${SCRIPT_DIR}/$1" >&2
      missing=$((missing + 1))
    fi
  }

  echo "[dry-run] Checking sub-script paths:"
  check_script warmup.sh
  check_script run_step0_sweep.sh
  check_script run_case1_step1_ftrace.sh
  check_script run_case1_step3_iopoll_interv.sh
  check_script run_case2_step1_ftrace.sh
  check_script run_case2_step3_iopoll_interv.sh
  check_script run_case2_step3_sqpoll_interv.sh
  echo ""

  echo "[dry-run] Execution plan (N_ROUNDS=$N_ROUNDS):"
  echo "  Phase 1: warmup.sh $DEV"
  echo "  Phase 1: run_step0_sweep.sh ${MODES_ARGS[*]+"${MODES_ARGS[*]} "}$DEV $N_ROUNDS ${OUT_DIR_BASE}/step0_base_sweep"
  echo "  Phase 2: warmup.sh $DEV"
  echo "  Phase 2: run_case1_step1_ftrace.sh ${MODES_ARGS[*]+"${MODES_ARGS[*]} "}$DEV $N_ROUNDS ${OUT_DIR_BASE}/case1/step1"
  if _has_iopoll; then
    echo "  Phase 3: warmup.sh $DEV"
    echo "  Phase 3: run_case1_step3_iopoll_interv.sh $DEV $N_ROUNDS ${OUT_DIR_BASE}/case1/step3_min_complete"
  else
    echo "  Phase 3: [SKIPPED] run_case1_step3_iopoll_interv.sh (iopoll not in --modes filter)"
  fi
  echo "  Phase 4: warmup.sh $DEV"
  echo "  Phase 4: run_case2_step1_ftrace.sh ${MODES_ARGS[*]+"${MODES_ARGS[*]} "}$DEV $N_ROUNDS ${OUT_DIR_BASE}/case2/step1"
  if _has_iopoll; then
    echo "  Phase 5: warmup.sh $DEV"
    echo "  Phase 5: run_case2_step3_iopoll_interv.sh $DEV $N_ROUNDS ${OUT_DIR_BASE}/case2/step3_min_complete"
  else
    echo "  Phase 5: [SKIPPED] run_case2_step3_iopoll_interv.sh (iopoll not in --modes filter)"
  fi
  echo "  Phase 6: warmup.sh $DEV"
  echo "  Phase 6: run_case2_step3_sqpoll_interv.sh ${MODES_ARGS[*]+"${MODES_ARGS[*]} "}$DEV $N_ROUNDS ${OUT_DIR_BASE}/case2/step3_placement_relation"
  echo ""

  if [[ $missing -gt 0 ]]; then
    echo "[dry-run] ERROR: $missing script(s) missing or not executable." >&2
    exit 1
  fi
  echo "[dry-run] All scripts present. Dry-run complete."
  exit 0
fi

# ---------------------------------------------------------------------------
# Real run
# ---------------------------------------------------------------------------

# Refresh sudo authentication to prevent expiration during long runs
if [[ $EUID -ne 0 ]]; then
  echo "[info] Requesting sudo authentication..." >&2
  sudo -v
fi

mkdir -p "$OUT_DIR_BASE"
LOG="${OUT_DIR_BASE}/_sweep_all.log"

log() { echo "[$(date +%Y-%m-%d\ %H:%M:%S)] $*" | tee -a "$LOG"; }

log "Starting all microbenchmark sweeps"
log "Device:   $DEV"
log "Rounds:   $N_ROUNDS"
log "Out base: $OUT_DIR_BASE"
if [[ -n "$MODES_FILTER" ]]; then
  log "Modes:    $MODES_FILTER (phases 3 and 5 will be skipped if iopoll is absent)"
fi
log "Log:      $LOG"

run_phase() {
  local label="$1"; shift
  log "===== START: $label ====="
  "$@" 2>&1 | tee -a "$LOG"
  log "===== END:   $label ====="
}

# ---------------------------------------------------------------------------
# Phase 1: Step 0 baseline sweep
# ---------------------------------------------------------------------------
run_phase "warmup before Step 0" \
  bash "${SCRIPT_DIR}/warmup.sh" "$DEV"

run_phase "Step 0: baseline sweep (step0_base_sweep)" \
  bash "${SCRIPT_DIR}/run_step0_sweep.sh" \
    "${MODES_ARGS[@]}" "$DEV" "$N_ROUNDS" "${OUT_DIR_BASE}/step0_base_sweep"

# ---------------------------------------------------------------------------
# Phase 2: Case 1 Step 1 — 128KB write, batch=4, ftrace on/off
# ---------------------------------------------------------------------------
run_phase "warmup before Case 1 Step 1" \
  bash "${SCRIPT_DIR}/warmup.sh" "$DEV"

run_phase "Case 1 Step 1: 128KB write batch=4 ftrace (case1/step1)" \
  bash "${SCRIPT_DIR}/run_case1_step1_ftrace.sh" \
    "${MODES_ARGS[@]}" "$DEV" "$N_ROUNDS" "${OUT_DIR_BASE}/case1/step1"

# ---------------------------------------------------------------------------
# Phase 3: Case 1 Step 3 — iopoll min_complete intervention
# ---------------------------------------------------------------------------
if _has_iopoll; then
  run_phase "warmup before Case 1 Step 3" \
    bash "${SCRIPT_DIR}/warmup.sh" "$DEV"

  run_phase "Case 1 Step 3: iopoll min_complete intervention (case1/step3_min_complete)" \
    bash "${SCRIPT_DIR}/run_case1_step3_iopoll_interv.sh" \
      "$DEV" "$N_ROUNDS" "${OUT_DIR_BASE}/case1/step3_min_complete"
else
  log "[info] Skipping Phase 3 (run_case1_step3_iopoll_interv): iopoll not in --modes filter '$MODES_FILTER'"
fi

# ---------------------------------------------------------------------------
# Phase 4: Case 2 Step 1 — 4KB write, batch=32, ftrace on/off
# ---------------------------------------------------------------------------
run_phase "warmup before Case 2 Step 1" \
  bash "${SCRIPT_DIR}/warmup.sh" "$DEV"

run_phase "Case 2 Step 1: 4KB write batch=32 ftrace (case2/step1)" \
  bash "${SCRIPT_DIR}/run_case2_step1_ftrace.sh" \
    "${MODES_ARGS[@]}" "$DEV" "$N_ROUNDS" "${OUT_DIR_BASE}/case2/step1"

# ---------------------------------------------------------------------------
# Phase 5: Case 2 Step 3 — iopoll min_complete intervention
# ---------------------------------------------------------------------------
if _has_iopoll; then
  run_phase "warmup before Case 2 Step 3 (iopoll)" \
    bash "${SCRIPT_DIR}/warmup.sh" "$DEV"

  run_phase "Case 2 Step 3 iopoll: min_complete intervention (case2/step3_min_complete)" \
    bash "${SCRIPT_DIR}/run_case2_step3_iopoll_interv.sh" \
      "$DEV" "$N_ROUNDS" "${OUT_DIR_BASE}/case2/step3_min_complete"
else
  log "[info] Skipping Phase 5 (run_case2_step3_iopoll_interv): iopoll not in --modes filter '$MODES_FILTER'"
fi

# ---------------------------------------------------------------------------
# Phase 6: Case 2 Step 3 — sqpoll placement_relation intervention
# ---------------------------------------------------------------------------
run_phase "warmup before Case 2 Step 3 (sqpoll)" \
  bash "${SCRIPT_DIR}/warmup.sh" "$DEV"

run_phase "Case 2 Step 3 sqpoll: placement_relation intervention (case2/step3_placement_relation)" \
  bash "${SCRIPT_DIR}/run_case2_step3_sqpoll_interv.sh" \
    "${MODES_ARGS[@]}" "$DEV" "$N_ROUNDS" "${OUT_DIR_BASE}/case2/step3_placement_relation"

# ---------------------------------------------------------------------------
log "All sweeps finished."
log "Results: $OUT_DIR_BASE"
log "Log:     $LOG"
