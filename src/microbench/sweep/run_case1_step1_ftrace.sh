#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  ./run_case1_step1_ftrace.sh [--modes MODE,...] /dev/<blockdev> [N_ROUNDS] [OUT_DIR]

Case 1: 128KB write, batch=4
- Tests with uthr/sqp: 1/2
- Uses ftrace_hist_start_common.sh for ftrace configuration (bucket=10us, range=2000us)

Sweeps N_ROUNDS of rounds, alternating between block A (ftrace off) and block B (ftrace on).
Each block contains 1 round. Blocks alternate: A, B, A, B, ...
Each block sweeps all modes in randomized order.

Parameters:
  - modes: interrupt, sqpoll, iopoll, sqpoll_iopoll (default: all four)
    --modes MODE,...  restrict to a comma-separated subset, e.g. interrupt,sqpoll
  - op: write
  - block_kb: 128
  - batch: 4
  - total size: approx (IO size * 1024^2) * 1.05, rounded up to MiB
  - user_thread_core: 1
  - sq_poller_core: 2
  - Each block randomizes the order of modes
  - Insert short_warmup between blocks

Outputs:
  - Each trial writes a dedicated log file with block type (ftrace_on/off) prefix and round ID.
  - MEASURE_LATENCY is always enabled.
  - Progress logged to _progress.txt

Examples:
  ./run_case1_step1_ftrace.sh /dev/nvme0n1 4 results/sweep_case1_$(date +%Y%m%d_%H%M%S)
  # Loop-device smoke test (iopoll unsupported on loop devices):
  ./run_case1_step1_ftrace.sh --modes interrupt,sqpoll /dev/loop7 1 /tmp/out_loop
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
OUT_DIR="${3:-results/case1_ftrace_$(date +%Y%m%d_%H%M%S)}"

# Case 1 settings
op="write"
block_kb=128
batch=4
user_thread_core=1
sq_poller_core=2

# Get script directory for ftrace helpers
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${SCRIPT_DIR}/../uring_bench"
FTRACE_START="${SCRIPT_DIR}/../ftrace/ftrace_hist_start_common.sh"
FTRACE_STOP="${SCRIPT_DIR}/../ftrace/ftrace_hist_stop.sh"
FTRACE_SAVE="${SCRIPT_DIR}/../ftrace/ftrace_hist_save.sh"
FTRACE_CLEAR="${SCRIPT_DIR}/../ftrace/ftrace_hist_clear_common.sh"
FTRACE_HIST_BUCKET_US=10
FTRACE_HIST_RANGE_US=2000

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

# Track if ftrace is currently active for cleanup
FTRACE_ACTIVE=0

# Cleanup function to ensure ftrace is disabled on exit
cleanup_ftrace() {
  if [[ $FTRACE_ACTIVE -eq 1 ]]; then
    echo "[warn] Cleaning up ftrace on script exit" >&2
    "$FTRACE_STOP" "$DEV" "$OUT_DIR/_cleanup_ftrace_result.trace" || true
    FTRACE_ACTIVE=0
  fi
}

trap cleanup_ftrace EXIT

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

# Short warmup: shorter version for between blocks
run_short_warmup() {
  local prefix="${1:-}"
  echo "[info] Running short warmup random write (4KB, 512MB)..." | tee -a "$OUT_DIR/_progress.txt"
  run_one interrupt write 4 32 512 1 -1 "${prefix}short_warmup_"
}

# Run a block (A or B)
run_block() {
  local block_type="$1"  # A or B
  local start_round="$2"
  local end_round="$3"

  local prefix
  if [[ "$block_type" == "A" ]]; then
    prefix="ftrace_off_"
    echo "[info] Starting block A (ftrace off) rounds $start_round to $end_round" | tee -a "$OUT_DIR/_progress.txt"
  else
    prefix="ftrace_on_"
    echo "[info] Starting block B (ftrace on) rounds $start_round to $end_round" | tee -a "$OUT_DIR/_progress.txt"
    # Note: ftrace will be started before each mode measurement (after control run)
  fi

  for round in $(seq "$start_round" "$end_round"); do
    echo "[info] Starting round $round of block $block_type" | tee -a "$OUT_DIR/_progress.txt"

    # Start ftrace once for Block B at the beginning of each round
    if [[ "$block_type" == "B" ]]; then
      echo "[info] Enabling ftrace for round $round in block B" | tee -a "$OUT_DIR/_progress.txt"
      "$FTRACE_START" "$DEV" "$FTRACE_HIST_BUCKET_US" "$FTRACE_HIST_RANGE_US" || {
        echo "[error] Failed to start ftrace for round $round" | tee -a "$OUT_DIR/_progress.txt" >&2
        return 1
      }
      FTRACE_ACTIVE=1
    fi

    # Control run at start
    run_one interrupt read 4 1 "$total_mb_control" 1 -1 "${prefix}control_start_round_${round}_"

    # Smart-log
    smart_log_file="$OUT_DIR/${prefix}control_start_round_${round}_$(date +%Y%m%d_%H%M%S).smartctl.log"
    echo "[info] Running smartctl for start of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    if ! sudo smartctl -a "$DEV" > "$smart_log_file" 2>&1; then
      echo "[warn] smartctl failed for start of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    fi

    # Snapshot /proc/interrupts and /proc/softirqs
    interrupts_file="$OUT_DIR/${prefix}interrupts_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
    softirqs_file="$OUT_DIR/${prefix}softirqs_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
    echo "[info] Snapshotting /proc/interrupts and /proc/softirqs for start of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    cat /proc/interrupts > "$interrupts_file"
    cat /proc/softirqs > "$softirqs_file"

    # Turbostat snapshot
    turbostat_file="$OUT_DIR/${prefix}turbostat_start_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
    echo "[info] Running turbostat snapshot for 5 seconds at start of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    sudo turbostat --interval 1 --num_iterations 5 > "$turbostat_file" 2>&1
    rc=$?
    if [[ $rc -ne 0 ]]; then
      echo "[warn] turbostat failed for start of round $round in block $block_type (rc=$rc)" | tee -a "$OUT_DIR/_progress.txt"
    fi

    # Sweep modes with randomized order
    total_mb="$(calc_total_mb "$block_kb")"
    for mode in $(shuf -e "${modes[@]}"); do
      if [[ "$block_type" == "B" ]]; then
        # Clear histogram before each mode's measurement to resolve priming issue
        echo "[info] Clearing histogram data before mode $mode in round $round" | tee -a "$OUT_DIR/_progress.txt"
        "$FTRACE_CLEAR" "$DEV" "$FTRACE_HIST_BUCKET_US" "$FTRACE_HIST_RANGE_US" || {
          echo "[warn] Failed to clear histogram for mode $mode" | tee -a "$OUT_DIR/_progress.txt" >&2
        }
      fi
      run_one "$mode" "$op" "$block_kb" "$batch" "$total_mb" "$user_thread_core" "$sq_poller_core" "${prefix}round_${round}_"
      if [[ "$block_type" == "B" ]]; then
        # Save a per-mode histogram snapshot immediately after each measurement.
        # This ensures each mode's histogram data is captured before the next
        # mode's FTRACE_CLEAR wipes the counters.
        local save_ts
        save_ts="$(date +%Y%m%d_%H%M%S)"
        local save_dir="$OUT_DIR/${prefix}round_${round}_mode_${mode}_ftrace_results_${save_ts}.trace"
        echo "[info] Saving histogram snapshot for mode $mode in round $round" | tee -a "$OUT_DIR/_progress.txt"
        "$FTRACE_SAVE" "$DEV" "$save_dir" || {
          echo "[warn] Failed to save histogram for mode $mode in round $round" | tee -a "$OUT_DIR/_progress.txt" >&2
        }
      fi
    done

    # Control run at end
    run_one interrupt read 4 1 "$total_mb_control" 1 -1 "${prefix}control_end_round_${round}_"

    # Stop ftrace at the end of Block B round.
    # Per-mode histogram snapshots were already saved above; no output dir needed here.
    if [[ "$block_type" == "B" ]]; then
      echo "[info] Stopping ftrace for round $round" | tee -a "$OUT_DIR/_progress.txt"
      "$FTRACE_STOP" "$DEV" || {
        echo "[warn] Failed to stop ftrace for round $round" | tee -a "$OUT_DIR/_progress.txt" >&2
      }
      FTRACE_ACTIVE=0
    fi

    # Smart-log at end
    smart_log_file="$OUT_DIR/${prefix}control_end_round_${round}_$(date +%Y%m%d_%H%M%S).smartctl.log"
    echo "[info] Running smartctl for end of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    if ! sudo smartctl -a "$DEV" > "$smart_log_file" 2>&1; then
      echo "[warn] smartctl failed for end of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    fi

    # Snapshot /proc/interrupts and /proc/softirqs
    interrupts_file="$OUT_DIR/${prefix}interrupts_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
    softirqs_file="$OUT_DIR/${prefix}softirqs_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
    echo "[info] Snapshotting /proc/interrupts and /proc/softirqs for end of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    cat /proc/interrupts > "$interrupts_file"
    cat /proc/softirqs > "$softirqs_file"

    # Turbostat snapshot
    turbostat_file="$OUT_DIR/${prefix}turbostat_end_round_${round}_$(date +%Y%m%d_%H%M%S).txt"
    echo "[info] Running turbostat snapshot for 5 seconds at end of round $round in block $block_type" | tee -a "$OUT_DIR/_progress.txt"
    sudo turbostat --interval 1 --num_iterations 5 > "$turbostat_file" 2>&1
    rc=$?
    if [[ $rc -ne 0 ]]; then
      echo "[warn] turbostat failed for end of round $round in block $block_type (rc=$rc)" | tee -a "$OUT_DIR/_progress.txt"
    fi

    echo "[info] Round $round of block $block_type complete" | tee -a "$OUT_DIR/_progress.txt"
  done
}

# Determine block order: alternating A and B starting with A (ABABAB...)
# Each block contains 1 round
block_order=()
block_types=("A" "B")

for ((i=0; i<N_ROUNDS; i++)); do
  current_block_type="${block_types[$((i % 2))]}"
  block_order+=("$current_block_type 1")
done

current_round=1
for block_info in "${block_order[@]}"; do
  IFS=' ' read -r block_type rounds_in_block <<< "$block_info"
  end_round=$((current_round + rounds_in_block - 1))

  run_block "$block_type" "$current_round" "$end_round"

  # Case 1 is write, run warmup between blocks
  run_short_warmup "${block_type}_post_"

  current_round=$((end_round + 1))
done

echo "[done] All $N_ROUNDS rounds finished in blocks: $OUT_DIR" | tee -a "$OUT_DIR/_progress.txt"
