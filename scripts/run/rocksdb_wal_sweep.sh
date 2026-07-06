#!/usr/bin/env bash
# Run from artifact root directory.
set -euo pipefail
ARTIFACT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_LOCAL="${ARTIFACT_ROOT}/src/rocksdb/sweep/env.local"

if [[ ! -f "$ENV_LOCAL" ]]; then
  echo "[error] env.local not found: $ENV_LOCAL" >&2
  echo "  Copy src/rocksdb/sweep/env.local.example to env.local and set DEV (and optionally BIN)." >&2
  exit 1
fi
source "$ENV_LOCAL"

# Default BIN to the artifact-local build path if not set in env.local
BIN="${BIN:-${ARTIFACT_ROOT}/src/rocksdb/wal_bench}"

if [[ -z "${DEV:-}" ]]; then
  echo "[error] DEV is not set in env.local ($ENV_LOCAL)" >&2; exit 1
fi
if [[ ! -x "$BIN" ]]; then
  echo "[error] wal_bench binary not found or not executable: $BIN" >&2
  echo "  Build it with: make -C src/rocksdb wal_bench" >&2
  exit 1
fi

echo "=== Running RocksDB WAL sweep ==="
echo "  BIN    = $BIN"
echo "  DEV    = $DEV"
cd "$ARTIFACT_ROOT/src/rocksdb/sweep"
bash run_step0_sweep.sh --bin "$BIN" --device "$DEV" "$@"
