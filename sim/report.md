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
| `naive_nearest` | 100 | 5406.36 | 5447.26 | 149.98 | 151.64 | 269.37 | 271.37 | 753.27 | 1.740/3.671/16.882 | 0 | 0/32 | 101 | 62 | 9 | 10 |
| `greedy` | 100 | 1997.01 | 2026.81 | 71.46 | 72.36 | 110.00 | 111.15 | 299.92 | 1.725/3.996/10.351 | 0 | 0/19 | 26 | 0 | 0 | 5 |
| `cp_sat_optimal` | 100 | 2051.35 | 2085.45 | 71.07 | 71.99 | 110.33 | 111.43 | 329.84 | 2454.109/5146.339/5367.513 | 0 | 14/31 | 28 | 0 | 0 | 8 |

## Stale / `UNKNOWN` Hospital Subset (Planned vs Realized)

| Solver | N | Planned Obj | Realized Obj | Plan Avg (min) | Real Avg (min) | Plan Worst Avg (min) | Real Worst Avg (min) | Max Worst (Real) | RT Mean/P95/Max (ms) | Unassigned | Plan/Real Cap Miss | Call Hosp | Divert Viol | ALS Miss | Max Trip |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|---:|---:|---:|
| `naive_nearest` | 90 | 5462.46 | 5507.90 | 147.92 | 149.76 | 266.18 | 268.40 | 753.27 | 1.805/3.803/16.882 | 0 | 0/32 | 101 | 53 | 8 | 10 |
| `greedy` | 90 | 2039.35 | 2072.46 | 71.25 | 72.24 | 110.50 | 111.78 | 299.92 | 1.669/3.697/10.151 | 0 | 0/19 | 26 | 0 | 0 | 5 |
| `cp_sat_optimal` | 90 | 2108.98 | 2146.86 | 71.11 | 72.13 | 111.59 | 112.81 | 329.84 | 2539.978/5158.157/5367.513 | 0 | 11/28 | 28 | 0 | 0 | 8 |

## Explicit Worse Cases (`cp_sat_optimal` vs baselines)

- Flagged `(scenario, baseline)` pairs: **200** across **100** unique scenarios.
- Breakdown by reason: `planned_unweighted_avg_worse`: 12, `planned_worst_victim_worse`: 13, `runtime_slower`: 200, `stale_realized_worse`: 37

Sample flagged cases (showing up to 12, time/stale regressions first):

| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |
|---|---|---|---|---|
| `BENCH-001` | `cp_sat_optimal` vs `greedy` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-400.13, realized_unweighted_avg_delta_min=-3.96, realized_worst_victim_delta_min=+0, runtime_delta_ms=+5077.16 |
| `BENCH-001` | `cp_sat_optimal` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-9772.47, realized_unweighted_avg_delta_min=-149.4, realized_worst_victim_delta_min=-325.28, runtime_delta_ms=+5077.25 |
| `BENCH-002` | `cp_sat_optimal` vs `greedy` | healthy UNK | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+6.47, planned_worst_victim_delta_min=+48.96, realized_objective_delta=+247.14, realized_unweighted_avg_delta_min=+6.47, realized_worst_victim_delta_min=+48.96, runtime_delta_ms=+5260.92 |
| `BENCH-005` | `cp_sat_optimal` vs `greedy` | no | planned_worst_victim_worse, runtime_slower | planned_worst_victim_delta_min=+5.2, runtime_delta_ms=+184.818 |
| `BENCH-010` | `cp_sat_optimal` vs `greedy` | yes | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+2.76, realized_objective_delta=+198.91, realized_unweighted_avg_delta_min=-3.17, realized_worst_victim_delta_min=-12, runtime_delta_ms=+5122.57 |
| `BENCH-012` | `cp_sat_optimal` vs `greedy` | healthy UNK | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+8.54, realized_objective_delta=+0, realized_unweighted_avg_delta_min=+0, realized_worst_victim_delta_min=+8.54, runtime_delta_ms=+134.965 |
| `BENCH-015` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-438.92, realized_unweighted_avg_delta_min=-17.79, realized_worst_victim_delta_min=-54.43, runtime_delta_ms=+5085.87 |
| `BENCH-015` | `cp_sat_optimal` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-8496.84, realized_unweighted_avg_delta_min=-97.03, realized_worst_victim_delta_min=-199.06, runtime_delta_ms=+5085.99 |
| `BENCH-017` | `cp_sat_optimal` vs `greedy` | yes | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+15.24, planned_worst_victim_delta_min=+61.14, realized_objective_delta=+1487.99, realized_unweighted_avg_delta_min=+15.24, realized_worst_victim_delta_min=+61.14, runtime_delta_ms=+5065.76 |
| `BENCH-018` | `cp_sat_optimal` vs `greedy` | yes | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+59.45, planned_worst_victim_delta_min=+151.3, realized_objective_delta=+1793.15, realized_unweighted_avg_delta_min=+59.45, realized_worst_victim_delta_min=+151.3, runtime_delta_ms=+5121.3 |
| `BENCH-021` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_objective_delta=+406.93, realized_unweighted_avg_delta_min=-4.66, realized_worst_victim_delta_min=-7.53, runtime_delta_ms=+5071.55 |
| `BENCH-025` | `cp_sat_optimal` vs `greedy` | yes | planned_unweighted_avg_worse, planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+60.01, planned_worst_victim_delta_min=+120.08, realized_objective_delta=+4717.65, realized_unweighted_avg_delta_min=+60.01, realized_worst_victim_delta_min=+120.08, runtime_delta_ms=+5101.59 |

_(188 more flagged pairs omitted; see JSON export.)_

## Baseline Comparison Worse Cases (`greedy` vs `naive_nearest`)

- Flagged `(scenario, baseline)` pairs: **66** across **66** unique scenarios.
- Breakdown by reason: `planned_unweighted_avg_worse`: 1, `runtime_slower`: 65, `stale_realized_worse`: 1

Sample flagged cases (showing up to 12, time/stale regressions first):

| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |
|---|---|---|---|---|
| `BENCH-031` | `greedy` vs `naive_nearest` | yes | planned_unweighted_avg_worse, stale_realized_worse | planned_unweighted_avg_delta_min=+8.19, realized_objective_delta=-19.52, realized_unweighted_avg_delta_min=+8.19, realized_worst_victim_delta_min=-10.44 |
| `BENCH-001` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower | runtime_delta_ms=+0.09 |
| `BENCH-002` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower | runtime_delta_ms=+3.273 |
| `BENCH-003` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+2.4 |
| `BENCH-004` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.179 |
| `BENCH-005` | `greedy` vs `naive_nearest` | no | runtime_slower | runtime_delta_ms=+0.226 |
| `BENCH-007` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.563 |
| `BENCH-008` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.159 |
| `BENCH-009` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.555 |
| `BENCH-011` | `greedy` vs `naive_nearest` | no | runtime_slower | runtime_delta_ms=+0.155 |
| `BENCH-013` | `greedy` vs `naive_nearest` | no | runtime_slower | runtime_delta_ms=+0.177 |
| `BENCH-015` | `greedy` vs `naive_nearest` | yes | runtime_slower | runtime_delta_ms=+0.123 |

_(54 more flagged pairs omitted; see JSON export.)_
