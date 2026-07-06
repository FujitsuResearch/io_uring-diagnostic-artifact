# figures — Paper Figure Generation Scripts

Scripts that generate all figures (Figs. 1, 2, 5–10) from the collected data.
Output PDFs and PNGs are written to `figures/output_named/` with descriptive filenames.

All commands must be run from the **artifact root directory**.

---

## Files

```
figures/
├── generate_paper_figures.py  # Entry point — generates all figures at once
├── plot_overview.py           # Intro figures (§1): placement, mode comparison
├── plot_case1.py              # Case 1 figures (§5.2): diagnostic + intervention
├── plot_case2.py              # Case 2 figures (§5.3): diagnostic + intervention
├── plot_rocksdb.py            # RocksDB figures (§5.4): backend comparison (Fig. 9) + diagnostic panels (Fig. 10)
├── extract_figure_values.py   # Extract numeric values cited in the paper
├── utils.py                   # Shared constants, data loaders, plot helpers
├── figures.sh                 # Shell wrapper: generate all figures
└── tables.sh                  # Shell wrapper: generate Fig. 9 (RocksDB backend comparison)
```

---

## Figure–Script Mapping

> Figure numbers are recorded here only. Function names, CLI arguments, and group keys in Python scripts do not use figure numbers.

| Figure | Description | Script | Group key |
|--------|-------------|--------|-----------|
| Fig. 1a | Placement (sqp=1) | `plot_overview.py` | `intro_placement` |
| Fig. 1b | Placement (sqp=2) | `plot_overview.py` | `intro_placement` |
| Fig. 2a | Interleaved sweep | `plot_overview.py` | `intro_comparison` |
| Fig. 2b | Trace-off comparison | `plot_overview.py` | `intro_comparison` |
| Fig. 5a | Case 1 step0 e2e latency | `plot_case1.py` | `case1_diagnostic` |
| Fig. 5b | Case 1 step1 trace-off layer decomp diff | `plot_case1.py` | `case1_diagnostic` |
| Fig. 5c | Case 1 step1 trace-on layer decomp | `plot_case1.py` | `case1_diagnostic` |
| Fig. 6a | Case 1 step3 min_complete sweep | `plot_case1.py` | `case1_intervention` |
| Fig. 6b | Case 1 step3 min_complete result | `plot_case1.py` | `case1_intervention_result` |
| Fig. 7a | Case 2 step0 e2e latency | `plot_case2.py` | `case2_diagnostic` |
| Fig. 7b | Case 2 step1 layer decomp diff | `plot_case2.py` | `case2_diagnostic` |
| Fig. 7c | Case 2 step1 G_a scores | `plot_case2.py` | `case2_diagnostic` |
| Fig. 8a | Case 2 step3 placement profiles | `plot_case2.py` | `case2_placement_sweep` |
| Fig. 8b | Case 2 step3 placement response | `plot_case2.py` | `case2_placement_result` |
| Fig. 8c | Case 2 step3 iopoll profiles | `plot_case2.py` | `case2_mc_iopoll` |
| Fig. 8d | Case 2 step3 iopoll response | `plot_case2.py` | `case2_mc_result` |
| Fig. 9  | RocksDB backend comparison | `plot_rocksdb.py` | `rocksdb_backend_comparison` |
| Fig. 10a | RocksDB step0 e2e latency | `plot_rocksdb.py` | `rocksdb_step0_profile` |
| Fig. 10b | RocksDB step1 G_a score | `plot_rocksdb.py` | `rocksdb_step1_gscore` |
| Fig. 10c | RocksDB step3 interventions | `plot_rocksdb.py` | `rocksdb_step3_interventions` |

---

## Usage

### Generate all figures

```bash
bash figures/figures.sh
```

Or directly:

```bash
python3 figures/generate_paper_figures.py

# Specific figures only
python3 figures/generate_paper_figures.py --figures case1-step0-e2e-latency rocksdb-backend-comparison

# Check which output files already exist (no generation)
python3 figures/generate_paper_figures.py --verify-only

# List all registered figure names
python3 figures/generate_paper_figures.py --list
```

### Run individual scripts

```bash
python3 figures/plot_overview.py --fig placement --output-dir /tmp/figs
python3 figures/plot_case1.py --output-dir /tmp/figs
python3 figures/plot_case2.py --output-dir /tmp/figs
python3 figures/plot_rocksdb.py --output-dir /tmp/figs
```
