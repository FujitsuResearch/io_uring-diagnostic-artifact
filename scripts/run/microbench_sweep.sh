#!/usr/bin/env bash
# Run from artifact root directory.
set -euo pipefail
ARTIFACT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_LOCAL="${ARTIFACT_ROOT}/src/microbench/sweep/env.local"

if [[ ! -f "$ENV_LOCAL" ]]; then
  echo "[error] env.local not found: $ENV_LOCAL" >&2
  echo "  Copy src/microbench/sweep/env.local.example to env.local and set DEV." >&2
  exit 1
fi
source "$ENV_LOCAL"

if [[ -z "${DEV:-}" ]]; then
  echo "[error] DEV is not set in env.local ($ENV_LOCAL)" >&2; exit 1
fi

echo "=== Running microbenchmark sweeps ==="
echo "  DEV = $DEV"
cd "$ARTIFACT_ROOT/src/microbench/sweep"
bash run_all_sweeps.sh "$DEV" "$@"
