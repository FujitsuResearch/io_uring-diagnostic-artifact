#!/usr/bin/env bash
# Run from artifact root directory.
set -euo pipefail
ARTIFACT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

echo "=== RocksDB WAL Diagnostic ==="
python3 "$ARTIFACT_ROOT/src/diagnostic_protocol/run_rocksdb.py" \
  --output-dir "$ARTIFACT_ROOT/analysis/rocksdb"
