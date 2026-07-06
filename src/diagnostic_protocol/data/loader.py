"""
data/loader.py
--------------
Loaders for all input data formats used by the diagnostic protocol.

Supported sources:
  1. Raw per-round microbenchmark logs  (base_exp and case_exp)
     Pattern: round_{N}_op_{op}__mode_{mode}__bs_{bs}KB__batch_{b}__total_{t}MB__
              uthr{u}__sqp{s}__{ts}.log
     or:      ftrace_{off|on}_round_{N}_op_{op}__mode_{mode}__bs_{bs}KB__...log

  2. Per-mode per-round ftrace trace directories (case_exp Step1 trace-on)
     Pattern: ftrace_on_round_{N}_op_{op}_bs_{bs}KB_batch_{b}_mode_{mode}_
              uthr{u}_sqp{s}_ftrace_{ts}.trace/
     Contains: {uring,block,nvme}_latency_distribution.txt

  3. Statistical CSV (fallback or intervention)
     Columns include mode, bs_kb, batch, uthr, sqp, lat_median_p50...p999,
     and optionally ftrace, uring_p50..., block_p50..., nvme_p50...

  4. Intervention CSV
     Like statistical CSV but with a "min_complete" (or similar handle) column.
"""

from __future__ import annotations

import re
import os
import glob
import csv
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .schema import ConditionKey, RunRecord, LayerRecord, InterventionRecord, PERCENTILES


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
_FNAME_RE = re.compile(
    r"(?:(?:ftrace_(?:off|on)_)?(?P<prefix_round>round)_(?P<round_id>\d+)_)?",
)

_LOG_PATTERN = re.compile(
    r"(?:ftrace_(?P<ftrace_state>off|on)_)?round_(?P<round_id>\d+)_"
    r"op_(?P<op>read|write)__mode_(?P<mode>[a-z_]+)__bs_(?P<bs_kb>\d+)KB__"
    r"batch_(?P<batch>\d+)__total_[^_]+MB__uthr(?P<uthr>\d+)__sqp(?P<sqp>-?\d+)__",
)

# Extended pattern that also captures the min_complete handle field.
# Matches filenames like:
#   ftrace_off_round_N_op_write__mode_iopoll__bs_128KB__batch_4__total_...MB
#   __uthr1__sqp2__min_complete2__20260309_035826.log
_INTERV_LOG_PATTERN_MIN_COMPLETE = re.compile(
    r"(?:ftrace_(?P<ftrace_state>off|on)_)?round_(?P<round_id>\d+)_"
    r"op_(?P<op>read|write)__mode_(?P<mode>[a-z_]+)__bs_(?P<bs_kb>\d+)KB__"
    r"batch_(?P<batch>\d+)__total_[^_]+MB__uthr(?P<uthr>\d+)__sqp(?P<sqp>-?\d+)__"
    r"min_complete(?P<min_complete>\d+)__",
)

_TRACE_PATTERN = re.compile(
    r"ftrace_on_round_(?P<round_id>\d+)_op_(?P<op>read|write)_"
    r"bs_(?P<bs_kb>\d+)KB_batch_(?P<batch>\d+)_mode_(?P<mode>[a-z_]+)_"
    r"uthr(?P<uthr>\d+)_sqp(?P<sqp>-?\d+)_ftrace_",
)

# Simplified trace-dir naming used in newer sweeps:
#   ftrace_on_round_{N}_mode_{mode}_ftrace_results_{ts}.trace
# Theta (op, bs, batch, uthr, sqp) is resolved from the sibling ftrace_on log.
_TRACE_PATTERN_SIMPLE = re.compile(
    r"ftrace_on_round_(?P<round_id>\d+)_mode_(?P<mode>[a-z_]+)_ftrace_results_",
)

_LATENCY_RE = {
    "50":   re.compile(r"p50:\s+([\d.]+)"),
    "90":   re.compile(r"p90:\s+([\d.]+)"),
    "95":   re.compile(r"p95:\s+([\d.]+)"),
    "99":   re.compile(r"p99:\s+([\d.]+)"),
    "99.9": re.compile(r"p99\.9:\s+([\d.]+)"),
}
_THROUGHPUT_RE = re.compile(r"throughput=([0-9.]+)\s*MiB/s")


def _parse_log_latencies(path) -> Dict[str, float]:
    """Read a log file and return {pct_str: latency_us} using _LATENCY_RE."""
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return {}
    lats: Dict[str, float] = {}
    for pct, regex in _LATENCY_RE.items():
        hit = regex.search(text)
        if hit:
            lats[pct] = float(hit.group(1))
    return lats

_LINEAR_BUCKET_RE = re.compile(
    r"\{\s*lat:\s*~\s*(?P<lo>\d+)-(?P<hi>\d+)\s*\}\s*hitcount:\s*(?P<count>\d+)"
)


# ---------------------------------------------------------------------------
# Raw log parser
# ---------------------------------------------------------------------------
def parse_raw_log(path: str, trace_state_override: Optional[str] = None) -> Optional[RunRecord]:
    """
    Parse a single per-round microbenchmark log file and return a RunRecord.

    Extracts theta (ConditionKey), mode, run_id, and latency percentiles from
    the filename and file body.  Returns None if the filename does not match.
    """
    fname = os.path.basename(path)
    m = _LOG_PATTERN.search(fname)
    if m is None:
        return None

    op       = m.group("op")
    mode     = m.group("mode")
    bs_kb    = int(m.group("bs_kb"))
    batch    = int(m.group("batch"))
    uthr     = int(m.group("uthr"))
    sqp      = int(m.group("sqp"))
    round_id = int(m.group("round_id"))
    ftrace   = m.group("ftrace_state")

    theta = ConditionKey(op=op, bs_kb=bs_kb, batch=batch, uthr=uthr, sqp=sqp)
    trace_state = trace_state_override or (ftrace if ftrace else "off")

    latency_us: Dict[str, float] = {}
    throughput: Optional[float] = None

    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return None

    for pct, regex in _LATENCY_RE.items():
        hit = regex.search(text)
        if hit:
            latency_us[pct] = float(hit.group(1))

    tp_hit = _THROUGHPUT_RE.search(text)
    if tp_hit:
        throughput = float(tp_hit.group(1))

    if not latency_us:
        return None  # Skip logs without valid latency output

    return RunRecord(
        theta=theta,
        mode=mode,
        run_id=round_id,
        latency_us=latency_us,
        trace_state=trace_state,
        throughput_mbs=throughput,
        source=path,
    )


# ---------------------------------------------------------------------------
# Bulk loader for a sweep directory (base_exp or case_exp)
# ---------------------------------------------------------------------------
def load_raw_logs_from_dir(
    directory: str,
    pattern: str = "round_*.log",
    trace_state_override: Optional[str] = None,
) -> List[RunRecord]:
    """
    Recursively load all matching raw log files from a directory.

    `pattern` is a glob pattern relative to `directory` (non-recursive).
    For ftrace_off logs use pattern="ftrace_off_round_*.log".
    """
    records: List[RunRecord] = []
    for path in sorted(glob.glob(os.path.join(directory, pattern))):
        rec = parse_raw_log(path, trace_state_override=trace_state_override)
        if rec is not None:
            records.append(rec)
    return records


def load_case_exp_e2e(
    case_dir: str,
    trace_state: str,  # "off" or "on"
) -> List[RunRecord]:
    """
    Load e2e latency records from a case_exp directory.

    trace_state="off"  → ftrace_off_round_N_*.log  (odd rounds in case1: 1,3,...,19)
    trace_state="on"   → ftrace_on_round_N_*.log   (even rounds in case1: 2,4,...,20)
    """
    pat = f"ftrace_{trace_state}_round_*.log"
    return load_raw_logs_from_dir(case_dir, pattern=pat)


# ---------------------------------------------------------------------------
# ftrace linear-bucket histogram → approximate percentile
# ---------------------------------------------------------------------------
def _parse_linear_histogram(text: str) -> List[Tuple[int, int, int]]:
    """
    Parse the linear-bucket section of a *_latency_distribution.txt file.

    Returns a list of (lo, hi, count) tuples sorted by lo.
    The `hi` bound is exclusive (bucket is [lo, hi)).
    """
    buckets: List[Tuple[int, int, int]] = []
    in_linear = False
    for line in text.splitlines():
        if "uring_linear" in line or "block_linear" in line or "nvme_linear" in line:
            in_linear = True
            continue
        if in_linear:
            m = _LINEAR_BUCKET_RE.search(line)
            if m:
                lo = int(m.group("lo"))
                hi = int(m.group("hi")) + 1  # make hi exclusive
                count = int(m.group("count"))
                buckets.append((lo, hi, count))
    buckets.sort(key=lambda x: x[0])
    return buckets


def _approximate_percentile_from_buckets(
    buckets: List[Tuple[int, int, int]],
    pct: float,
) -> Optional[float]:
    """
    Estimate latency at percentile `pct` from a linear-bucket histogram.

    Linear interpolation is used within the target bucket.
    APPROXIMATION NOTE: this method estimates from aggregated histogram
    counts rather than per-IO reconstruction. See README for caveats.
    """
    total = sum(c for _, _, c in buckets)
    if total == 0:
        return None
    target = pct / 100.0 * total
    cumulative = 0.0
    for lo, hi, count in buckets:
        if count == 0:
            continue
        if cumulative + count >= target:
            fraction = (target - cumulative) / count
            return lo + fraction * (hi - lo)
        cumulative += count
    # Fallback: return upper bound of last bucket
    if buckets:
        return float(buckets[-1][1])
    return None


def parse_trace_histogram_dir(trace_dir: str) -> Dict[str, Dict[str, float]]:
    """
    Parse a per-mode-per-round trace directory and return layer latency estimates.

    Returns:
        {layer: {str(pct): value_us}}
        layer ∈ {"uring", "block", "nvme"}
    """
    result: Dict[str, Dict[str, float]] = {}
    for layer in ("uring", "block", "nvme"):
        hist_path = os.path.join(trace_dir, f"{layer}_latency_distribution.txt")
        if not os.path.exists(hist_path):
            continue
        text = Path(hist_path).read_text(errors="replace")
        buckets = _parse_linear_histogram(text)
        if not buckets:
            continue
        layer_lats: Dict[str, float] = {}
        for p in PERCENTILES:
            val = _approximate_percentile_from_buckets(buckets, p)
            if val is not None:
                layer_lats[str(p)] = val
        if layer_lats:
            result[layer] = layer_lats
    return result


def load_case_exp_layer_records(case_dir: str) -> List[LayerRecord]:
    """
    Load per-mode-per-round layer latency records from a case_exp directory.

    Supports two trace-directory naming formats:
      (1) Full format:  ftrace_on_round_{N}_op_{op}_bs_{bs}KB_batch_{b}_mode_{mode}_uthr{u}_sqp{s}_ftrace_*.trace
      (2) Simple format: ftrace_on_round_{N}_mode_{mode}_ftrace_results_{ts}.trace
          In this case theta is resolved from the sibling ftrace_on_round_{N}_op_..._mode_{mode}__bs_...log file.
    """
    records: List[LayerRecord] = []

    # Build a lookup (round_id, mode) → ConditionKey from sibling ftrace_on log files
    # (used as fallback when theta is absent from the trace-dir name)
    _on_log_theta: Dict[Tuple[int, str], ConditionKey] = {}
    for log_path in sorted(glob.glob(os.path.join(case_dir, "ftrace_on_round_*.log"))):
        lname = os.path.basename(log_path)
        lm = _LOG_PATTERN.search(lname)
        if lm:
            rid = int(lm.group("round_id"))
            _on_log_theta[(rid, lm.group("mode"))] = ConditionKey(
                op=lm.group("op"),
                bs_kb=int(lm.group("bs_kb")),
                batch=int(lm.group("batch")),
                uthr=int(lm.group("uthr")),
                sqp=int(lm.group("sqp")),
            )

    pattern = os.path.join(case_dir, "ftrace_on_round_*.trace")
    for trace_dir in sorted(glob.glob(pattern)):
        dname = os.path.basename(trace_dir)

        # Try full pattern first
        m = _TRACE_PATTERN.search(dname)
        if m is not None:
            round_id = int(m.group("round_id"))
            mode     = m.group("mode")
            theta = ConditionKey(
                op=m.group("op"),
                bs_kb=int(m.group("bs_kb")),
                batch=int(m.group("batch")),
                uthr=int(m.group("uthr")),
                sqp=int(m.group("sqp")),
            )
        else:
            # Try simplified pattern
            ms = _TRACE_PATTERN_SIMPLE.search(dname)
            if ms is None:
                continue
            round_id = int(ms.group("round_id"))
            mode     = ms.group("mode")
            theta = _on_log_theta.get((round_id, mode))
            if theta is None:
                continue  # Cannot resolve theta; skip

        layer_data = parse_trace_histogram_dir(trace_dir)
        for layer, lats in layer_data.items():
            records.append(LayerRecord(
                theta=theta,
                mode=mode,
                run_id=round_id,
                layer=layer,
                latency_us=lats,
                source=trace_dir,
            ))
    return records


# ---------------------------------------------------------------------------
# Intervention CSV loader
# ---------------------------------------------------------------------------
_STAT_PCT_COLS = {
    "50":   "lat_median_p50",
    "90":   "lat_median_p90",
    "95":   "lat_median_p95",
    "99":   "lat_median_p99",
    "99.9": "lat_median_p999",
}


def load_intervention_csv(path: str, handle_col: str = "min_complete") -> List[InterventionRecord]:
    """
    Load an intervention sweep CSV for a specific handle.

    Each row corresponds to one (theta, mode, handle_value [, run_id]) observation.

    If the CSV has a ``run_id`` column its value is used; otherwise ``run_id``
    defaults to 0 (single-run / not-provided).  Multiple rows with the same
    (theta, mode, handle_value) but distinct run_ids represent repeated measurements
    and enable the Step-3 validity check (K^(3)).

    Parameters
    ----------
    path       : path to the intervention sweep CSV
    handle_col : column name that contains the handle value AND the handle_name recorded
                 in each InterventionRecord (e.g. "min_complete", "irq_affinity").
    """
    records: List[InterventionRecord] = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    for row_idx, row in enumerate(rows, start=1):
        try:
            op     = row.get("op", "").strip()
            mode   = row.get("mode", "").strip()
            bs_kb  = int(float(row.get("bs_kb", 0)))
            batch  = int(float(row.get("batch", 0)))
            uthr   = int(float(row.get("uthr", 1)))
            sqp_raw = row.get("sqp", "-1")
            sqp    = int(float(sqp_raw)) if sqp_raw.strip() not in ("", "nan") else -1
            handle_val_raw = row.get(handle_col, "").strip()
            handle_val = int(float(handle_val_raw)) if handle_val_raw not in ("", "nan") else 0
            # run_id: use dedicated column if present, else default to 0
            run_id_raw = row.get("run_id", "").strip()
            run_id = int(float(run_id_raw)) if run_id_raw not in ("", "nan") else 0
        except (ValueError, KeyError):
            continue

        theta = ConditionKey(op=op, bs_kb=bs_kb, batch=batch, uthr=uthr, sqp=sqp)

        lats: Dict[str, float] = {}
        for pct_key, col in _STAT_PCT_COLS.items():
            val = row.get(col, "").strip()
            if val not in ("", "nan", "NaN"):
                try:
                    lats[pct_key] = float(val)
                except ValueError:
                    pass

        throughput_raw = row.get("throughput_median", "").strip()
        throughput = float(throughput_raw) if throughput_raw not in ("", "nan") else None

        if lats:
            records.append(InterventionRecord(
                theta=theta,
                mode=mode,
                handle_name=handle_col,
                handle_value=handle_val,
                run_id=run_id,
                latency_us=lats,
                throughput_mbs=throughput,
                source=path + f"[row{row_idx}]",
            ))

    return records


# ---------------------------------------------------------------------------
# Intervention log-directory loader
# ---------------------------------------------------------------------------

def load_interv_logs_from_dir(
    directory: str,
    handle_name: str,
    v0: Optional[int] = None,
    fixed_sqp: Optional[int] = None,
) -> List[InterventionRecord]:
    """
    Load intervention sweep records from a directory of raw per-round log files.

    Supports two handle types:

    ``handle_name="min_complete"``
        Filenames contain a ``min_complete{N}`` field (e.g.
        ``...uthr1__sqp2__min_complete2__20260309.log``).  The *min_complete*
        value is used as ``handle_value``.  ``theta.sqp`` is taken directly from
        the filename.

    ``handle_name="sq_thread_cpu"``
        Filenames use the standard ``sqp{N}`` field to encode the SQ-thread CPU
        assignment (e.g. sqp ∈ {1,2,24,48}).  ``handle_value = sqp`` from the
        filename.  When *fixed_sqp* is provided every record's ``theta.sqp`` is
        overridden with that value, so all records share the same canonical
        condition key (useful when the baseline condition has a specific sqp).

    Parameters
    ----------
    directory    : path to the log directory
    handle_name  : ``"min_complete"`` or ``"sq_thread_cpu"``
    v0           : baseline handle value (not stored here; passed through for
                   reference by the caller — does not affect parsing)
    fixed_sqp    : override ``theta.sqp`` for all records (only meaningful for
                   ``handle_name="sq_thread_cpu"``)

    Returns
    -------
    List[InterventionRecord]
    """
    records: List[InterventionRecord] = []
    dir_path = Path(directory)

    for log_file in sorted(dir_path.glob("*.log")):
        fname = log_file.name

        if handle_name == "min_complete":
            m = _INTERV_LOG_PATTERN_MIN_COMPLETE.search(fname)
            if m is None:
                continue
            handle_value = int(m.group("min_complete"))
        elif handle_name in ("sq_thread_cpu", "placement_relation"):
            # Both sq_thread_cpu and placement_relation sweeps encode the handle
            # via the sqp field in the filename.  placement_relation is the
            # broader concept that encompasses sq_thread_cpu (CPU-affinity is
            # one specific dimension of the SQ-thread placement relationship).
            m = _LOG_PATTERN.search(fname)
            if m is None:
                continue
            handle_value = int(m.group("sqp"))
        else:
            # Generic fallback: treat sqp as the handle value
            m = _LOG_PATTERN.search(fname)
            if m is None:
                continue
            handle_value = int(m.group("sqp"))

        op    = m.group("op")
        mode  = m.group("mode")
        bs_kb = int(m.group("bs_kb"))
        batch = int(m.group("batch"))
        uthr  = int(m.group("uthr"))
        sqp   = int(m.group("sqp")) if fixed_sqp is None else fixed_sqp
        run_id = int(m.group("round_id"))
        ftrace_state = m.group("ftrace_state") or "off"

        theta = ConditionKey(op=op, bs_kb=bs_kb, batch=batch, uthr=uthr, sqp=sqp)

        # Parse latency percentiles from the log file
        lats = _parse_log_latencies(log_file)
        if not lats:
            continue

        records.append(InterventionRecord(
            theta=theta,
            mode=mode,
            handle_name=handle_name,
            handle_value=handle_value,
            run_id=run_id,
            latency_us=lats,
            source=str(log_file),
        ))

    return records
