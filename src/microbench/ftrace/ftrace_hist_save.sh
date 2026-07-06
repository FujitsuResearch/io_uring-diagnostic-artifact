#!/usr/bin/env bash
set -euo pipefail

# ftrace_hist_save.sh - Save ftrace histogram data WITHOUT stopping tracing.
#
# Snapshots the current state of all latency histograms to an output directory.
# Tracing continues uninterrupted so this can be called after each mode's
# measurement while keeping ftrace active for the next mode.
#
# Usage: $0 <device_path> <output-dir>
# Example: $0 /dev/nvme0n1 results/sweep/ftrace_on_round_1_mode_interrupt_ftrace_results_20260307_120000.trace

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <device_path> <output-dir>" >&2
  echo "Saves current histogram snapshots to <output-dir>. Does NOT stop tracing." >&2
  exit 1
fi

DEVICE_PATH=$1
OUTPUT_DIR=$2
TRACEFS=${TRACEFS:-/sys/kernel/tracing}

if [[ ! -d "${TRACEFS}" ]]; then
  echo "tracefs not mounted at ${TRACEFS}" >&2
  exit 1
fi

if [[ ! -e "${DEVICE_PATH}" ]]; then
  echo "Device not found: ${DEVICE_PATH}" >&2
  exit 1
fi

if [[ -n "${SUDO:-}" ]]; then
  SUDO_BIN=${SUDO}
elif [[ $EUID -ne 0 ]]; then
  SUDO_BIN=sudo
else
  SUDO_BIN=""
fi

# Save histogram data from a tracefs hist file to an output file.
# Continues gracefully if the source file does not exist.
save_histogram() {
  local event=$1
  local output_file=$2
  local hist_path="${TRACEFS}/events/${event}/hist"

  if [[ ! -e "${hist_path}" ]]; then
    echo "[warn] Histogram file not found: ${hist_path}" >&2
    return 0
  fi

  echo "[info] Saving histogram for ${event} to ${output_file}"
  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} cat "${hist_path}" > "${output_file}"
  else
    cat "${hist_path}" > "${output_file}"
  fi
}

mkdir -p "${OUTPUT_DIR}"

echo "[info] Saving ftrace histogram snapshot to ${OUTPUT_DIR}/"

# Latency distribution histograms (log2 + linear sections per file)
save_histogram "synthetic/uring_latency"        "${OUTPUT_DIR}/uring_latency_distribution.txt"
save_histogram "synthetic/block_latency_remote" "${OUTPUT_DIR}/block_latency_remote_distribution.txt"
save_histogram "synthetic/block_latency_direct" "${OUTPUT_DIR}/block_latency_direct_distribution.txt"
save_histogram "synthetic/nvme_latency"         "${OUTPUT_DIR}/nvme_latency_distribution.txt"

# Pairing histograms (onmatch triggers)
save_histogram "io_uring/io_uring_complete"  "${OUTPUT_DIR}/uring_pairing_hist.txt"
save_histogram "kprobes/blk_end_remote"      "${OUTPUT_DIR}/block_remote_pairing_hist.txt"
save_histogram "kprobes/blk_end_direct"      "${OUTPUT_DIR}/block_direct_pairing_hist.txt"
save_histogram "nvme/nvme_complete_rq"       "${OUTPUT_DIR}/nvme_pairing_hist.txt"

# Start-event count histograms
save_histogram "io_uring/io_uring_submit_req"    "${OUTPUT_DIR}/uring_submit_hist.txt"
save_histogram "kprobes/blk_mq_start_request"    "${OUTPUT_DIR}/block_issue_hist.txt"
save_histogram "nvme/nvme_setup_cmd"             "${OUTPUT_DIR}/nvme_setup_hist.txt"

# Raw synthetic event trace (individual events in ring buffer)
echo "[info] Saving synthetic event trace"
if [[ -n "${SUDO_BIN}" ]]; then
  ${SUDO_BIN} cat "${TRACEFS}/trace" > "${OUTPUT_DIR}/synthetic_events_trace.txt"
else
  cat "${TRACEFS}/trace" > "${OUTPUT_DIR}/synthetic_events_trace.txt"
fi

echo "[info] Histogram snapshot saved to ${OUTPUT_DIR}/"
