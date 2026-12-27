# Golden Hour — T06 Benchmark Report (SIMULATED)

> **SIMULATED DATA** — All hospitals, ambulances, capacities, and scenarios are synthetic.
> Objective weights (RED=10, YELLOW=3, GREEN=1), queue penalty (20 min), UNKNOWN penalty (25 min),
> and ALS extra-wait threshold (8 min) are configurable heuristics, **not medically validated**.

With a proven optimal solve, CP-SAT cannot lose on its own weighted objective against the
planning snapshot. Unweighted average time, worst single-victim time, solver runtime, and
realized outcomes under stale or `UNKNOWN` hospital data **can** be worse and are reported
explicitly below without cherry-picking.

- **Seed:** `42` | **Scenarios:** `100` | **Stale / UNKNOWN:** `90` (stale mismatches: `50`, planning `UNKNOWN`: `79`, healthy `UNKNOWN` traps: `14`)
- **Config:** `queue_penalty_min=20`, `loading_time_min=3`, `unknown_hospital_penalty_min=25`, `als_max_extra_wait_min=8`, `weights=(10/3/1)`

## All Scenarios

| Solver | N | Planned Obj | Realized Obj | Plan Avg (min) | Real Avg (min) | Plan Worst Avg (min) | Real Worst Avg (min) | Max Worst (Real) | RT Mean/P95/Max (ms) | Unassigned | Plan/Real Cap Miss | Call Hosp | Divert Viol | ALS Miss | Max Trip |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|---:|---:|---:|
| `naive_nearest` | 100 | 5406.36 | 5447.26 | 149.98 | 151.64 | 269.37 | 271.37 | 753.27 | 1.418/2.622/4.812 | 0 | 0/32 | 101 | 62 | 9 | 10 |
| `greedy` | 100 | 1997.01 | 2026.81 | 71.46 | 72.36 | 110.00 | 111.15 | 299.92 | 1.516/2.921/4.929 | 0 | 0/19 | 26 | 0 | 0 | 5 |
| `cp_sat_optimal` | 100 | 2061.08 | 2095.43 | 71.35 | 72.27 | 111.39 | 112.48 | 329.84 | 2338.061/5169.125/5553.372 | 0 | 13/31 | 28 | 0 | 0 | 8 |

## Stale / `UNKNOWN` Hospital Subset (Planned vs Realized)

| Solver | N | Planned Obj | Realized Obj | Plan Avg (min) | Real Avg (min) | Plan Worst Avg (min) | Real Worst Avg (min) | Max Worst (Real) | RT Mean/P95/Max (ms) | Unassigned | Plan/Real Cap Miss | Call Hosp | Divert Viol | ALS Miss | Max Trip |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|---:|---:|---:|
| `naive_nearest` | 90 | 5462.46 | 5507.90 | 147.92 | 149.76 | 266.18 | 268.40 | 753.27 | 1.438/2.766/4.812 | 0 | 0/32 | 101 | 53 | 8 | 10 |
| `greedy` | 90 | 2039.35 | 2072.46 | 71.25 | 72.24 | 110.50 | 111.78 | 299.92 | 1.519/2.887/4.929 | 0 | 0/19 | 26 | 0 | 0 | 5 |
| `cp_sat_optimal` | 90 | 2119.50 | 2157.67 | 71.38 | 72.40 | 112.46 | 113.68 | 329.84 | 2438.897/5171.322/5553.372 | 0 | 10/28 | 28 | 0 | 0 | 8 |

## Explicit Worse Cases (`cp_sat_optimal` vs baselines)

- Flagged `(scenario, baseline)` pairs: **200** across **100** unique scenarios.
- Breakdown by reason: `planned_unweighted_avg_worse`: 12, `planned_worst_victim_worse`: 16, `runtime_slower`: 200, `stale_realized_worse`: 37

Sample flagged cases (showing up to 12, time/stale regressions first):

| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |
|---|---|---|---|---|
| `BENCH-001` | `cp_sat_optimal` vs `greedy` | healthy UNK | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+8.95, realized_capability_mismatch_delta=+1, realized_objective_delta=-250.93, realized_unweighted_avg_delta_min=-3.16, realized_worst_victim_delta_min=+8.95, runtime_delta_ms=+5551.73 |
| `BENCH-001` | `cp_sat_optimal` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-9623.27, realized_unweighted_avg_delta_min=-148.6, realized_worst_victim_delta_min=-316.33, runtime_delta_ms=+5551.67 |
| `BENCH-002` | `cp_sat_optimal` vs `greedy` | healthy UNK | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+6.47, planned_worst_victim_delta_min=+48.96, realized_objective_delta=+247.14, realized_unweighted_avg_delta_min=+6.47, realized_worst_victim_delta_min=+48.96, runtime_delta_ms=+5165.99 |
| `BENCH-005` | `cp_sat_optimal` vs `greedy` | no | planned_worst_victim_worse, runtime_slower | planned_worst_victim_delta_min=+5.2, runtime_delta_ms=+172.399 |
| `BENCH-010` | `cp_sat_optimal` vs `greedy` | yes | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+4.67, realized_objective_delta=+234.72, realized_unweighted_avg_delta_min=-1.52, realized_worst_victim_delta_min=-10.09, runtime_delta_ms=+5367.63 |
| `BENCH-012` | `cp_sat_optimal` vs `greedy` | healthy UNK | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+8.54, realized_objective_delta=+0, realized_unweighted_avg_delta_min=+0, realized_worst_victim_delta_min=+8.54, runtime_delta_ms=+140.887 |
| `BENCH-015` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-438.92, realized_unweighted_avg_delta_min=-17.79, realized_worst_victim_delta_min=-70.05, runtime_delta_ms=+5096.72 |
| `BENCH-015` | `cp_sat_optimal` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-8496.84, realized_unweighted_avg_delta_min=-97.03, realized_worst_victim_delta_min=-214.68, runtime_delta_ms=+5096.84 |
| `BENCH-017` | `cp_sat_optimal` vs `greedy` | yes | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+33.2, planned_worst_victim_delta_min=+95.77, realized_capability_mismatch_delta=+1, realized_objective_delta=+1972.91, realized_unweighted_avg_delta_min=+33.2, realized_worst_victim_delta_min=+95.77, runtime_delta_ms=+5074.08 |
| `BENCH-018` | `cp_sat_optimal` vs `greedy` | yes | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+59.45, planned_worst_victim_delta_min=+151.3, realized_objective_delta=+1793.15, realized_unweighted_avg_delta_min=+59.45, realized_worst_victim_delta_min=+151.3, runtime_delta_ms=+5070.69 |
| `BENCH-019` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_objective_delta=+8.52, realized_unweighted_avg_delta_min=+0, realized_worst_victim_delta_min=-4.26, runtime_delta_ms=+5141.59 |
| `BENCH-021` | `cp_sat_optimal` vs `greedy` | yes | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+1.41, planned_worst_victim_delta_min=+17.38, realized_objective_delta=+1392.75, realized_unweighted_avg_delta_min=+1.41, realized_worst_victim_delta_min=+17.38, runtime_delta_ms=+5082.94 |

_(188 more flagged pairs omitted; see JSON export.)_

## Baseline Comparison Worse Cases (`greedy` vs `naive_nearest`)

- Flagged `(scenario, baseline)` pairs: **70** across **70** unique scenarios.
- Breakdown by reason: `planned_unweighted_avg_worse`: 1, `runtime_slower`: 69, `stale_realized_worse`: 1

Sample flagged cases (showing up to 12, time/stale regressions first):

| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |
|---|---|---|---|---|
| `BENCH-031` | `greedy` vs `naive_nearest` | yes | planned_unweighted_avg_worse, stale_realized_worse | planned_unweighted_avg_delta_min=+8.19, realized_objective_delta=-19.52, realized_unweighted_avg_delta_min=+8.19, realized_worst_victim_delta_min=-10.44 |
| `BENCH-002` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower | runtime_delta_ms=+0.016 |
| `BENCH-006` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.23 |
| `BENCH-009` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.164 |
| `BENCH-010` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+2.024 |
| `BENCH-011` | `greedy` vs `naive_nearest` | no | runtime_slower | runtime_delta_ms=+2.582 |
| `BENCH-013` | `greedy` vs `naive_nearest` | no | runtime_slower | runtime_delta_ms=+0.201 |
| `BENCH-014` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.311 |
| `BENCH-015` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.12 |
| `BENCH-018` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.296 |
| `BENCH-019` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.318 |
| `BENCH-020` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.2 |

_(58 more flagged pairs omitted; see JSON export.)_
