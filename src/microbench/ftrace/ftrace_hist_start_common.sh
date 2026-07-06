#!/usr/bin/env bash
set -euo pipefail

# Common ftrace histogram start script.
# Parameterizes histogram bucketing so case-specific wrappers stay trivially thin.
#
# Usage: $0 <device_path> <bucket_us> <range_us>
#   bucket_us : linear histogram bucket width in microseconds
#   range_us  : upper limit of the linear range in microseconds
#
# Example (Case2a: 4KB, batch=32):   $0 /dev/nvme0n1 2  500
# Example (Case2b: 128KB, batch=4):  $0 /dev/nvme0n1 10 2000
#
# Latency bucketing applied to each synthetic event:
# - <range_us: linear, bucket_us µs buckets
# - Full range: log2

if [[ $# -lt 3 ]]; then
  echo "Usage: $0 <device_path> <bucket_us> <range_us>" >&2
  echo "Example: $0 /dev/disk/by-id/nvme-XXXX_XXXXXX_XXXXX 2 500" >&2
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

# Resolve device path to nvme device name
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

# Get block device major:minor for block event filtering
get_block_device_major_minor() {
  local nvme_name=$1
  local block_dev_path="/sys/class/block/${nvme_name}n1/dev"
  
  # Try nvmeXnY format first
  if [[ ! -f "$block_dev_path" ]]; then
    # Fallback to nvmeX (without n1)
    block_dev_path="/sys/class/block/${nvme_name}/dev"
  fi
  
  if [[ ! -f "$block_dev_path" ]]; then
    echo "[error] Could not find block device for ${nvme_name}" >&2
    return 1
  fi
  
  # Return maj:min format
  cat "$block_dev_path"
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

clear_trace_buffer() {
  local abs_path="${TRACEFS}/trace"
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '' | ${SUDO_BIN} tee "${abs_path}" >/dev/null 2>&1
  else
    : > "${abs_path}"
  fi
}

# Register kprobes for blk_mq request tracking
register_blk_mq_kprobes() {
  local kprobe_file="${TRACEFS}/kprobe_events"
  if [[ ! -w "${kprobe_file}" && -z "${SUDO_BIN}" ]]; then
    echo "[error] Cannot write to ${kprobe_file}" >&2
    return 1
  fi
  
  # Disable and clear any existing kprobe events before registering new ones
  echo "[info] Clearing any existing kprobe events"
  if [[ -d "${TRACEFS}/events/kprobes" ]]; then
    if [[ -n "${SUDO_BIN}" ]]; then
      echo 0 | ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/enable" >/dev/null 2>&1 || true
    else
      echo 0 > "${TRACEFS}/events/kprobes/enable" 2>/dev/null || true
    fi
  fi
  
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '' | ${SUDO_BIN} tee "${kprobe_file}" >/dev/null 2>&1 || true
  else
    : > "${kprobe_file}" 2>/dev/null || true
  fi
  
  echo "[info] Registering blk_mq kprobe events"
  
  if [[ -n "${SUDO_BIN}" ]]; then
    ${SUDO_BIN} tee "${kprobe_file}" >/dev/null <<'KPROBE_EOF'
p:blk_mq_start_request blk_mq_start_request rq=$arg1
# Two end probes to cover both completion paths observed on this platform:
#  - blk_end_remote: blk_mq_complete_request_remote (IOPOLL/SQPOLL remote-CPU completion path)
#  - blk_end_direct: blk_mq_complete_request (direct/softirq completion path)
# Each fires independently; Python merges the two distributions for block latency.
p:blk_end_remote blk_mq_complete_request_remote rq=$arg1
p:blk_end_direct blk_mq_complete_request rq=$arg1
KPROBE_EOF
  else
    tee "${kprobe_file}" >/dev/null <<'KPROBE_EOF'
p:blk_mq_start_request blk_mq_start_request rq=$arg1
# Two end probes to cover both completion paths observed on this platform:
#  - blk_end_remote: blk_mq_complete_request_remote (IOPOLL/SQPOLL remote-CPU completion path)
#  - blk_end_direct: blk_mq_complete_request (direct/softirq completion path)
# Each fires independently; Python merges the two distributions for block latency.
p:blk_end_remote blk_mq_complete_request_remote rq=$arg1
p:blk_end_direct blk_mq_complete_request rq=$arg1
KPROBE_EOF
  fi
  
  echo "[info] blk_mq kprobe events registered"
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
  
  # Hardcoded trigger string for kprobe events (blk_mq_start_request and blk_end_remote/blk_end_direct)
  local hist_trigger="hist:keys=rq:vals=hitcount:ts0=common_timestamp.usecs:sort=hitcount:size=131072:clock=global"
  
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '!%s\n' "${hist_trigger}" | ${SUDO_BIN} tee "${trigger_path}" >/dev/null 2>&1 || true
  else
    printf '!%s\n' "${hist_trigger}" > "${trigger_path}" 2>/dev/null || true
  fi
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

echo "[info] Initializing ftrace histogram tracing (bucket=${HIST_BUCKET_US}us, range=${HIST_RANGE_US}us)"

write_node "tracing_on" 0
clear_trace_buffer

# Configure ftrace parameters
write_node "current_tracer" "nop"
echo "[info] Set current_tracer to nop"

write_node "trace_clock" "mono_raw"
echo "[info] Set trace_clock to mono_raw"

# Get NVMe device name
NVME_NAME=$(get_nvme_name "$DEVICE_PATH") || {
  echo "[error] Failed to get NVMe device name from $DEVICE_PATH" >&2
  exit 1
}
echo "[info] Resolved device to: $NVME_NAME"

# Get block device major:minor for filtering block events
BLOCK_DEV=$(get_block_device_major_minor "$NVME_NAME") || {
  echo "[error] Failed to get block device for $NVME_NAME" >&2
  exit 1
}
echo "[info] Block device: $BLOCK_DEV"

# Parse maj:min and calculate dev_t value
# dev_t = (maj << 20) | min
IFS=':' read -r maj min <<< "$BLOCK_DEV"
DEV_VALUE=$(( (maj << 20) | min ))
echo "[info] dev_t filter value for block events: $DEV_VALUE"

# Register blk_mq kprobe events
register_blk_mq_kprobes

# Reset previous histogram triggers
echo "[info] Resetting previous histogram triggers"
reset_hist_trigger "io_uring/io_uring_submit_req"
reset_hist_trigger "io_uring/io_uring_complete"

# Reset kprobe histogram triggers with hardcoded strings
# IMPORTANT: Delete in correct order - remove referencing triggers first (blk_end_remote, blk_end_direct)
# then the referenced trigger (blk_mq_start_request), due to onmatch dependency
echo "[info] Resetting kprobe histogram triggers"
reset_kprobe_hist_trigger "kprobes/blk_end_remote"
reset_kprobe_hist_trigger "kprobes/blk_end_direct"
reset_kprobe_hist_trigger "kprobes/blk_mq_start_request"

reset_hist_trigger "nvme/nvme_setup_cmd"
reset_hist_trigger "nvme/nvme_complete_rq"

# Clear any existing synthetic events
echo "[info] Clearing existing synthetic events"
clear_synthetic_events

# Define synthetic events for latency tracking
echo "[info] Defining synthetic events"

# Define all synthetic events at once (appending to synthetic_events)
# 1. uring-to-uring latency: io_uring_submit_req -> io_uring_complete
# 2. block-to-block latency: blk_mq_start_request -> blk_mq_complete_request_remote / blk_mq_complete_request
# 3. driver-to-driver latency: nvme_setup_cmd -> nvme_complete_rq
if [[ -n "${SUDO_BIN}" ]]; then
  ${SUDO_BIN} tee "${TRACEFS}/synthetic_events" >/dev/null <<'EOF'
uring_latency u64 ctx; u64 req; u64 lat
block_latency_remote u64 rq; u64 lat
block_latency_direct u64 rq; u64 lat
nvme_latency int ctrl_id; int qid; int cid; u64 lat
EOF
else
  tee "${TRACEFS}/synthetic_events" >/dev/null <<'EOF'
uring_latency u64 ctx; u64 req; u64 lat
block_latency_remote u64 rq; u64 lat
block_latency_direct u64 rq; u64 lat
nvme_latency int ctrl_id; int qid; int cid; u64 lat
EOF
fi

echo "[info] Synthetic events defined successfully"

# Setup histogram triggers
echo "[info] Setting up histogram triggers"

# Note: Kernel limit is 2^17 = 131072 (TRACING_MAP_BITS_MAX)
# Using reduced key space to minimize buffer overflow

# 1. io_uring_submit_req: save timestamp with keys (ctx, req)
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctx,req:size=131072:ts0=common_timestamp.usecs" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/io_uring/io_uring_submit_req/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctx,req:size=131072:ts0=common_timestamp.usecs" | \
    tee "${TRACEFS}/events/io_uring/io_uring_submit_req/trigger" >/dev/null
fi

# 2. io_uring_complete: calculate latency and generate synthetic event
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctx,req:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(io_uring.io_uring_submit_req).uring_latency(ctx,req,\$lat)" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/io_uring/io_uring_complete/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctx,req:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(io_uring.io_uring_submit_req).uring_latency(ctx,req,\$lat)" | \
    tee "${TRACEFS}/events/io_uring/io_uring_complete/trigger" >/dev/null
fi

# 3. blk_mq_start_request: save timestamp with key (rq)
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

# Set comm filter on blk_mq_start_request ONLY.
# blk_end_remote/blk_end_direct fire in NVMe interrupt/softirq context (kworker/nvme_irq),
# so applying comm filter there would drop all completions and prevent onmatch from
# firing. The start_request filter is sufficient: ts0 is only stored for matching
# processes, so end events whose rq has no ts0 simply do not trigger the
# synthetic event - no spurious cross-process latency is generated.
echo "[info] Setting comm filter on blk_mq_start_request (start only)"
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' 'comm=="uring_bench"||comm~"iou-sqp-*"' | \
    ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_mq_start_request/filter" >/dev/null
else
  printf '%s\n' 'comm=="uring_bench"||comm~"iou-sqp-*"' | \
    tee "${TRACEFS}/events/kprobes/blk_mq_start_request/filter" >/dev/null
fi

# 5. nvme_setup_cmd: save timestamp with keys (ctrl_id, qid, cid)
# Filter for IO queue commands (qid > 0) and READ/WRITE operations only
# Note: nvme layer typically has much smaller key space (ctrl×queue×cid ~= 1×4×64 = 256)
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:ts0=common_timestamp.usecs" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_setup_cmd/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:ts0=common_timestamp.usecs" | \
    tee "${TRACEFS}/events/nvme/nvme_setup_cmd/trigger" >/dev/null
fi

# Set filter separately to avoid field reference issues in hist command
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "qid>0&&(opcode==0x01||opcode==0x02)&&disk==\"$NVME_NAME\"" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_setup_cmd/filter" >/dev/null
else
  printf '%s\n' "qid>0&&(opcode==0x01||opcode==0x02)&&disk==\"$NVME_NAME\"" | \
    tee "${TRACEFS}/events/nvme/nvme_setup_cmd/filter" >/dev/null
fi

# 6. nvme_complete_rq: calculate latency and generate synthetic event
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(nvme.nvme_setup_cmd).nvme_latency(ctrl_id,qid,cid,\$lat)" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_complete_rq/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(nvme.nvme_setup_cmd).nvme_latency(ctrl_id,qid,cid,\$lat)" | \
    tee "${TRACEFS}/events/nvme/nvme_complete_rq/trigger" >/dev/null
fi

echo "[info] Histogram triggers configured successfully"

# Disable raw event tracing to reduce overhead (histogram triggers still work)
echo "[info] Disabling raw event tracing (histogram-only mode)"
write_node "events/io_uring/io_uring_submit_req/enable" 0
write_node "events/io_uring/io_uring_complete/enable" 0
write_node "events/kprobes/blk_mq_start_request/enable" 0
write_node "events/kprobes/blk_end_remote/enable" 0
write_node "events/kprobes/blk_end_direct/enable" 0
write_node "events/nvme/nvme_setup_cmd/enable" 0
write_node "events/nvme/nvme_complete_rq/enable" 0

# Setup histogram triggers on synthetic events to bucket latency values
echo "[info] Setting up latency histogram buckets on synthetic events (bucket=${HIST_BUCKET_US}us, range=${HIST_RANGE_US}us)"

# Bucketing: linear bucket_us µs buckets up to range_us, plus full-range log2.
# linear bucket count = range_us / bucket_us  (ftrace limit: 2048)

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

echo "[info] Latency histogram buckets configured successfully"

# Enable the synthetic events to capture histogram data
write_node "events/synthetic/uring_latency/enable" 1
write_node "events/synthetic/block_latency_remote/enable" 1
write_node "events/synthetic/block_latency_direct/enable" 1
write_node "events/synthetic/nvme_latency/enable" 1

echo "[info] Synthetic events enabled"

# Keep tracing_on disabled to prevent trace buffer output (histograms still work)
echo "[info] Trace buffer disabled (histogram-only mode, tracing_on=0)"

echo "[info] ftrace histogram tracing started (tracefs=${TRACEFS})"
echo "[info] Use ftrace_hist_stop.sh to collect histogram results"
