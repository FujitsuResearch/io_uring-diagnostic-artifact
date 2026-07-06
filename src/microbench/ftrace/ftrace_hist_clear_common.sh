#!/usr/bin/env bash
set -euo pipefail

# Common ftrace histogram clear script.
# Clears histogram data without disabling ftrace, then recreates triggers.
# Solves priming problem by resetting histogram state before each measurement.
#
# Usage: $0 <device_path> <bucket_us> <range_us>
#   bucket_us : linear histogram bucket width in microseconds
#   range_us  : upper limit of the linear range in microseconds
#
# Example (Case2a: 4KB, batch=32):   $0 /dev/nvme0n1 2  500
# Example (Case2b: 128KB, batch=4):  $0 /dev/nvme0n1 10 2000

if [[ $# -lt 3 ]]; then
  echo "Usage: $0 <device_path> <bucket_us> <range_us>" >&2
  echo "Example: $0 /dev/disk/by-id/nvme-XXX_XXXX_XXXXX 2 500" >&2
  echo "This will clear histogram data without stopping ftrace" >&2
  exit 1
fi

DEVICE_PATH=$1
HIST_BUCKET_US=$2
HIST_RANGE_US=$3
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

# Get NVMe device name
get_nvme_name() {
  local dev_path=$1
  local real_dev
  
  # Resolve symlink to actual device path
  real_dev=$(readlink -f "$dev_path")
  
  # Extract nvme name from path like /dev/nvmeX or /dev/nvmeXnYpZ
  if [[ $real_dev =~ /dev/(nvme[0-9]+) ]]; then
    echo "${BASH_REMATCH[1]}"
  else
    echo "" >&2
    return 1
  fi
}

clear_histogram_trigger() {
  local event=$1
  local trigger_path="${TRACEFS}/events/${event}/trigger"
  
  if [[ ! -e "${trigger_path}" ]]; then
    return 0
  fi
  
  # Read current trigger
  local trigger_content
  if [[ -n "${SUDO_BIN}" ]]; then
    trigger_content=$(${SUDO_BIN} cat "${trigger_path}" 2>/dev/null || true)
  else
    trigger_content=$(cat "${trigger_path}" 2>/dev/null || true)
  fi
  
  if [[ -z "${trigger_content}" ]]; then
    return 0
  fi
  
  # Extract and remove hist triggers
  local triggers
  triggers=$(echo "${trigger_content}" | grep 'hist:' || true)
  
  if [[ -n "${triggers}" ]]; then
    while IFS= read -r trigger_line; do
      if [[ -n "${trigger_line}" && "${trigger_line}" =~ hist: ]]; then
        # Remove leading/trailing whitespace
        trigger_line=$(echo "${trigger_line}" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
        # Delete the trigger with ! prefix
        if [[ -n "${SUDO_BIN}" ]]; then
          echo "!${trigger_line}" | ${SUDO_BIN} tee "${trigger_path}" >/dev/null 2>&1 || true
        else
          echo "!${trigger_line}" > "${trigger_path}" 2>/dev/null || true
        fi
      fi
    done <<< "${triggers}"
  fi
}

# Recreate histogram triggers for base events
recreate_histogram_triggers() {
  local nvme_name=$1
  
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
  
  # 4a. blk_end_remote (blk_mq_complete_request_remote): remote-CPU completion path
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_remote(rq,\$lat)" | \
      ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_end_remote/trigger" >/dev/null
  else
    printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_remote(rq,\$lat)" | \
      tee "${TRACEFS}/events/kprobes/blk_end_remote/trigger" >/dev/null
  fi

  # 4b. blk_end_direct (blk_mq_complete_request): direct/softirq completion path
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

# Recreate synthetic event histogram triggers
# Bucketing: linear bucket_us µs buckets up to range_us, plus full-range log2.
recreate_synthetic_histogram_triggers() {
  echo "[info] Recreating synthetic event histogram triggers (bucket=${HIST_BUCKET_US}us, range=${HIST_RANGE_US}us)"
  
  # 1. uring_latency histograms
  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=uring_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/uring_latency/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=uring_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}' >> ${TRACEFS}/events/synthetic/uring_latency/trigger"
  else
    echo "hist:name=uring_log2:keys=lat.log2:vals=hitcount:sort=lat" > "${TRACEFS}/events/synthetic/uring_latency/trigger"
    echo "hist:name=uring_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}" >> "${TRACEFS}/events/synthetic/uring_latency/trigger"
  fi
  
  # 2a. block_latency_remote histograms
  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=block_remote_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/block_latency_remote/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=block_remote_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}' >> ${TRACEFS}/events/synthetic/block_latency_remote/trigger"
  else
    echo "hist:name=block_remote_log2:keys=lat.log2:vals=hitcount:sort=lat" > "${TRACEFS}/events/synthetic/block_latency_remote/trigger"
    echo "hist:name=block_remote_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}" >> "${TRACEFS}/events/synthetic/block_latency_remote/trigger"
  fi
  
  # 2b. block_latency_direct histograms
  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=block_direct_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/block_latency_direct/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=block_direct_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}' >> ${TRACEFS}/events/synthetic/block_latency_direct/trigger"
  else
    echo "hist:name=block_direct_log2:keys=lat.log2:vals=hitcount:sort=lat" > "${TRACEFS}/events/synthetic/block_latency_direct/trigger"
    echo "hist:name=block_direct_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}" >> "${TRACEFS}/events/synthetic/block_latency_direct/trigger"
  fi
  
  # 3. nvme_latency histograms
  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} sh -c "echo 'hist:name=nvme_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/nvme_latency/trigger"
    ${SUDO_BIN} sh -c "echo 'hist:name=nvme_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}' >> ${TRACEFS}/events/synthetic/nvme_latency/trigger"
  else
    echo "hist:name=nvme_log2:keys=lat.log2:vals=hitcount:sort=lat" > "${TRACEFS}/events/synthetic/nvme_latency/trigger"
    echo "hist:name=nvme_linear:keys=lat.buckets=${HIST_BUCKET_US}:vals=hitcount:sort=lat if lat<${HIST_RANGE_US}" >> "${TRACEFS}/events/synthetic/nvme_latency/trigger"
  fi
}

echo "[info] Clearing histogram data (bucket=${HIST_BUCKET_US}us, range=${HIST_RANGE_US}us, without stopping ftrace)"

# Get NVMe device name
NVME_NAME=$(get_nvme_name "$DEVICE_PATH") || {
  echo "[error] Failed to get NVMe device name from $DEVICE_PATH" >&2
  exit 1
}

# Clear all histogram triggers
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

# Recreate all histogram triggers in correct order
recreate_histogram_triggers "$NVME_NAME"
recreate_synthetic_histogram_triggers

echo "[info] Histogram data cleared successfully"
echo "[info] ftrace remains active and ready for next measurement"
