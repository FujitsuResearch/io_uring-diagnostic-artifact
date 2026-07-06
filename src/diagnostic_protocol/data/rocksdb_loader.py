"""
diagnostic_protocol/data/rocksdb_loader.py
-------------------------------------------
Loader that converts RocksDB WAL sweep CSVs / ftrace data / intervention CSVs
into RunRecord / LayerRecord / InterventionRecord objects.

This module is placed as part of the diagnostic_protocol package and
is imported and used by run_rocksdb.py.

Design notes:
  - run_idx in the sweep CSV is a global sequence number across the whole CSV, so
    the order of appearance within each (mode, theta) group (1-based) is used as
    run_id (local_rid).
  - ftrace histograms use interval midpoint linear interpolation for ns-resolution bucket data.
  - Each function receives paths and configuration as arguments; no global constants are used.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

from diagnostic_protocol.data.schema import (
    ConditionKey, RunRecord, LayerRecord, InterventionRecord,
)

# ---------------------------------------------------------------------------
# Internal constants: filename patterns
# ---------------------------------------------------------------------------
_CSV_RE = re.compile(
    r"ftrace_(?P<state>off|on)_round_(?P<round_id>\d+)_mode_(?P<mode>[a-z_]+)"
    r"_\d{8}_\d{6}\.csv$"
)
_TRACE_RE = re.compile(
    r"ftrace_on_round_(?P<round_id>\d+)_mode_(?P<mode>[a-z_]+)"
    r"_ftrace_results_\d{8}_\d{6}\.trace$"
)
_BUCKET_RE = re.compile(
    r"\{\s*lat:\s*~\s*(?P<lo>\d+)-(?P<hi>\d+)\s*\}\s*hitcount:\s*(?P<count>\d+)"
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _parse_histogram_dir(trace_dir: Path) -> Dict[str, Dict[str, float]]:
    """Parse a ftrace histogram directory and return {layer: {pct_str: midpoint_value}}."""
    layer_pcts: Dict[str, Dict[str, float]] = {}
    for layer in ["uring", "block", "nvme"]:
        fpath = trace_dir / f"{layer}_latency_distribution.txt"
        if not fpath.exists():
            continue
        buckets: List[Tuple[float, int]] = []
        with open(fpath) as f:
            for line in f:
                m = _BUCKET_RE.search(line)
                if m:
                    lo, hi = int(m.group("lo")), int(m.group("hi"))
                    midpoint = (lo + hi) / 2.0
                    count = int(m.group("count"))
                    if count > 0:
                        buckets.append((midpoint, count))
        if not buckets:
            continue
        total = sum(c for _, c in buckets)
        pcts: Dict[str, float] = {}
        for pct_str, pct_val in [("50", 0.50), ("95", 0.95), ("99", 0.99)]:
            cum = 0
            for midpoint, count in buckets:
                cum += count
                if cum >= total * pct_val:
                    pcts[pct_str] = midpoint
                    break
        layer_pcts[layer] = pcts
    return layer_pcts


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_sweep_records(
    sweep_csv: Path,
    uring_modes: List[str],
    percentile_cols: Dict[str, str],
) -> List[RunRecord]:
    """
    Load a RocksDB WAL full-sweep CSV and return a list of RunRecord objects.

    run_idx in the CSV is a global sequence number, so the order of appearance
    within each (mode, theta) group (1-based) is used as run_id (local_rid).

    Args:
        sweep_csv:       path to merged.csv
        uring_modes:     list of target mode names (e.g. ["uring", "uring_iopoll", ...])
        percentile_cols: percentile-to-column mapping, e.g. {"50": "p50_us", ...}
    """
    with open(sweep_csv, newline="") as f:
        rows = list(csv.DictReader(f))

    groups: Dict[Tuple, List[dict]] = defaultdict(list)
    for row in rows:
        if row["mode"] not in uring_modes:
            continue
        key = (row["mode"], row["batch_size"], row["threads"], row["value_size_bytes"])
        groups[key].append(row)
    for key in groups:
        groups[key].sort(key=lambda r: int(r["run_idx"]))

    records: List[RunRecord] = []
    for (mode, bs_str, th_str, vs_str), group_rows in groups.items():
        bs    = int(bs_str)
        th    = int(th_str)
        vs_kb = int(vs_str) // 1024
        theta = ConditionKey(op="write", bs_kb=4, batch=bs, uthr=th, sqp=vs_kb)
        for local_rid, row in enumerate(group_rows, start=1):
            lat: Dict[str, float] = {}
            for pct, col in percentile_cols.items():
                try:
                    lat[pct] = float(row[col])
                except (KeyError, ValueError):
                    pass
            records.append(RunRecord(
                theta=theta, mode=mode, run_id=local_rid,
                latency_us=lat, trace_state="off",
                throughput_mbs=None,
                source=str(sweep_csv),
            ))
    return records


def load_ftrace_records(
    ftrace_dir: Path,
    target_theta: ConditionKey,
    uring_modes: List[str],
    percentile_cols: Dict[str, str],
) -> Tuple[List[RunRecord], List[RunRecord], List[LayerRecord]]:
    """
    Load ftrace data from a directory and return (records_off, records_on, layer_records).

    Returns:
        records_off   - list of ftrace-off e2e RunRecord objects
        records_on    - list of ftrace-on  e2e RunRecord objects
        layer_records - list of LayerRecord objects (computed from ftrace histograms)
    """
    records_off: List[RunRecord] = []
    records_on:  List[RunRecord] = []
    layer_records_list: List[LayerRecord] = []

    for fpath in sorted(ftrace_dir.glob("*.csv")):
        m = _CSV_RE.search(fpath.name)
        if not m:
            continue
        state = m.group("state")
        rid   = int(m.group("round_id"))
        mode  = m.group("mode")
        if mode not in uring_modes:
            continue
        with open(fpath, newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            continue
        lat_us: Dict[str, float] = {}
        for pct_key, col in percentile_cols.items():
            try:
                lat_us[pct_key] = float(rows[0][col])
            except (KeyError, ValueError):
                pass
        rec = RunRecord(
            theta=target_theta, mode=mode, run_id=rid,
            latency_us=lat_us, trace_state=state,
            throughput_mbs=None, source=str(fpath),
        )
        if state == "off":
            records_off.append(rec)
        else:
            records_on.append(rec)

    for entry in sorted(ftrace_dir.iterdir()):
        if not entry.is_dir():
            continue
        m = _TRACE_RE.search(entry.name)
        if not m:
            continue
        rid  = int(m.group("round_id"))
        mode = m.group("mode")
        if mode not in uring_modes:
            continue
        layer_pcts = _parse_histogram_dir(entry)
        for layer, pcts in layer_pcts.items():
            layer_records_list.append(LayerRecord(
                theta=target_theta,
                mode=mode,
                run_id=rid,
                layer=layer,
                latency_us=pcts,
                source=str(entry),
            ))

    return records_off, records_on, layer_records_list


def load_min_complete_records(
    csv_path: Path,
    target_theta: ConditionKey,
    uring_modes: List[str],
    percentile_cols: Dict[str, str],
) -> List[InterventionRecord]:
    """Load a min_complete intervention experiment CSV and return a list of InterventionRecord objects."""
    records: List[InterventionRecord] = []
    with open(csv_path, newline="") as f:
        rows = list(csv.DictReader(f))
    occurrence_counter: Dict[Tuple[str, int], int] = defaultdict(int)
    for row in rows:
        mode = row["mode"]
        if mode not in uring_modes:
            continue
        try:
            mc = int(row["min_complete"])
        except (KeyError, ValueError):
            continue
        lat: Dict[str, float] = {}
        for pct, col in percentile_cols.items():
            try:
                lat[pct] = float(row[col])
            except (KeyError, ValueError):
                pass
        occurrence_counter[(mode, mc)] += 1
        run_id = occurrence_counter[(mode, mc)]
        records.append(InterventionRecord(
            theta=target_theta,
            mode=mode,
            handle_name="min_complete",
            handle_value=mc,
            latency_us=lat,
            run_id=run_id,
            source=str(csv_path),
        ))
    return records


def load_taskrun_policy_records(
    csv_path: Path,
    target_theta: ConditionKey,
    percentile_cols: Dict[str, str],
) -> List[InterventionRecord]:
    """Load a taskrun_policy intervention experiment CSV and return a list of InterventionRecord objects."""
    TASKRUN_MODE_MAP = {
        "uring":               ("uring",              0),
        "uring_coop":          ("uring",              1),
        "uring_sqpoll":        ("uring_sqpoll",        0),
        "uring_iopoll":        ("uring_iopoll",        0),
        "uring_sqpoll_iopoll": ("uring_sqpoll_iopoll", 0),
    }
    records: List[InterventionRecord] = []
    with open(csv_path, newline="") as f:
        rows = list(csv.DictReader(f))
    occurrence_counter: Dict[Tuple[str, int], int] = defaultdict(int)
    for row in rows:
        raw_mode = row["mode"]
        if raw_mode not in TASKRUN_MODE_MAP:
            continue
        mapped_mode, handle_value = TASKRUN_MODE_MAP[raw_mode]
        lat: Dict[str, float] = {}
        for pct, col in percentile_cols.items():
            try:
                lat[pct] = float(row[col])
            except (KeyError, ValueError):
                pass
        occurrence_counter[(mapped_mode, handle_value)] += 1
        run_id = occurrence_counter[(mapped_mode, handle_value)]
        records.append(InterventionRecord(
            theta=target_theta,
            mode=mapped_mode,
            handle_name="taskrun_policy",
            handle_value=handle_value,
            latency_us=lat,
            run_id=run_id,
            source=f"{csv_path} (raw={raw_mode})",
        ))
    return records
