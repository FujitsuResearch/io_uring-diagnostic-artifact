#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  ./run_case2_step3_sqpoll_interv.sh [--modes MODE,...] /dev/<blockdev> [N_ROUNDS] [OUT_DIR]

Case 2: 4KB write, batch=32
- Tests with uthr/sqp: 1/1, 1/2, 1/24, 1/48
- ftrace off only (no ftrace measurement)
- No short warmup between rounds

Parameters:
  - modes: interrupt, sqpoll, iopoll, sqpoll_iopoll (default: all four)
    --modes MODE,...  restrict to a comma-separated subset, e.g. interrupt,sqpoll
  - op: write
  - block_kb: 4
  - batch: 32
  - total size: approx (IO size * 1024^2) * 1.05, rounded up to MiB
  - uthr/sqp core pairs: (1,1), (1,2), (1,24), (1,48)
  - Each round randomizes the order of (mode, uthr/sqp) combinations

Outputs:
  - Each trial writes a dedicated log file with ftrace_off prefix and round ID.
  - MEASURE_LATENCY is always enabled.
  - Progress logged to _progress.txt

Examples:
  ./run_case2_step3_sqpoll_interv.sh /dev/nvme0n1 4 results/sweep_case2_sqpoll_interv_$(date +%Y%m%d_%H%M%S)
  # Loop-device smoke test (iopoll unsupported on loop devices):
  ./run_case2_step3_sqpoll_interv.sh --modes interrupt,sqpoll /dev/loop7 1 /tmp/out_loop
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
OUT_DIR="${3:-results/case2_sqpoll_interv_$(date +%Y%m%d_%H%M%S)}"

# Case 2 settings
op="write"
block_kb=4
batch=32

# Get script directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${SCRIPT_DIR}/../uring_bench"

# Build binary if needed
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

# uthr/sqp core pairs: (uthr sqp)
uthr_sqp_pairs=(
  "1 1"
  "1 2"
  "1 24"
  "1 48"
)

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
  local uthr="$6"
  local sqp="$7"
  local prefix="${8:-}"  # optional tag prefix

  local ts
  ts="$(date +%Y%m%d_%H%M%S)"

  local tag
  tag="${prefix}op_${op}__mode_${mode}__bs_${block_kb}KB__batch_${batch}__total_${total_mb}MB__uthr${uthr}__sqp${sqp}__${ts}"

  local log="$OUT_DIR/${tag}.log"

  echo "[cmd] MEASURE_LATENCY=1 $BIN $DEV $mode $op $block_kb $batch $total_mb $uthr $sqp link_timeout_us=0 cancel_on_no_progress=off"
  echo "[run] $tag" | tee -a "$OUT_DIR/_progress.txt"

  # Always enable latency measurement. Capture stdout/stderr per trial.
  MEASURE_LATENCY=1 \
    "$BIN" "$DEV" "$mode" "$op" "$block_kb" "$batch" "$total_mb" "$uthr" "$sqp" "link_timeout_us=0" "cancel_on_no_progress=off" \
    >"$log" 2>&1 || {
      echo "[fail] $tag (see $log)" | tee -a "$OUT_DIR/_progress.txt" >&2
      return 1
    }
}

# Control run: fixed read 4KB batch=1 interrupt
total_mb_control=512

# Run a single round (ftrace off only)
run_round() {
  local round="$1"
  local prefix="ftrace_off_"

  echo "[info] Starting round $round (ftrace off)" | tee -a "$OUT_DIR/_progress.txt"

  # Control run at start
  run_one interrupt read 4 1 "$total_mb_control" 1 -1 "${prefix}control_start_round_${round}_"

  # Smart-log at start
  smart_log_file="$OUT_DIR/${prefix}control_start_round_${round}_$(date +%Y%m%d_%H%M%S).smartctl.log"
  echo "[info] Running smartctl for start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  if ! sudo smartctl -a "$DEV" > "$smart_log_file" 2>&1; then
    echo "[warn] smartctl failed for start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  fi

  # Snapshot /proc/interrupts and /proc/softirqs at start
  interrupts_file="$OUT_DIR/${prefix}interrupts_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  softirqs_file="$OUT_DIR/${prefix}softirqs_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Snapshotting /proc/interrupts and /proc/softirqs for start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  cat /proc/interrupts > "$interrupts_file"
  cat /proc/softirqs > "$softirqs_file"

  # Turbostat snapshot at start
  turbostat_file="$OUT_DIR/${prefix}turbostat_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Running turbostat snapshot for 5 seconds at start of round $round" | tee -a "$OUT_DIR/_progress.txt"
  sudo turbostat --interval 1 --num_iterations 5 > "$turbostat_file" 2>&1
  rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "[warn] turbostat failed for start of round $round (rc=$rc)" | tee -a "$OUT_DIR/_progress.txt"
  fi

  # Build list of (mode, uthr, sqp) combinations and shuffle
  local combo_list=()
  for pair in "${uthr_sqp_pairs[@]}"; do
    read -r uthr sqp <<< "$pair"
    for mode in "${modes[@]}"; do
      combo_list+=("${mode} ${uthr} ${sqp}")
    done
  done

  # Sweep combinations in randomized order
  local total_mb
  total_mb="$(calc_total_mb "$block_kb")"
  while IFS= read -r combo; do
    read -r mode uthr sqp <<< "$combo"
    run_one "$mode" "$op" "$block_kb" "$batch" "$total_mb" "$uthr" "$sqp" "${prefix}round_${round}_"
  done < <(printf '%s\n' "${combo_list[@]}" | shuf)

  # Control run at end
  run_one interrupt read 4 1 "$total_mb_control" 1 -1 "${prefix}control_end_round_${round}_"

  # Smart-log at end
  smart_log_file="$OUT_DIR/${prefix}control_end_round_${round}_$(date +%Y%m%d_%H%M%S).smartctl.log"
  echo "[info] Running smartctl for end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  if ! sudo smartctl -a "$DEV" > "$smart_log_file" 2>&1; then
    echo "[warn] smartctl failed for end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  fi

  # Snapshot /proc/interrupts and /proc/softirqs at end
  interrupts_file="$OUT_DIR/${prefix}interrupts_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  softirqs_file="$OUT_DIR/${prefix}softirqs_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Snapshotting /proc/interrupts and /proc/softirqs for end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  cat /proc/interrupts > "$interrupts_file"
  cat /proc/softirqs > "$softirqs_file"

  # Turbostat snapshot at end
  turbostat_file="$OUT_DIR/${prefix}turbostat_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
  echo "[info] Running turbostat snapshot for 5 seconds at end of round $round" | tee -a "$OUT_DIR/_progress.txt"
  sudo turbostat --interval 1 --num_iterations 5 > "$turbostat_file" 2>&1
  rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "[warn] turbostat failed for end of round $round (rc=$rc)" | tee -a "$OUT_DIR/_progress.txt"
  fi

  echo "[info] Round $round complete" | tee -a "$OUT_DIR/_progress.txt"
}

for ((round=1; round<=N_ROUNDS; round++)); do
  run_round "$round"
done

echo "[done] All $N_ROUNDS rounds finished: $OUT_DIR" | tee -a "$OUT_DIR/_progress.txt"
