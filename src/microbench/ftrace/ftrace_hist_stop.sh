#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <device_path> [<output-dir>]" >&2
  echo "Example: $0 /dev/disk/by-id/nvme-XXX_XXXX_XXXXX /path/to/output_dir" >&2
  echo "If <output-dir> is omitted, histograms are NOT saved before teardown." >&2
  exit 1
fi

DEVICE_PATH=$1
OUTPUT_DIR="${2:-}"
TRACEFS=${TRACEFS:-/sys/kernel/tracing}
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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

write_node() {
  local rel_path=$1
  local value=$2
  local abs_path="${TRACEFS}/${rel_path}"

  if [[ ! -e "${abs_path}" ]]; then
    echo "WARN: ${abs_path} not found" >&2
    return 0
  fi

  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "${value}" | ${SUDO_BIN} tee "${abs_path}" >/dev/null
  else
    printf '%s\n' "${value}" | tee "${abs_path}" >/dev/null
  fi
}

clear_trace_buffer() {
  local abs_path="${TRACEFS}/trace"
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '' | ${SUDO_BIN} tee "${abs_path}" >/dev/null 2>&1
  else
    : > "${abs_path}"
  fi
}

# Reset histogram triggers for an event
reset_hist_trigger() {
  local event=$1
  local trigger_path="${TRACEFS}/events/${event}/trigger"
  
  if [[ ! -e "${trigger_path}" ]]; then
    return 0
  fi
  
  # Read all triggers from the file
  local trigger_content
  if [[ -n "${SUDO_BIN}" ]]; then
    trigger_content=$(${SUDO_BIN} cat "${trigger_path}" 2>/dev/null || true)
  else
    trigger_content=$(cat "${trigger_path}" 2>/dev/null || true)
  fi
  
  if [[ -z "${trigger_content}" ]]; then
    return 0
  fi
  
  # Extract hist: lines and remove each trigger
  local triggers
  triggers=$(echo "${trigger_content}" | grep 'hist:' || true)
  
  if [[ -n "${triggers}" ]]; then
    while IFS= read -r trigger_line; do
      if [[ -n "${trigger_line}" && "${trigger_line}" =~ hist: ]]; then
        # Remove leading/trailing whitespace
        trigger_line=$(echo "${trigger_line}" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
        if [[ -n "${SUDO_BIN}" ]]; then
          echo "!${trigger_line}" | ${SUDO_BIN} tee "${trigger_path}" >/dev/null 2>&1 || true
        else
          echo "!${trigger_line}" > "${trigger_path}" 2>/dev/null || true
        fi
      fi
    done <<< "${triggers}"
  fi
}

# Reset kprobe histogram triggers with hardcoded trigger strings
reset_kprobe_hist_trigger() {
  local event=$1
  local trigger_path="${TRACEFS}/events/${event}/trigger"
  
  if [[ ! -e "${trigger_path}" ]]; then
    return 0
  fi
  
  # Hardcoded trigger string for kprobe events (blk_mq_start_request and blk_mq_end_request)
  local hist_trigger="hist:keys=rq:vals=hitcount:ts0=common_timestamp.usecs:sort=hitcount:size=131072:clock=global"
  
  echo "[debug] Removing trigger from ${event}"
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '!%s\n' "${hist_trigger}" | ${SUDO_BIN} tee "${trigger_path}" >/dev/null || {
      echo "[warn] Failed to remove trigger from ${event}" >&2
      return 1
    }
  else
    printf '!%s\n' "${hist_trigger}" > "${trigger_path}" || {
      echo "[warn] Failed to remove trigger from ${event}" >&2
      return 1
    }
  fi
  echo "[debug] Successfully removed trigger from ${event}"
}

# Remove all synthetic events
clear_synthetic_events() {
  local synthetic_path="${TRACEFS}/synthetic_events"
  
  if [[ ! -e "${synthetic_path}" ]]; then
    echo "[warn] synthetic_events not found" >&2
    return 0
  fi
  
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '' | ${SUDO_BIN} tee "${synthetic_path}" >/dev/null 2>&1
  else
    : > "${synthetic_path}"
  fi
}

# Remove all kprobe events
clear_kprobe_events() {
  local kprobe_path="${TRACEFS}/kprobe_events"
  
  if [[ ! -e "${kprobe_path}" ]]; then
    echo "[warn] kprobe_events not found" >&2
    return 0
  fi
  
  # Disable all kprobe events first before clearing
  if [[ -d "${TRACEFS}/events/kprobes" ]]; then
    if [[ -n "${SUDO_BIN}" ]]; then
      echo 0 | ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/enable" >/dev/null 2>&1 || true
    else
      echo 0 > "${TRACEFS}/events/kprobes/enable" 2>/dev/null || true
    fi
  fi
  
  # Clear all kprobe events
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '' | ${SUDO_BIN} tee "${kprobe_path}" >/dev/null 2>&1 || true
  else
    : > "${kprobe_path}" 2>/dev/null || true
  fi
}

# Clear event filter
clear_event_filter() {
  local event=$1
  local filter_path="${TRACEFS}/events/${event}/filter"
  
  if [[ ! -e "${filter_path}" ]]; then
    return 0
  fi
  
  if [[ -n "${SUDO_BIN}" ]]; then
    echo 0 | ${SUDO_BIN} tee "${filter_path}" >/dev/null 2>&1
  else
    echo 0 > "${filter_path}"
  fi
}

# Save histogram data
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

echo "[info] Stopping ftrace histogram tracing"

# Stop tracing
write_node "tracing_on" 0

# Disable synthetic events
write_node "events/synthetic/uring_latency/enable" 0
write_node "events/synthetic/block_latency_remote/enable" 0
write_node "events/synthetic/block_latency_direct/enable" 0
write_node "events/synthetic/nvme_latency/enable" 0

echo "[info] Synthetic events disabled"

# Save histogram data if an output directory was requested.
# Delegates to ftrace_hist_save.sh which snapshots all histograms without
# touching triggers or synthetic events (those are torn down below).
if [[ -n "${OUTPUT_DIR}" ]]; then
  echo "[info] Collecting histogram data via ftrace_hist_save.sh"
  "${SCRIPT_DIR}/ftrace_hist_save.sh" "${DEVICE_PATH}" "${OUTPUT_DIR}"
fi

# Reset histogram triggers on synthetic events
echo "[info] Resetting synthetic event histogram triggers"
reset_hist_trigger "synthetic/uring_latency"
reset_hist_trigger "synthetic/block_latency_remote"
reset_hist_trigger "synthetic/block_latency_direct"
reset_hist_trigger "synthetic/nvme_latency"

# Reset histogram triggers on original events
echo "[info] Resetting histogram triggers"
reset_hist_trigger "io_uring/io_uring_submit_req"
reset_hist_trigger "io_uring/io_uring_complete"

# Reset kprobe histogram triggers with hardcoded strings
# IMPORTANT: Delete in correct order - remove referencing trigger first (blk_mq_end_request)
# then the referenced trigger (blk_mq_start_request), due to onmatch dependency
echo "[info] Resetting kprobe histogram triggers"
reset_kprobe_hist_trigger "kprobes/blk_end_remote"
reset_kprobe_hist_trigger "kprobes/blk_end_direct"
reset_kprobe_hist_trigger "kprobes/blk_mq_start_request"

reset_hist_trigger "nvme/nvme_setup_cmd"
reset_hist_trigger "nvme/nvme_complete_rq"

# Clear event filters
echo "[info] Clearing event filters"
clear_event_filter "kprobes/blk_mq_start_request"
clear_event_filter "kprobes/blk_end_remote"
clear_event_filter "kprobes/blk_end_direct"
clear_event_filter "nvme/nvme_setup_cmd"

# Clear synthetic events
echo "[info] Clearing synthetic events"
clear_synthetic_events

# Clear kprobe events
echo "[info] Clearing kprobe events"
clear_kprobe_events

clear_trace_buffer

# Reset tracer to nop to avoid overhead
write_node "current_tracer" "nop"
echo "[info] Reset current_tracer to nop"

if [[ -n "${OUTPUT_DIR}" ]]; then
  echo "[info] Histogram data saved to ${OUTPUT_DIR}/"
else
  echo "[info] Teardown complete (no output directory given; histograms were not saved)"
fi

