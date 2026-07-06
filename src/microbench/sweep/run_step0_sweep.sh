#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  ./run_step0_sweep.sh [--modes MODE,...] /dev/<blockdev> [N_ROUNDS] [OUT_DIR] [USER_THREAD_CORE] [SQ_POLLER_CORE]

Sweeps N_ROUNDS (default 1) of rounds, each containing:
  - Control run (read 4KB batch=1 interrupt for fixed IO count) + smart-log at start
  - Randomized read sweeps for all mode/batch/block_size combinations
  - Warmup (120s approx write 4KB batch=32 2048MB interrupt)
  - Randomized write sweeps for all mode/batch/block_size combinations
  - Control run + smart-log at end

Parameters:
  - batch size: 1, 4, 32
  - IO size: 4KB, 128KB
  - total size: approx (IO size * 1024^2) * 1.05, rounded up to MiB
  - user_thread_core: default 1
  - sq_poller_core: default -1 (not set)
  - modes: interrupt, sqpoll, iopoll, sqpoll_iopoll (default: all four)
    --modes MODE,...  restrict to a comma-separated subset, e.g. interrupt,sqpoll
  - Each round randomizes the order of parameter combinations for reads and writes

Outputs:
  - Each trial writes a dedicated log file with round ID and core settings.
  - MEASURE_LATENCY is always enabled.
  - Progress logged to _progress.txt

Examples:
  ./run_step0_sweep.sh /dev/nvme0n1 3 results/sweep2_$(date +%Y%m%d_%H%M%S) 1 -1
  # Loop-device smoke test (iopoll unsupported on loop devices):
  ./run_step0_sweep.sh --modes interrupt,sqpoll /dev/loop7 1 /tmp/out_loop 1 -1
USAGE
}

MODES_FILTER=""
POSITIONAL=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)   usage; exit 0 ;;
    --modes)     MODES_FILTER="$2"; shift 2 ;;
    --modes=*)   MODES_FILTER="${1#--modes=}"; shift ;;
    *)           POSITIONAL+=("$1"); shift ;;
  esac
done
set -- "${POSITIONAL[@]+"${POSITIONAL[@]}"}" 

if [[ $# -lt 1 ]]; then
  usage
  exit 0
fi

DEV="$1"
N_ROUNDS="${2:-1}"
OUT_DIR="${3:-results/uring_bench_sweep_$(date +%Y%m%d_%H%M%S)}"
USER_THREAD_CORE="${4:-1}"
SQ_POLLER_CORE="${5:--1}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN="${SCRIPT_DIR}/../uring_bench"

if [[ ! -x "$BIN" ]]; then
  echo "[info] building uring_bench..." >&2
  make -C "${SCRIPT_DIR}/.."
fi

# Refresh sudo authentication to prevent expiration during execution
echo "[info] Refreshing sudo authentication..." >&2
sudo -v

mkdir -p "$OUT_DIR"

modes=(interrupt sqpoll iopoll sqpoll_iopoll)
if [[ -n "$MODES_FILTER" ]]; then
  IFS=',' read -ra _requested <<< "$MODES_FILTER"
  _filtered=()
  for _m in "${_requested[@]}"; do
    case "$_m" in
      interrupt|sqpoll|iopoll|sqpoll_iopoll) _filtered+=("$_m") ;;
      *) echo "[error] Unknown mode: '$_m' (valid: interrupt,sqpoll,iopoll,sqpoll_iopoll)" >&2; exit 1 ;;
    esac
  done
  if [[ ${#_filtered[@]} -eq 0 ]]; then
    echo "[error] --modes filter produced an empty list" >&2; exit 1
  fi
  modes=("${_filtered[@]}")
fi
echo "[info] Active modes: ${modes[*]}" >&2
batches=(1 4 32)
io_kbs=(4 128)

user_thread_core="$USER_THREAD_CORE"
sq_poller_core="$SQ_POLLER_CORE"

# Generate randomized combinations using shuf
get_randomized_combinations() {
  local mode batch block_kb
  for mode in "${modes[@]}"; do
    for batch in "${batches[@]}"; do
      for block_kb in "${io_kbs[@]}"; do
        echo "$mode $batch $block_kb"
      done
    done
  done | shuf
}

# Compute total_mb ~= ceil( (io_kb*1024 bytes *1024^2 IOs * 1.05) / 1MiB )
calc_total_mb() {
  local io_kb="$1"
  # total_mb = ceil((io_kb * 1024 * 1024 * 1024 * 1.05) / (1024*1024))
  # = (io_kb * 1024 * 105) / 100, using ceiling division
  local total_mb=$(( (io_kb * 1024 * 105 + 99) / 100 ))
  echo $((total_mb > 0 ? total_mb : 1))
}

run_one() {
  local mode="$1"
  local op="$2"      # read|write
  local block_kb="$3"
  local batch="$4"
  local total_mb="$5"
  local prefix="${6:-}"  # optional tag prefix

  local ts
  ts="$(date +%Y%m%d_%H%M%S)"

  local tag
  tag="${prefix}op_${op}__mode_${mode}__bs_${block_kb}KB__batch_${batch}__total_${total_mb}MB__uthr${user_thread_core}__sqp${sq_poller_core}__${ts}"

  local log="$OUT_DIR/${tag}.log"

  echo "[cmd] MEASURE_LATENCY=1 $BIN $DEV $mode $op $block_kb $batch $total_mb $user_thread_core $sq_poller_core link_timeout_us=0 cancel_on_no_progress=off"
  echo "[run] $tag" | tee -a "$OUT_DIR/_progress.txt"

  # Always enable latency measurement. Capture stdout/stderr per trial.
  MEASURE_LATENCY=1 \
    "$BIN" "$DEV" "$mode" "$op" "$block_kb" "$batch" "$total_mb" "$user_thread_core" "$sq_poller_core" "link_timeout_us=0" "cancel_on_no_progress=off" \
    >"$log" 2>&1 || {
      echo "[fail] $tag (see $log)" | tee -a "$OUT_DIR/_progress.txt" >&2
      return 1
    }
}

# Control run: fixed read 4KB batch=1 interrupt
# total_mb_control="$(calc_total_mb 4)"
total_mb_control=512

for round in $(seq 1 "$N_ROUNDS"); do
  echo "[info] Starting round $round of $N_ROUNDS" | tee -a "$OUT_DIR/_progress.txt"

  # Control run at start
  run_one interrupt read 4 1 "$total_mb_control" "control_start_round_${round}_"

  # Smart-log
  smart_log_file="$OUT_DIR/control_start_round_${round}_$(date +%Y%m%d_%H%M%S).smartctl.log"
  echo "[info] Running smartctl for start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  if ! sudo smartctl -a "$DEV" > "$smart_log_file" 2>&1; then
    echo "[warn] smartctl failed for start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  fi

  # Snapshot /proc/interrupts and /proc/softirqs
  interrupts_file="$OUT_DIR/interrupts_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  softirqs_file="$OUT_DIR/softirqs_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Snapshotting /proc/interrupts and /proc/softirqs for start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  cat /proc/interrupts > "$interrupts_file"
  cat /proc/softirqs > "$softirqs_file"

  # Turbostat snapshot
  turbostat_file="$OUT_DIR/turbostat_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Running turbostat snapshot for 5 seconds at start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  sudo turbostat --interval 1 --num_iterations 5 > "$turbostat_file" 2>&1
  rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "[warn] turbostat failed for start of round $round (rc=$rc)" | tee -a "$OUT_DIR/_progress.txt"
  fi

  # Read sweeps with randomized order
  while IFS=' ' read -r mode batch block_kb; do
    total_mb="$(calc_total_mb "$block_kb")"
    run_one "$mode" read "$block_kb" "$batch" "$total_mb" "round_${round}_"
  done < <(get_randomized_combinations)

  # Warmup before write sweeps (~120s write)
  echo "[info] Round $round: running warmup random write (4KB, 2048MB)..." | tee -a "$OUT_DIR/_progress.txt"
  run_one interrupt write 4 32 2048 "warmup_round_${round}_"

  # Write sweeps with randomized order
  while IFS=' ' read -r mode batch block_kb; do
    total_mb="$(calc_total_mb "$block_kb")"
    run_one "$mode" write "$block_kb" "$batch" "$total_mb" "round_${round}_"
  done < <(get_randomized_combinations)

  # Control run at end
  run_one interrupt read 4 1 "$total_mb_control" "control_end_round_${round}_"

  # Smart-log at end
  smart_log_file="$OUT_DIR/control_end_round_${round}_$(date +%Y%m%d_%H%M%S).smartctl.log"
  echo "[info] Running smartctl for end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  if ! sudo smartctl -a "$DEV" > "$smart_log_file" 2>&1; then
    echo "[warn] smartctl failed for end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  fi

  # Snapshot /proc/interrupts and /proc/softirqs
  interrupts_file="$OUT_DIR/interrupts_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  softirqs_file="$OUT_DIR/softirqs_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Snapshotting /proc/interrupts and /proc/softirqs for end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  cat /proc/interrupts > "$interrupts_file"
  cat /proc/softirqs > "$softirqs_file"

  # Turbostat snapshot
  turbostat_file="$OUT_DIR/turbostat_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Running turbostat snapshot for 5 seconds at end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  sudo turbostat --interval 1 --num_iterations 5 > "$turbostat_file" 2>&1
  rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "[warn] turbostat failed for end of round $round (rc=$rc)" | tee -a "$OUT_DIR/_progress.txt"
  fi

  echo "[info] Round $round complete" | tee -a "$OUT_DIR/_progress.txt"
done

echo "[done] All $N_ROUNDS rounds finished: $OUT_DIR" | tee -a "$OUT_DIR/_progress.txt"