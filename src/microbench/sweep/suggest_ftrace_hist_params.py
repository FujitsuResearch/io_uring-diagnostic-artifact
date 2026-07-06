#!/usr/bin/env python3
"""
Suggest ftrace histogram parameters (HIST_BUCKET_US, HIST_RANGE_US) from a
case sweep statistical CSV.

The derivation is fully systematic and reproducible:

  1. HIST_RANGE_US = nice_ceil(max_p999_across_modes * RANGE_MARGIN)
       max_p999 : largest p99.9 end-to-end latency observed across all modes
                  in the ftrace=off rows of the CSV (unobstructed measurements).
       RANGE_MARGIN = 1.5  -- covers 50 % headroom above the worst p99.9;
                              the log2 fallback histogram handles anything beyond
                              this range.

  2. HIST_BUCKET_US = nice_floor(HIST_RANGE_US / BUCKET_COUNT_TARGET)
       BUCKET_COUNT_TARGET = 200  -- a deliberate safety margin: keeps linear
                                     bucket usage to ≈10 % of the 2048 ftrace
                                     histogram size limit, maximising resolution
                                     while leaving room for unexpected outliers.
       nice_floor(x) : largest value from the set {1,2,5}×10^n that is ≤ x,
                       so bucket widths are always human-legible.

  3. Sanity: HIST_RANGE_US / HIST_BUCKET_US ≤ 2048 (ftrace size limit)

Usage:
    python3 suggest_ftrace_hist_params.py <statistical_csv> [--filter-mode MODE]

Example:
    python3 suggest_ftrace_hist_params.py \\
        ../analysis/datas/case_exp/sweep_case2_20260306_202352_case1_statistical.csv
"""

import sys
import csv
import math
from pathlib import Path

# ----- Tuning knobs (documented above) -----
RANGE_MARGIN = 1.5
BUCKET_COUNT_TARGET = 200
HIST_SIZE_LIMIT = 2048
# -------------------------------------------


def nice_ceil(x: float) -> int:
    """Smallest value in {1, 2, 5} × 10^n that is >= x."""
    exp = math.floor(math.log10(x))
    for coeff in (1, 2, 5, 10):
        v = coeff * (10 ** exp)
        if v >= x:
            return int(v)
    return int(10 ** (exp + 1))


def nice_floor(x: float) -> int:
    """Largest value in {1, 2, 5} × 10^n that is <= x."""
    if x <= 0:
        return 1
    exp = math.floor(math.log10(x))
    best = 1
    for coeff in (1, 2, 5, 10):
        v = coeff * (10 ** exp)
        if v <= x:
            best = int(v)
    return best


def derive(p999_us: float) -> tuple[int, int]:
    """Return (HIST_BUCKET_US, HIST_RANGE_US) given a p99.9 latency."""
    range_us = nice_ceil(p999_us * RANGE_MARGIN)
    bucket_us = nice_floor(range_us / BUCKET_COUNT_TARGET)
    # Safety: if somehow bucket_us would exceed the limit, bump it
    while range_us / bucket_us > HIST_SIZE_LIMIT:
        candidates = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]
        idx = candidates.index(bucket_us) if bucket_us in candidates else 0
        bucket_us = candidates[min(idx + 1, len(candidates) - 1)]
    return bucket_us, range_us


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1

    csv_path = Path(sys.argv[1])
    if not csv_path.exists():
        print(f"Error: {csv_path} not found", file=sys.stderr)
        return 1

    # Optional --filter-mode MODE argument
    filter_mode = None
    for i, arg in enumerate(sys.argv[2:], 2):
        if arg == "--filter-mode" and i + 1 < len(sys.argv):
            filter_mode = sys.argv[i + 1]

    with open(csv_path) as f:
        rows = list(csv.DictReader(f))

    # Use ftrace=off rows (unobstructed, no tracing overhead)
    off_rows = [r for r in rows if str(r.get("ftrace", "")).startswith("off")
                and not str(r.get("ftrace", "")).startswith("off_control")]
    if filter_mode:
        off_rows = [r for r in off_rows if r.get("mode") == filter_mode]

    if not off_rows:
        print("No ftrace=off rows found (check --filter-mode spelling).", file=sys.stderr)
        return 1

    # Collect valid p99.9 values
    p999_values: list[float] = []
    for r in off_rows:
        raw = r.get("lat_median_p999") or r.get("lat_median_p99.9") or ""
        try:
            p999_values.append(float(raw))
        except ValueError:
            pass

    if not p999_values:
        print("No lat_median_p999 column found or all values empty.", file=sys.stderr)
        return 1

    max_p999 = max(p999_values)
    bucket_us, range_us = derive(max_p999)
    actual_buckets = range_us // bucket_us

    print(f"CSV:               {csv_path.name}")
    print(f"Modes in data:     {sorted(set(r['mode'] for r in off_rows))}")
    print(f"p99.9 values (µs): {[round(v, 1) for v in sorted(p999_values)]}")
    print(f"max p99.9:         {max_p999:.1f} µs")
    print()
    print(f"── Derivation ────────────────────────────────────────────────")
    print(f"  RANGE_MARGIN         = {RANGE_MARGIN}")
    print(f"  range_raw            = {max_p999:.1f} × {RANGE_MARGIN} = {max_p999 * RANGE_MARGIN:.1f} µs")
    print(f"  HIST_RANGE_US        = nice_ceil({max_p999 * RANGE_MARGIN:.1f}) = {range_us} µs")
    print(f"  BUCKET_COUNT_TARGET  = {BUCKET_COUNT_TARGET}")
    print(f"  bw_raw               = {range_us} / {BUCKET_COUNT_TARGET} = {range_us / BUCKET_COUNT_TARGET:.2f} µs")
    print(f"  HIST_BUCKET_US       = nice_floor({range_us / BUCKET_COUNT_TARGET:.2f}) = {bucket_us} µs")
    print(f"  linear bucket count  = {range_us} / {bucket_us} = {actual_buckets}  (limit: {HIST_SIZE_LIMIT})")
    print(f"──────────────────────────────────────────────────────────────")
    print()
    print(f"Recommended settings:")
    print(f"  HIST_BUCKET_US={bucket_us}")
    print(f"  HIST_RANGE_US={range_us}")
    print()
    print(f"Trigger snippet (append to each event's trigger file):")
    print(f'  hist:name=<event>_linear:keys=lat.buckets={bucket_us}:vals=hitcount:sort=lat if lat<{range_us}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
