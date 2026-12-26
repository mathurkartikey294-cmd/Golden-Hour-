# Simulation & Benchmarks

Owner: **Kartikey** (`T06`, `T17`).

> **SIMULATED DATA** — All benchmark scenarios, hospitals, ambulances, and capacities are synthetic.
> Weights (`RED=10`, `YELLOW=3`, `GREEN=1`), queue penalty (`20 min`), `UNKNOWN` penalty (`25 min`),
> and `ALS` extra-wait threshold (`8 min`) are configurable heuristics, **not medically validated**.

## Scope
- `T06`: Compare **naive nearest**, **greedy**, and pluggable **CP-SAT optimal** (`T04`) across 100 deterministic seeded Delhi-area MCI scenarios (`sim/run_comparison.py`).
- `T17` (Phase 2): Stress test with 3 crashes, 50 victims, 15 ambulances, silent hospitals, and solver time limit with greedy fallback.

## Running `T06`

From the repository root:

```bash
# Baseline run (naive_nearest vs greedy only; zero OR-Tools import required)
python -m sim.run_comparison --scenarios 100 --seed 42

# Export Markdown and JSON reports
python -m sim.run_comparison --scenarios 100 --seed 42 --md-out sim/report.md --json-out sim/report.json

# Include T04 CP-SAT optimizer lazily (prints a clear message if unavailable/stubbed)
python -m sim.run_comparison --scenarios 100 --seed 42 --with-t04 --md-out sim/report.md --json-out sim/report.json
```

*(Note: `sim/report.md` is not committed with synthetic optimal numbers until `T04` is merged and actually executed.)*

## Plugging in `T04` (`OptimizerFn`)

`sim/run_comparison.py` exposes `SolverFn` and `BenchmarkConfig`, matching `backend/app/core/state.py`'s `OptimizerFn` signature and `RuntimeConfig` attributes via duck typing:

```python
from backend.app.core.optimizer import optimize
from sim.run_comparison import format_markdown_report, run_benchmark

result = run_benchmark(count=100, seed=42, optimal_solver=optimize, optimal_solver_name="cp_sat_optimal")
print(format_markdown_report(result))
```

## Metric Definitions

All solvers are scored on a **single uniform physical-clock evaluator** (`evaluate_assignments`) so baselines cannot appear faster by omitting multi-trip waits or hospital queues:

- **Weighted objective (`planned` / `realized`)**:
  `sum(weight[priority] * (total_min + unknown_penalty_if_unknown + divert_penalty_if_stable_divert))`
  where `RED=10`, `YELLOW=3`, `GREEN=1`. With a proven optimal solve, CP-SAT cannot lose on its own weighted objective against the planning snapshot.
- **Unweighted average time (`min`)**: Mean physical `total_min` (`eta_scene + loading + drive + queue`) across assigned non-`BLACK` victims. `unknown_hospital_penalty_min` is **excluded** from physical `total_min` (Rule 6 / ADR-004).
- **Worst single-victim time (`min`)**: Maximum physical `total_min` across assigned non-`BLACK` victims.
- **Solver runtime (`ms`)**: Wall-clock solver time per scenario (`mean`, `p95`, `max`).
- **Stale / `UNKNOWN` hospital subset**: Compares *planned* outcomes (evaluated against `planning_hospitals`) against *realized* outcomes (evaluated against `ground_truth_hospitals` with mutations such as `NO_BAY`, `CT_DOWN`, `NO_NEURO`, `DIVERT`, and healthy-`UNKNOWN` traps where avoiding an `UNKNOWN` hospital incurs longer realized physical time).
- **Explicit worse cases (`optimal_worse_cases`, `greedy_vs_naive_worse_cases`)**: Flags every `(scenario, baseline)` pair where the candidate solver does worse on planned unweighted average time, planned worst single-victim time, runtime, unassigned count, OR realized stale/`UNKNOWN` outcomes (average time, worst time, realized objective, or realized capability mismatches).

## Testing

`pyproject.toml` sets `testpaths = ["backend/tests"]`, so invoke pytest explicitly on `sim/test_run_comparison.py`:

```bash
pytest sim/test_run_comparison.py backend/tests/test_contracts.py -v
```
