"""
Unified paper figure generator with descriptive filenames.

Calls existing plot_fig*.py functions directly (no subprocesses),
generates all needed figures into output_named/ with consistent,
content-descriptive filenames.

Figure registry (name → generator group):

  Introduction
  ────────────────────────────────────────────────────────────────────────
  intro-placement-sqp1        → intro_placement
  intro-placement-sqp2        → intro_placement
  intro-interleaved-sweep     → intro_comparison
  intro-traceoff-lat-cmp      → intro_comparison

  Case Study 1
  ────────────────────────────────────────────────────────────────────────
  case1-step0-e2e-latency      → case1_diagnostic
  case1-step1-traceoff-lat-cmp → case1_diagnostic
  case1-step1-traceon-lat-cmp  → case1_diagnostic
  case1-step3-mc-lat-sweep     → case1_intervention
  case1-step3-mc-response      → case1_intervention_result

  Case Study 2
  ────────────────────────────────────────────────────────────────────────
  case2-step0-e2e-latency          → case2_diagnostic
  case2-step1-layer-decomp         → case2_diagnostic
  case2-step1-ga-scores            → case2_diagnostic
  case2-step3-placement-lat-sweep  → case2_placement_sweep
  case2-step3-placement-response   → case2_placement_result
  case2-step3-mc-lat-sweep         → case2_mc_iopoll
  case2-step3-mc-response          → case2_mc_result

  RocksDB
  ────────────────────────────────────────────────────────────────────────
  rocksdb-backend-comparison  → rocksdb_backend_comparison
  rocksdb-step0-e2e-latency   → rocksdb_step0_profile
  rocksdb-step1-gscore        → rocksdb_step1_gscore
  rocksdb-step3-interventions → rocksdb_step3_interventions

Usage:
    # Generate all figures
    python figures/generate_paper_figures.py

    # Generate specific figures
    python figures/generate_paper_figures.py \\
        --figures case1-step0-e2e-latency rocksdb-step1-gscore

    # Check which files are already present (no generation)
    python figures/generate_paper_figures.py --verify-only

    # List all registered figure names
    python figures/generate_paper_figures.py --list
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent
PAPER_FIG_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = PAPER_FIG_DIR / "output_named"

sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(PAPER_FIG_DIR))

# ---------------------------------------------------------------------------
# Figure registry: figure name → generator group key
# ---------------------------------------------------------------------------

FIGURE_GROUPS: dict[str, str] = {
    # Introduction ──────────────────────────────────────────────────────────
    "intro-placement-sqp1":             "intro_placement",
    "intro-placement-sqp2":             "intro_placement",
    "intro-interleaved-sweep":           "intro_comparison",
    "intro-traceoff-lat-cmp":            "intro_comparison",
    # Case Study 1 ──────────────────────────────────────────────────────────
    "case1-step0-e2e-latency":          "case1_diagnostic",
    "case1-step1-traceoff-lat-cmp":     "case1_diagnostic",
    "case1-step1-traceon-lat-cmp":      "case1_diagnostic",
    "case1-step3-mc-lat-sweep":         "case1_intervention",
    "case1-step3-mc-response":          "case1_intervention_result",
    # Case Study 2 ──────────────────────────────────────────────────────────
    "case2-step0-e2e-latency":          "case2_diagnostic",
    "case2-step1-layer-decomp":         "case2_diagnostic",
    "case2-step1-ga-scores":            "case2_diagnostic",
    "case2-step3-placement-lat-sweep":  "case2_placement_sweep",
    "case2-step3-placement-response":   "case2_placement_result",
    "case2-step3-mc-lat-sweep":         "case2_mc_iopoll",
    "case2-step3-mc-response":          "case2_mc_result",
    # RocksDB ───────────────────────────────────────────────────────────────
    "rocksdb-backend-comparison":       "rocksdb_backend_comparison",

    "rocksdb-step0-e2e-latency":        "rocksdb_step0_profile",
    "rocksdb-step1-gscore":             "rocksdb_step1_gscore",
    "rocksdb-step3-interventions":      "rocksdb_step3_interventions",
}


def _load_generators() -> dict[str, "callable[[Path], None]"]:
    """Import and return all generator callables, keyed by group name."""
    from plot_overview import (
        make_fig1 as _make_fig1,
        make_fig2 as _make_fig2,
    )
    from plot_case1 import (
        make_diagnostic_panels as _case1_diag,
        make_intervention_panels as _case1_interv,
        save_intervention_result as _case1_interv_result,
    )
    from plot_case2 import (
        make_diagnostic_panels as _case2_diag,
        save_iopoll_mc_single as _case2_mc_iopoll,
        save_placement_pct_sweep as _case2_placement_pct_sweep,
        save_intervention_result_placement as _case2_placement_result,
        save_intervention_result_mc as _case2_mc_result,
    )
    from plot_rocksdb import (
        save_step0_b as _rocksdb_step0_b,
        save_step3_b as _rocksdb_step3_b,
        save_step1_gscore as _rocksdb_step1_gscore,
        save_table5 as _rocksdb_table5,
    )

    return {
        "intro_placement":          _make_fig1,
        "intro_comparison":         _make_fig2,
        "case1_diagnostic":         _case1_diag,
        "case2_diagnostic":         _case2_diag,
        "case1_intervention":       _case1_interv,
        "case1_intervention_result": _case1_interv_result,
        "case2_mc_iopoll":           _case2_mc_iopoll,
        "case2_placement_sweep":     _case2_placement_pct_sweep,
        "case2_placement_result":    _case2_placement_result,
        "case2_mc_result":           _case2_mc_result,
        "rocksdb_backend_comparison": _rocksdb_table5,
        "rocksdb_step0_profile":     _rocksdb_step0_b,
        "rocksdb_step1_gscore":      _rocksdb_step1_gscore,
        "rocksdb_step3_interventions": _rocksdb_step3_b,
    }


def _required_groups(figure_names: list[str]) -> list[str]:
    """Return the ordered, deduplicated list of generator groups needed."""
    seen: set[str] = set()
    groups: list[str] = []
    for name in figure_names:
        group = FIGURE_GROUPS[name]
        if group not in seen:
            seen.add(group)
            groups.append(group)
    return groups


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def generate(
    figure_names: list[str] | None = None,
    output_dir: Path | None = None,
) -> dict[str, bool]:
    """
    Generate the requested figures and write them to *output_dir*.

    Each generator is called directly with *output_dir*; plot functions
    write output files with descriptive names, so no renaming is needed.

    Returns a dict mapping {name: success (bool)}.
    """
    targets = figure_names if figure_names else list(FIGURE_GROUPS.keys())
    out_dir = output_dir if output_dir else OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    generators = _load_generators()
    groups_needed = _required_groups(targets)

    errors: dict[str, Exception] = {}
    for group_key in groups_needed:
        print(f"  [gen] {group_key} ...")
        try:
            generators[group_key](out_dir)
        except Exception as exc:
            errors[group_key] = exc
            print(f"  [ERR] {group_key}: {exc}")

    results: dict[str, bool] = {}
    for name in targets:
        group = FIGURE_GROUPS[name]
        if group in errors:
            results[name] = False
            continue
        png_path = out_dir / f"{name}.png"
        results[name] = png_path.exists()
        if results[name]:
            print(f"  [out] {name}.png")
        else:
            print(f"  [warn] expected output not found: {name}.png")

    return results


# ---------------------------------------------------------------------------
# Presence verification
# ---------------------------------------------------------------------------

def verify(output_dir: Path | None = None) -> list[dict]:
    """
    Check which expected .png files exist in *output_dir*.

    Returns a list of dicts: {name, ok, path}.
    """
    out_dir = output_dir if output_dir else OUTPUT_DIR
    return [
        {
            "name": name,
            "ok":   (out_dir / f"{name}.png").exists(),
            "path": str(out_dir / f"{name}.png"),
        }
        for name in FIGURE_GROUPS
    ]


def _print_verify(report: list[dict]) -> None:
    ok_count = sum(1 for r in report if r["ok"])
    total = len(report)
    print(f"\nVerification: {ok_count}/{total} figures present in output_named/")
    for r in report:
        status = "OK     " if r["ok"] else "MISSING"
        print(f"  [{status}] {r['name']}")


# ---------------------------------------------------------------------------
# Verification report (Markdown)
# ---------------------------------------------------------------------------

def write_verification_report(output_dir: Path | None = None) -> None:
    """Write figure_values_verified.md (figure display values only).

    Diagnostic protocol output integrity is checked separately by:
        python scripts/reproduce/verify_protocol.py
    """
    import sys as _sys
    _sys.path.insert(0, str(PAPER_FIG_DIR))

    from verify_figures import build_axis_b_report   # type: ignore[import]

    out_dir = output_dir if output_dir else OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "figure_values_verified.md"

    lines: list[str] = [
        "# Figure Values Verification Report",
        "",
        "Records the latency and measurement values as displayed in each"
        " paper figure, sourced from statistical CSVs.",
        "",
    ]

    lines += build_axis_b_report()
    lines += ["", "---", ""]

    # ── Output file inventory ─────────────────────────────────────────────
    lines += [
        "## Output File Inventory", "",
        "| Figure Name | PNG Present |",
        "|-------------|-------------|",
    ]
    for name in FIGURE_GROUPS:
        present = "Yes" if (out_dir / f"{name}.png").exists() else "No"
        lines.append(f"| `{name}` | {present} |")
    lines.append("")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  [report] {report_path}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=textwrap.dedent("""\
            Generate paper figures with descriptive filenames.
            Output directory: figures/output_named/
        """),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--figures",
        nargs="+",
        metavar="NAME",
        choices=list(FIGURE_GROUPS),
        help="Generate only the specified figures (default: all).",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Check which output files are present; skip generation.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Print all registered figure names, then exit.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help=f"Override output directory (default: {OUTPUT_DIR}).",
    )
    args = parser.parse_args()

    out_dir: Path = args.output_dir if args.output_dir else OUTPUT_DIR

    if args.list:
        col = max(len(n) for n in FIGURE_GROUPS) + 2
        print("Registered figures:")
        print()
        current_prefix = ""
        for name in FIGURE_GROUPS:
            prefix = name.split("-")[0]
            if prefix != current_prefix:
                print(f"  # {prefix.upper()}")
                current_prefix = prefix
            print(f"  {name}")
        print()
        return

    if args.verify_only:
        report = verify(out_dir)
        _print_verify(report)
        return

    targets = args.figures if args.figures else None
    n_targets = len(targets) if targets else len(FIGURE_GROUPS)
    print(f"Generating {n_targets} figure(s) → {out_dir}")
    print()

    results = generate(targets, out_dir)

    # Summary
    ok_names    = [n for n, v in results.items() if v]
    failed_names = [n for n, v in results.items() if not v]
    print()
    print(f"Done: {len(ok_names)}/{len(results)} figures generated successfully.")
    if failed_names:
        print("Failed:")
        for n in failed_names:
            print(f"  {n}")

    # Verification report
    write_verification_report(out_dir)


if __name__ == "__main__":
    main()
