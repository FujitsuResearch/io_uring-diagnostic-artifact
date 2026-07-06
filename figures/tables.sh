#!/usr/bin/env bash
# Run from artifact root directory.
set -euo pipefail
ARTIFACT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

echo "=== Generating RocksDB table (Table 5) ==="
python3 "$ARTIFACT_ROOT/figures/generate_paper_figures.py" --figures rocksdb-backend-comparison
