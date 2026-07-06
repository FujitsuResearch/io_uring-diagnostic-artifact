"""
step1/association_quality.py
----------------------------
Compute event-linkage (pairing) quality statistics from ftrace trace directories.

Background
----------
The ftrace-based layer latency measurement relies on synthetic events generated
by pairing a *start* event (e.g. io_uring_submit_req) with its matching *end*
event (e.g. io_uring_complete) via an ftrace histogram `onmatch()` trigger.

Each start event writes a timestamp to a per-key (ctx, req) histogram cell;
the end event reads that timestamp and fires the synthetic latency event.
If the start event was never recorded (e.g. the I/O was submitted before
tracing began, or the key was evicted due to histogram overflow), the synthetic
event is never generated and the request is "unmatched".

This module computes, for each `.trace` directory, the fraction of start events
that did NOT produce a paired synthetic (latency) event — the *linkage error
rate*.  It also surfaces any histogram key-space overflow (Dropped > 0).

Metrics (per layer per round×mode)
------------------------------------
  unmatched_rate  = 1 - paired_hits / start_hits          (∈ [0, 1])
  dropped_rate    = dropped / (hits + dropped)             (∈ [0, 1])

where:
  uring  : start = uring_submit_hist.Hits,  paired = uring_pairing_hist.Hits
  block  : start = block_issue_hist.Hits,
           paired = block_direct_pairing_hist.Hits + block_remote_pairing_hist.Hits
  nvme   : start = nvme_setup_hist.Hits,    paired = nvme_pairing_hist.Hits

Aggregated statistics across all trace dirs in a step1_dir
-----------------------------------------------------------
Per layer:
  n_dirs          : number of trace dirs that contain data for this layer
  mean_unmatched  : mean unmatched_rate across dirs
  max_unmatched   : worst-case unmatched_rate
  total_dropped   : sum of Dropped across all relevant histogram files
  n_dropped_dirs  : number of dirs where any Dropped > 0

The uring layer also records per_dir_unmatched (list of per-dir dicts) for
fine-grained reporting.
"""

from __future__ import annotations

import glob
import os
import re
import statistics
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Internal: parse Totals block from a histogram file
# ---------------------------------------------------------------------------
_HITS_RE    = re.compile(r'Hits:\s+(\d+)')
_ENTRIES_RE = re.compile(r'Entries:\s+(\d+)')
_DROPPED_RE = re.compile(r'Dropped:\s+(\d+)')


def _parse_hist_totals(path: str) -> Optional[Dict[str, int]]:
    """
    Parse the ``Totals:`` block of a single ftrace histogram file.

    Returns ``{"hits": N, "entries": N, "dropped": N}`` or ``None``
    if the file does not exist or contains no parseable Totals block.
    """
    if not os.path.exists(path):
        return None
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return None
    mh = _HITS_RE.search(text)
    me = _ENTRIES_RE.search(text)
    md = _DROPPED_RE.search(text)
    if mh is None or me is None or md is None:
        return None
    return {
        "hits":    int(mh.group(1)),
        "entries": int(me.group(1)),
        "dropped": int(md.group(1)),
    }


# ---------------------------------------------------------------------------
# Per-trace-dir quality
# ---------------------------------------------------------------------------
def compute_trace_dir_quality(trace_dir: str) -> Dict[str, Dict]:
    """
    Compute linkage quality for a single ``.trace`` directory.

    Returns a dict keyed by layer name, each containing:

    .. code-block:: python

        {
            "start_hits":       int,   # start-event histogram Hits
            "paired_hits":      int,   # completion-event histogram Hits
            "unmatched_rate":   float, # 1 - paired_hits / start_hits; 0.0 if start_hits==0
            "total_dropped":    int,   # sum of Dropped across start+paired hists
            "has_data":         bool,  # True if at least start or paired file found
        }

    Layers covered: ``"uring"``, ``"block"``, ``"nvme"``.
    If a file is absent its Hits/Dropped are treated as 0 (not an error;
    some modes produce no block_direct events, for example).
    """

    def _hits(fname: str) -> Tuple[int, int]:
        """Returns (hits, dropped) from a file, or (0, 0) if absent."""
        t = _parse_hist_totals(os.path.join(trace_dir, fname))
        if t is None:
            return 0, 0
        return t["hits"], t["dropped"]

    results: Dict[str, Dict] = {}

    # ---- uring ----
    sub_hits, sub_dropped = _hits("uring_submit_hist.txt")
    pair_hits, pair_dropped = _hits("uring_pairing_hist.txt")
    has_u = (sub_hits > 0) or (pair_hits > 0)
    u_unmatched = (1.0 - pair_hits / sub_hits) if sub_hits > 0 else 0.0
    results["uring"] = {
        "start_hits":     sub_hits,
        "paired_hits":    pair_hits,
        "unmatched_rate": u_unmatched,
        "total_dropped":  sub_dropped + pair_dropped,
        "has_data":       has_u,
    }

    # ---- block (direct + remote) ----
    issue_hits, issue_dropped = _hits("block_issue_hist.txt")
    direct_hits, direct_dropped = _hits("block_direct_pairing_hist.txt")
    remote_hits, remote_dropped = _hits("block_remote_pairing_hist.txt")
    block_paired = direct_hits + remote_hits
    has_b = (issue_hits > 0) or (block_paired > 0)
    b_unmatched = (1.0 - block_paired / issue_hits) if issue_hits > 0 else 0.0
    results["block"] = {
        "start_hits":     issue_hits,
        "paired_hits":    block_paired,
        "unmatched_rate": b_unmatched,
        "total_dropped":  issue_dropped + direct_dropped + remote_dropped,
        "has_data":       has_b,
    }

    # ---- nvme ----
    setup_hits, setup_dropped = _hits("nvme_setup_hist.txt")
    nvme_pair_hits, nvme_pair_dropped = _hits("nvme_pairing_hist.txt")
    has_n = (setup_hits > 0) or (nvme_pair_hits > 0)
    n_unmatched = (1.0 - nvme_pair_hits / setup_hits) if setup_hits > 0 else 0.0
    results["nvme"] = {
        "start_hits":     setup_hits,
        "paired_hits":    nvme_pair_hits,
        "unmatched_rate": n_unmatched,
        "total_dropped":  setup_dropped + nvme_pair_dropped,
        "has_data":       has_n,
    }

    return results


# ---------------------------------------------------------------------------
# Aggregate across all trace dirs in a step1 directory
# ---------------------------------------------------------------------------

# Simplified trace-dir name: ftrace_on_round_{N}_mode_{mode}_ftrace_results_{ts}.trace
_TRACE_DIR_RE = re.compile(
    r"ftrace_on_round_(?P<round_id>\d+)_mode_(?P<mode>[a-z_]+)_ftrace_results_"
)
# Full trace-dir name (older case_exp sweeps)
_TRACE_DIR_FULL_RE = re.compile(
    r"ftrace_on_round_(?P<round_id>\d+)_op_(?P<op>[a-z]+)_bs_\d+KB_batch_\d+_"
    r"mode_(?P<mode>[a-z_]+)_uthr\d+_sqp-?\d+_ftrace_"
)


def compute_step1_association_quality(step1_dir: str) -> Dict:
    """
    Scan all ``.trace`` directories in *step1_dir* and compute aggregate
    linkage-error statistics for each layer.

    Parameters
    ----------
    step1_dir : path to a case_exp or rocksdb ftrace sweep directory
                (e.g. ``logs/case_exp/sweep_case2_20260307_065144/case1``)

    Returns
    -------
    {
        "n_dirs_scanned":  int,
        "layers": {
            "uring": {
                "n_dirs":          int,
                "mean_unmatched":  float,   # mean unmatched_rate across dirs with data
                "max_unmatched":   float,
                "total_dropped":   int,
                "n_dropped_dirs":  int,
                "per_dir":         [ {"trace_dir": str, "round_id": int, "mode": str,
                                       "start_hits": int, "paired_hits": int,
                                       "unmatched_rate": float,
                                       "total_dropped": int}, ... ]
            },
            "block": { ... },
            "nvme":  { ... },
        }
    }
    """
    trace_dirs = sorted(glob.glob(os.path.join(step1_dir, "*.trace")))
    # Also check for nested structure (some sweeps store traces in sub-dirs)
    if not trace_dirs:
        trace_dirs = sorted(glob.glob(os.path.join(step1_dir, "**", "*.trace"),
                                      recursive=False))

    per_layer: Dict[str, List[dict]] = {"uring": [], "block": [], "nvme": []}

    for td in trace_dirs:
        if not os.path.isdir(td):
            continue
        dname = os.path.basename(td)

        # Extract round_id + mode from directory name
        m = _TRACE_DIR_RE.search(dname)
        if m is None:
            m = _TRACE_DIR_FULL_RE.search(dname)
        if m is None:
            continue

        round_id = int(m.group("round_id"))
        mode = m.group("mode")

        dir_quality = compute_trace_dir_quality(td)

        for layer, stats in dir_quality.items():
            if not stats["has_data"]:
                continue
            per_layer[layer].append({
                "trace_dir":      dname,
                "round_id":       round_id,
                "mode":           mode,
                "start_hits":     stats["start_hits"],
                "paired_hits":    stats["paired_hits"],
                "unmatched_rate": stats["unmatched_rate"],
                "total_dropped":  stats["total_dropped"],
            })

    summary: Dict = {"n_dirs_scanned": len(trace_dirs), "layers": {}}

    for layer, entries in per_layer.items():
        if not entries:
            summary["layers"][layer] = {
                "n_dirs":         0,
                "mean_unmatched": None,
                "max_unmatched":  None,
                "total_dropped":  0,
                "n_dropped_dirs": 0,
                "per_dir":        [],
            }
            continue

        rates = [e["unmatched_rate"] for e in entries]
        dropped_list = [e["total_dropped"] for e in entries]
        summary["layers"][layer] = {
            "n_dirs":         len(entries),
            "mean_unmatched": statistics.mean(rates),
            "max_unmatched":  max(rates),
            "total_dropped":  sum(dropped_list),
            "n_dropped_dirs": sum(1 for d in dropped_list if d > 0),
            "per_dir":        entries,
        }

    return summary
