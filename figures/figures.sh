#!/usr/bin/env bash
# Run from artifact root directory.
set -euo pipefail
ARTIFACT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

# --- Prerequisite check: diagnostic results must exist ----------------------
MISSING=0
for JSON in \
    "$ARTIFACT_ROOT/analysis/case1/diagnostic_results.json" \
    "$ARTIFACT_ROOT/analysis/case2/diagnostic_results.json" \
    "$ARTIFACT_ROOT/analysis/rocksdb/diagnostic_results.json"; do
    if [[ ! -f "$JSON" ]]; then
        echo "ERROR: required file not found: $JSON" >&2
        MISSING=1
    fi
done
if [[ $MISSING -ne 0 ]]; then
    echo "" >&2
    echo "Run the diagnostic scripts first:" >&2
    echo "  bash scripts/reproduce/diagnostic.sh" >&2
    echo "  bash scripts/reproduce/diagnostic_rocksdb.sh" >&2
    exit 1
fi

echo "=== Step 1: Computing intermediate statistical CSVs ==="
python3 "$ARTIFACT_ROOT/figures/compute_microbench_csvs.py"

echo "=== Step 2: Generating paper figures ==="
python3 "$ARTIFACT_ROOT/figures/generate_paper_figures.py"
