#!/usr/bin/env bash
set -euo pipefail

# RocksDB WAL Step-1 ftrace: bs=32, th=8, vs=16KB, sync=false, sqpoll_cpu=24
#
# Histogram parameters (derived from sweep_20260417_230855):
#   Input:  estimated per-IO p99.9 uring-layer latency ≈ 200–500 µs
#           (batch p50 ≈ 20,000 µs / 129 writes ≈ 155 µs average per write)
#   Formula: HIST_RANGE_US = nice_ceil(500 × 1.5)  = 1000 µs (conservative)
#             Use 2000 µs for safety margin (same as case1)
#            HIST_BUCKET_US = nice_floor(2000 / 200) = 10 µs
#            linear bucket count = 2000 / 10 = 200 (limit: 2048)
#
# HIST_BUCKET_US=10
# HIST_RANGE_US=2000
#
# Process filter:
#   wal_bench (9 chars) — no truncation (Linux TASK_COMM_LEN-1 = 15)
#   comm = "wal_bench"
#   sqpoll kthread: comm ~ "iou-sqp-*"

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

get_block_device_major_minor() {
  local nvme_name=$1
  local block_dev_path="/sys/class/block/${nvme_name}n1/dev"
  if [[ ! -f "$block_dev_path" ]]; then
    block_dev_path="/sys/class/block/${nvme_name}/dev"
  fi
  if [[ ! -f "$block_dev_path" ]]; then
    echo "[error] Could not find block device for ${nvme_name}" >&2
    return 1
  fi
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

register_blk_mq_kprobes() {
  local kprobe_file="${TRACEFS}/kprobe_events"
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
p:blk_end_remote blk_mq_complete_request_remote rq=$arg1
p:blk_end_direct blk_mq_complete_request rq=$arg1
KPROBE_EOF
  else
    tee "${kprobe_file}" >/dev/null <<'KPROBE_EOF'
p:blk_mq_start_request blk_mq_start_request rq=$arg1
p:blk_end_remote blk_mq_complete_request_remote rq=$arg1
p:blk_end_direct blk_mq_complete_request rq=$arg1
KPROBE_EOF
  fi
  echo "[info] blk_mq kprobe events registered"
}

reset_hist_trigger() {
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

reset_kprobe_hist_trigger() {
  local event=$1
  local trigger_path="${TRACEFS}/events/${event}/trigger"
  if [[ ! -e "${trigger_path}" ]]; then
    return 0
  fi
  local hist_trigger="hist:keys=rq:vals=hitcount:ts0=common_timestamp.usecs:sort=hitcount:size=131072:clock=global"
  if [[ -n "${SUDO_BIN}" ]]; then
    printf '!%s\n' "${hist_trigger}" | ${SUDO_BIN} tee "${trigger_path}" >/dev/null 2>&1 || true
  else
    printf '!%s\n' "${hist_trigger}" > "${trigger_path}" 2>/dev/null || true
  fi
}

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

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

echo "[info] Initializing ftrace histogram tracing (RocksDB WAL: bs=32, th=8, vs=16KB)"

write_node "tracing_on" 0
clear_trace_buffer
write_node "current_tracer" "nop"
echo "[info] Set current_tracer to nop"
write_node "trace_clock" "mono_raw"
echo "[info] Set trace_clock to mono_raw"

NVME_NAME=$(get_nvme_name "$DEVICE_PATH") || {
  echo "[error] Failed to get NVMe device name from $DEVICE_PATH" >&2
  exit 1
}
echo "[info] Resolved device to: $NVME_NAME"

BLOCK_DEV=$(get_block_device_major_minor "$NVME_NAME") || {
  echo "[error] Failed to get block device for $NVME_NAME" >&2
  exit 1
}
echo "[info] Block device: $BLOCK_DEV"

IFS=':' read -r maj min <<< "$BLOCK_DEV"
DEV_VALUE=$(( (maj << 20) | min ))
echo "[info] dev_t filter value: $DEV_VALUE"

register_blk_mq_kprobes

echo "[info] Resetting previous histogram triggers"
reset_hist_trigger "io_uring/io_uring_submit_req"
reset_hist_trigger "io_uring/io_uring_complete"
reset_kprobe_hist_trigger "kprobes/blk_end_remote"
reset_kprobe_hist_trigger "kprobes/blk_end_direct"
reset_kprobe_hist_trigger "kprobes/blk_mq_start_request"
reset_hist_trigger "nvme/nvme_setup_cmd"
reset_hist_trigger "nvme/nvme_complete_rq"

echo "[info] Clearing existing synthetic events"
clear_synthetic_events

echo "[info] Defining synthetic events"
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
echo "[info] Synthetic events defined"

echo "[info] Setting up histogram triggers"

# 1. io_uring_submit_req: save timestamp
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctx,req:size=131072:ts0=common_timestamp.usecs" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/io_uring/io_uring_submit_req/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctx,req:size=131072:ts0=common_timestamp.usecs" | \
    tee "${TRACEFS}/events/io_uring/io_uring_submit_req/trigger" >/dev/null
fi

# 2. io_uring_complete: calculate uring-layer latency
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctx,req:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(io_uring.io_uring_submit_req).uring_latency(ctx,req,\$lat)" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/io_uring/io_uring_complete/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctx,req:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(io_uring.io_uring_submit_req).uring_latency(ctx,req,\$lat)" | \
    tee "${TRACEFS}/events/io_uring/io_uring_complete/trigger" >/dev/null
fi

# 3. blk_mq_start_request: save timestamp
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=rq:size=131072:ts0=common_timestamp.usecs" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_mq_start_request/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=rq:size=131072:ts0=common_timestamp.usecs" | \
    tee "${TRACEFS}/events/kprobes/blk_mq_start_request/trigger" >/dev/null
fi

# 4a. blk_end_remote: block-layer latency (remote-CPU completion)
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_remote(rq,\$lat)" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_end_remote/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_remote(rq,\$lat)" | \
    tee "${TRACEFS}/events/kprobes/blk_end_remote/trigger" >/dev/null
fi

# 4b. blk_end_direct: block-layer latency (direct/softirq completion)
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_direct(rq,\$lat)" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_end_direct/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=rq:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(kprobes.blk_mq_start_request).block_latency_direct(rq,\$lat)" | \
    tee "${TRACEFS}/events/kprobes/blk_end_direct/trigger" >/dev/null
fi

# comm filter: wal_bench (9 chars, no truncation); sqpoll kthread = "iou-sqp-*"
echo "[info] Setting comm filter on blk_mq kprobe events (wal_bench|iou-sqp-*)"
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' 'comm=="wal_bench"||comm~"iou-sqp-*"' | \
    ${SUDO_BIN} tee "${TRACEFS}/events/kprobes/blk_mq_start_request/filter" >/dev/null
else
  printf '%s\n' 'comm=="wal_bench"||comm~"iou-sqp-*"' | \
    tee "${TRACEFS}/events/kprobes/blk_mq_start_request/filter" >/dev/null
fi

# 5. nvme_setup_cmd: save timestamp; filter IO queues, READ/WRITE only
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:ts0=common_timestamp.usecs" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_setup_cmd/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:ts0=common_timestamp.usecs" | \
    tee "${TRACEFS}/events/nvme/nvme_setup_cmd/trigger" >/dev/null
fi
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "qid>0&&(opcode==0x01||opcode==0x02)&&disk==\"$NVME_NAME\"" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_setup_cmd/filter" >/dev/null
else
  printf '%s\n' "qid>0&&(opcode==0x01||opcode==0x02)&&disk==\"$NVME_NAME\"" | \
    tee "${TRACEFS}/events/nvme/nvme_setup_cmd/filter" >/dev/null
fi

# 6. nvme_complete_rq: calculate NVMe-layer latency
if [[ -n "${SUDO_BIN}" ]]; then
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(nvme.nvme_setup_cmd).nvme_latency(ctrl_id,qid,cid,\$lat)" | \
    ${SUDO_BIN} tee "${TRACEFS}/events/nvme/nvme_complete_rq/trigger" >/dev/null
else
  printf '%s\n' "hist:keys=ctrl_id,qid,cid:size=131072:lat=common_timestamp.usecs-\$ts0:onmatch(nvme.nvme_setup_cmd).nvme_latency(ctrl_id,qid,cid,\$lat)" | \
    tee "${TRACEFS}/events/nvme/nvme_complete_rq/trigger" >/dev/null
fi

echo "[info] Histogram triggers configured"

# Disable raw event tracing (histogram triggers still accumulate)
echo "[info] Disabling raw event tracing (histogram-only mode)"
write_node "events/io_uring/io_uring_submit_req/enable" 0
write_node "events/io_uring/io_uring_complete/enable" 0
write_node "events/kprobes/blk_mq_start_request/enable" 0
write_node "events/kprobes/blk_end_remote/enable" 0
write_node "events/kprobes/blk_end_direct/enable" 0
write_node "events/nvme/nvme_setup_cmd/enable" 0
write_node "events/nvme/nvme_complete_rq/enable" 0

echo "[info] Setting up latency histogram buckets (HIST_BUCKET_US=10, HIST_RANGE_US=2000)"

# 1. uring_latency
if [[ -n "${SUDO_BIN}" ]]; then
  ${SUDO_BIN} sh -c "echo 'hist:name=uring_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/uring_latency/trigger"
  ${SUDO_BIN} sh -c "echo 'hist:name=uring_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/uring_latency/trigger"
else
  echo 'hist:name=uring_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/uring_latency/trigger"
  echo 'hist:name=uring_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/uring_latency/trigger"
fi

# 2a. block_latency_remote
if [[ -n "${SUDO_BIN}" ]]; then
  ${SUDO_BIN} sh -c "echo 'hist:name=block_remote_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/block_latency_remote/trigger"
  ${SUDO_BIN} sh -c "echo 'hist:name=block_remote_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/block_latency_remote/trigger"
else
  echo 'hist:name=block_remote_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/block_latency_remote/trigger"
  echo 'hist:name=block_remote_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/block_latency_remote/trigger"
fi

# 2b. block_latency_direct
if [[ -n "${SUDO_BIN}" ]]; then
  ${SUDO_BIN} sh -c "echo 'hist:name=block_direct_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/block_latency_direct/trigger"
  ${SUDO_BIN} sh -c "echo 'hist:name=block_direct_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/block_latency_direct/trigger"
else
  echo 'hist:name=block_direct_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/block_latency_direct/trigger"
  echo 'hist:name=block_direct_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/block_latency_direct/trigger"
fi

# 3. nvme_latency
if [[ -n "${SUDO_BIN}" ]]; then
  ${SUDO_BIN} sh -c "echo 'hist:name=nvme_log2:keys=lat.log2:vals=hitcount:sort=lat' > ${TRACEFS}/events/synthetic/nvme_latency/trigger"
  ${SUDO_BIN} sh -c "echo 'hist:name=nvme_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> ${TRACEFS}/events/synthetic/nvme_latency/trigger"
else
  echo 'hist:name=nvme_log2:keys=lat.log2:vals=hitcount:sort=lat' > "${TRACEFS}/events/synthetic/nvme_latency/trigger"
  echo 'hist:name=nvme_linear:keys=lat.buckets=10:vals=hitcount:sort=lat if lat<2000' >> "${TRACEFS}/events/synthetic/nvme_latency/trigger"
fi

echo "[info] Latency histogram buckets configured"

write_node "events/synthetic/uring_latency/enable" 1
write_node "events/synthetic/block_latency_remote/enable" 1
write_node "events/synthetic/block_latency_direct/enable" 1
write_node "events/synthetic/nvme_latency/enable" 1
echo "[info] Synthetic events enabled"

echo "[info] Trace buffer disabled (histogram-only mode, tracing_on=0)"
echo "[info] ftrace histogram tracing started (tracefs=${TRACEFS})"
echo "[info] Use ../../microbench/ftrace/ftrace_hist_stop.sh to teardown"
