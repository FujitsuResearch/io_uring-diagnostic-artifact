#!/usr/bin/env bash
# Run from artifact root directory.
set -euo pipefail
ARTIFACT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

# ─── Case 1 (§5.4): write 128KB batch=4, iopoll slow-dominant ────────────────
echo "=== Case 1 Diagnostic (§5.4) ==="
python3 "$ARTIFACT_ROOT/src/diagnostic_protocol/run_diagnostic.py" \
  --steps 0,1,2,3 \
  --theta write:128:4:1:2 \
  --output-dir "$ARTIFACT_ROOT/analysis/case1" \
  --step0-dir  "$ARTIFACT_ROOT/data/microbench/step0_base_sweep" \
  --step1-dir  "$ARTIFACT_ROOT/data/microbench/case1/step1" \
  --interv-dir "min_complete:1:$ARTIFACT_ROOT/data/microbench/case1/step3_min_complete"

# ─── Case 2 (§5.5): write 4KB batch=32, interrupt fast-dominant ─────────────
echo ""
echo "=== Case 2 Diagnostic (§5.5) ==="
python3 "$ARTIFACT_ROOT/src/diagnostic_protocol/run_diagnostic.py" \
  --steps 0,1,2,3 \
  --theta write:4:32:1:2 \
  --output-dir "$ARTIFACT_ROOT/analysis/case2" \
  --step0-dir  "$ARTIFACT_ROOT/data/microbench/step0_base_sweep" \
  --step1-dir  "$ARTIFACT_ROOT/data/microbench/case2/step1" \
  --interv-dir "min_complete:1:$ARTIFACT_ROOT/data/microbench/case2/step3_min_complete" \
  --interv-dir "placement_relation:2:$ARTIFACT_ROOT/data/microbench/case2/step3_placement_relation:2"
