#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.local
[[ -f "${SCRIPT_DIR}/env.local" ]] && source "${SCRIPT_DIR}/env.local"
DEV="${1:-${DEV:-}}"
if [[ -z "${DEV}" ]]; then
  echo "Usage: $0 <device>  (or set DEV in env.local)" >&2
  echo "  e.g. sudo $0 /dev/nvme0n1" >&2
  exit 1
fi

echo "[$(date +%Y-%m-%d\ %H:%M:%S)] TRIM: ${DEV}"
blkdiscard "${DEV}"

echo "[$(date +%Y-%m-%d\ %H:%M:%S)] Pre-conditioning (4KiB 100% rand-write 4x user capacity)"
fio --name=precond4x --filename="${DEV}" \
    --ioengine=io_uring --direct=1 --rw=randwrite --bs=4k \
    --iodepth=128 --numjobs=1 \
    --size=100% --loops=4 \
    --randrepeat=0 --refill_buffers=1 --buffer_compress_percentage=0 \
    --group_reporting=1 --eta=always --status-interval=30
