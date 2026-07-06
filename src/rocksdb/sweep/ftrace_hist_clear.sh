#!/usr/bin/env bash
set -euo pipefail

# Clear histogram data without stopping ftrace.
# Preserves kprobe/synthetic event registration; only resets histogram counters.
# Call between per-mode measurements to avoid histogram priming across modes.
#
# Usage: $0 <device_path>

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <device_path>" >&2
  echo "Example: $0 /dev/disk/by-id/nvme-INTEL_SSDPF2KX038T1_XXXX" >&2
  exit 1
fi

DEVICE_PATH=$1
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

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

get_nvme_name() {
  local dev_path=$1
  local real_dev
  real_dev=$(readlink -f "$dev_path")
  if [[ $real_dev =~ /dev/(nvme[0-9]+) ]]; then
    echo "${BASH_REMATCH[1]}"
  else
    echo "" >&2
    return 1
  fi
}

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

clear_histogram_trigger() {
  local event=$1
  local trigger_path="${TRACEFS}/events/${event}/trigger"
  if [[ ! -e "${trigger_path}" ]]; then
    return 0
  fi
  local trigger_content
  if [[ -n "${SUDO_BIN}" ]]; then
    trigger_content=$(${SUDO_BIN} cat "${trigger_path}" 2>/dev/null || true)
  else
    trigger_content=$(cat "${trigger_path}" 2>/dev/null || true)
  fi
  if [[ -z "${trigger_content}" ]]; then
    return 0
  fi
  local triggers
  triggers=$(echo "${trigger_content}" | grep 'hist:' || true)
  if [[ -n "${triggers}" ]]; then
    while IFS= read -r trigger_line; do
      if [[ -n "${trigger_line}" && "${trigger_line}" =~ hist: ]]; then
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

# Recreate base histogram triggers (identical to ftrace_hist_start.sh)
recreate_histogram_triggers() {
  echo "[info] Recreating histogram triggers"

  # 1. io_uring_submit_req
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=ctx,req:size=131072:ts0=common_timestamp.usecs" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/io_uring/io_uring_submit_req/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=ctx,req:size=131072:ts0=common_timestamp.usecs" | \
      tee "${TRACEFS}/events/io_uring/io_uring_submit_req/trigger" >/dev/null
  fi

  # 2. io_uring_complete
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=ctx,req:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(io_uring.io_uring_submit_req).uring_latency(ctx,req,\$lat)" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/io_uring/io_uring_complete/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=ctx,req:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(io_uring.io_uring_submit_req).uring_latency(ctx,req,\$lat)" | \
      tee "${TRACEFS}/events/io_uring/io_uring_complete/trigger" >/dev/null
  fi

  # 3. blk_mq_start_request
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=rq:size=131072:ts0=common_timestamp.usecs" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_mq_start_request/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=rq:size=131072:ts0=common_timestamp.usecs" | \
      tee "${TRACEFS}/events/kprobes/blk_mq_start_request/trigger" >/dev/null
  fi

  # 4a. blk_end_remote
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_remote(rq,\$lat)" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_end_remote/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_remote(rq,\$lat)" | \
      tee "${TRACEFS}/events/kprobes/blk_end_remote/trigger" >/dev/null
  fi

  # 4b. blk_end_direct
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_direct(rq,\$lat)" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_end_direct/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_direct(rq,\$lat)" | \
      tee "${TRACEFS}/events/kprobes/blk_end_direct/trigger" >/dev/null
  fi

  # 5. nvme_setup_cmd
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:ts0=common_timestamp.usecs" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_setup_cmd/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:ts0=common_timestamp.usecs" | \
      tee "${TRACEFS}/events/nvme/nvme_setup_cmd/trigger" >/dev/null
  fi

  # 6. nvme_complete_rq
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(nvme.nvme_setup_cmd).nvme_latency(ctrl_id,qid,cid,\$lat)" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_complete_rq/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(nvme.nvme_setup_cmd).nvme_latency(ctrl_id,qid,cid,\$lat)" | \
      tee "${TRACEFS}/events/nvme/nvme_complete_rq/trigger" >/dev/null
  fi
}

# Recreate synthetic event histogram buckets (HIST_BUCKET_US=10, HIST_RANGE_US=2000)
recreate_synthetic_histogram_triggers() {
  echo "[info] Recreating synthetic event histogram triggers"

  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=uring_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/uring_latency/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=uring_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/uring_latency/trigger"
  else
    echo 'hist:name=uring_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/uring_latency/trigger"
    echo 'hist:name=uring_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/uring_latency/trigger"
  fi

  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=block_remote_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/block_latency_remote/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=block_remote_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/block_latency_remote/trigger"
  else
    echo 'hist:name=block_remote_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/block_latency_remote/trigger"
    echo 'hist:name=block_remote_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/block_latency_remote/trigger"
  fi

  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=block_direct_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/block_latency_direct/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=block_direct_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/block_latency_direct/trigger"
  else
    echo 'hist:name=block_direct_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/block_latency_direct/trigger"
    echo 'hist:name=block_direct_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/block_latency_direct/trigger"
  fi

  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=nvme_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/nvme_latency/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=nvme_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/nvme_latency/trigger"
  else
    echo 'hist:name=nvme_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/nvme_latency/trigger"
    echo 'hist:name=nvme_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/nvme_latency/trigger"
  fi
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

echo "[info] Clearing histogram data for RocksDB WAL (without stopping ftrace)"

NVME_NAME=$(get_nvme_name "$DEVICE_PATH") || {
  echo "[error] Failed to get NVMe device name from $DEVICE_PATH" >&2
  exit 1
}

echo "[info] Clearing base event histogram triggers"
clear_histogram_trigger "io_uring/io_uring_submit_req"
clear_histogram_trigger "io_uring/io_uring_complete"
clear_histogram_trigger "kprobes/blk_mq_start_request"
clear_histogram_trigger "kprobes/blk_end_remote"
clear_histogram_trigger "kprobes/blk_end_direct"
clear_histogram_trigger "nvme/nvme_setup_cmd"
clear_histogram_trigger "nvme/nvme_complete_rq"

echo "[info] Clearing synthetic event histogram triggers"
clear_histogram_trigger "synthetic/uring_latency"
clear_histogram_trigger "synthetic/block_latency_remote"
clear_histogram_trigger "synthetic/block_latency_direct"
clear_histogram_trigger "synthetic/nvme_latency"

recreate_histogram_triggers
recreate_synthetic_histogram_triggers

echo "[info] Histogram data cleared — ftrace remains active"
