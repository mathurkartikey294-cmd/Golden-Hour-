# Golden Hour — T06 Benchmark Report (SIMULATED)

> **SIMULATED DATA** — All hospitals, ambulances, capacities, and scenarios are synthetic.
> Objective weights (RED=10, YELLOW=3, GREEN=1), queue penalty (20 min), UNKNOWN penalty (25 min),
> and ALS extra-wait threshold (8 min) are configurable heuristics, **not medically validated**.

With a proven optimal solve, CP-SAT cannot lose on its own weighted objective against the
planning snapshot. Unweighted average time, worst single-victim time, solver runtime, and
realized outcomes under stale or `UNKNOWN` hospital data **can** be worse and are reported
explicitly below without cherry-picking.

- **Seed:** `42` | **Scenarios:** `100` | **Stale / UNKNOWN:** `90` (stale mismatches: `50`, planning `UNKNOWN`: `79`, healthy `UNKNOWN` traps: `14`)
- **Config:** `queue_penalty_min=20`, `loading_time_min=3`, `unknown_hospital_penalty_min=25`, `als_max_extra_wait_min=8`, `stabilize_transfer_penalty_min=4`, `weights=(10/3/1)`
- **Columns:** `True Miss` = non-two-tier capability mismatch; `2-Tier Stab` = intentional ADR-011 `UNSTABLE` stabilization ER stop (trauma-capable); `OPT/FEAS/FB` = proven `OPTIMAL` / hit time limit (`FEASIBLE`) / `greedy fallback`.
- **Queue-order nuance:** CP-SAT allocates resus bays and head-injury CT slots in triage-priority order (`RED` > `YELLOW` > `GREEN`), while `evaluate_assignments` simulates queues in arrival order; scenarios where CP-SAT beats `greedy` internally can therefore still differ slightly under arrival-order evaluation.

## All Scenarios

| Solver | N | Planned Obj | Realized Obj | Plan Avg (min) | Real Avg (min) | Plan Worst Avg (min) | Real Worst Avg (min) | Max Worst (Real) | RT Mean/P95/Max (ms) | Unassigned | Plan/Real True Miss | Plan/Real 2-Tier Stab | Call Hosp | Divert Viol | ALS Miss | Max Trip | OPT/FEAS/FB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|---:|---:|---:|---:|---|
| `naive_nearest` | 100 | 5406.36 | 5448.86 | 149.98 | 151.64 | 269.37 | 271.37 | 753.27 | 1.313/2.613/3.044 | 0 | 0/28 | 0/4 | 101 | 62 | 9 | 10 | n/a |
| `greedy` | 100 | 1977.43 | 2008.63 | 71.01 | 71.91 | 109.55 | 110.58 | 299.48 | 1.481/2.720/5.043 | 0 | 0/14 | 14/18 | 25 | 0 | 0 | 5 | n/a |
| `cp_sat_optimal` | 100 | 1922.27 | 1954.72 | 68.68 | 69.60 | 104.93 | 105.97 | 294.43 | 2251.616/5135.426/10159.446 | 0 | 0/15 | 14/17 | 29 | 0 | 0 | 5 | 66/34/0 |

## Stale / `UNKNOWN` Hospital Subset (Planned vs Realized)

| Solver | N | Planned Obj | Realized Obj | Plan Avg (min) | Real Avg (min) | Plan Worst Avg (min) | Real Worst Avg (min) | Max Worst (Real) | RT Mean/P95/Max (ms) | Unassigned | Plan/Real True Miss | Plan/Real 2-Tier Stab | Call Hosp | Divert Viol | ALS Miss | Max Trip | OPT/FEAS/FB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|---:|---:|---:|---:|---|
| `naive_nearest` | 90 | 5462.46 | 5509.68 | 147.92 | 149.76 | 266.18 | 268.40 | 753.27 | 1.323/2.618/3.044 | 0 | 0/28 | 0/4 | 101 | 53 | 8 | 10 | n/a |
| `greedy` | 90 | 2023.14 | 2057.80 | 70.95 | 71.95 | 110.29 | 111.44 | 299.48 | 1.507/2.791/5.043 | 0 | 0/14 | 12/16 | 25 | 0 | 0 | 5 | n/a |
| `cp_sat_optimal` | 90 | 1964.48 | 2000.54 | 68.45 | 69.47 | 105.38 | 106.53 | 294.43 | 2362.171/5145.080/10159.446 | 0 | 0/15 | 11/14 | 29 | 0 | 0 | 5 | 58/32/0 |

## Explicit Worse Cases (`cp_sat_optimal` vs baselines)

- Flagged `(scenario, baseline)` pairs: **200** across **100** unique scenarios.
- Breakdown by reason: `planned_objective_worse`: 2, `planned_unweighted_avg_worse`: 2, `planned_worst_victim_worse`: 9, `runtime_slower`: 200, `stale_realized_worse`: 25

Sample flagged cases (showing up to 12, time/stale regressions first):

| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |
|---|---|---|---|---|
| `BENCH-001` | `cp_sat_optimal` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-9732.47, realized_unweighted_avg_delta_min=-149.4, realized_worst_victim_delta_min=-332.28, runtime_delta_ms=+5118.68 |
| `BENCH-005` | `cp_sat_optimal` vs `greedy` | no | planned_worst_victim_worse, runtime_slower | planned_worst_victim_delta_min=+10.59, runtime_delta_ms=+166.22 |
| `BENCH-015` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-556.66, realized_unweighted_avg_delta_min=-15.56, realized_worst_victim_delta_min=-50.31, runtime_delta_ms=+5151.66 |
| `BENCH-015` | `cp_sat_optimal` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-8614.58, realized_unweighted_avg_delta_min=-94.8, realized_worst_victim_delta_min=-194.94, runtime_delta_ms=+5152.22 |
| `BENCH-017` | `cp_sat_optimal` vs `greedy` | yes | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+1.29, realized_objective_delta=-32.61, realized_unweighted_avg_delta_min=-0.38, realized_worst_victim_delta_min=+1.29, runtime_delta_ms=+5089.67 |
| `BENCH-018` | `cp_sat_optimal` vs `greedy` | yes | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+14.32, realized_objective_delta=-6.32, realized_unweighted_avg_delta_min=-0.64, realized_worst_victim_delta_min=+14.32, runtime_delta_ms=+5132.55 |
| `BENCH-021` | `cp_sat_optimal` vs `greedy` | yes | planned_objective_worse, runtime_slower, stale_realized_worse | planned_objective_delta=+110.7, realized_objective_delta=+110.7, realized_unweighted_avg_delta_min=-9.44, realized_worst_victim_delta_min=-12.6, runtime_delta_ms=+5091.65 |
| `BENCH-025` | `cp_sat_optimal` vs `greedy` | yes | planned_worst_victim_worse, runtime_slower, stale_realized_worse | planned_worst_victim_delta_min=+1.52, realized_objective_delta=-126.12, realized_unweighted_avg_delta_min=-1.72, realized_worst_victim_delta_min=+1.52, runtime_delta_ms=+5117.89 |
| `BENCH-026` | `cp_sat_optimal` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-2547.35, realized_unweighted_avg_delta_min=-62.55, realized_worst_victim_delta_min=-113.47, runtime_delta_ms=+352.015 |
| `BENCH-029` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-73.03, realized_unweighted_avg_delta_min=-9.86, realized_worst_victim_delta_min=-36.26, runtime_delta_ms=+5087.37 |
| `BENCH-031` | `cp_sat_optimal` vs `naive_nearest` | yes | planned_unweighted_avg_worse, runtime_slower, stale_realized_worse | planned_unweighted_avg_delta_min=+8.19, realized_objective_delta=-19.52, realized_unweighted_avg_delta_min=+8.19, realized_worst_victim_delta_min=-10.44, runtime_delta_ms=+94.672 |
| `BENCH-043` | `cp_sat_optimal` vs `greedy` | yes | runtime_slower, stale_realized_worse | realized_objective_delta=+51.2, realized_unweighted_avg_delta_min=-4.81, realized_worst_victim_delta_min=-16.87, runtime_delta_ms=+1622.96 |

_(188 more flagged pairs omitted; see JSON export.)_

## Baseline Comparison Worse Cases (`greedy` vs `naive_nearest`)

- Flagged `(scenario, baseline)` pairs: **79** across **79** unique scenarios.
- Breakdown by reason: `planned_unweighted_avg_worse`: 1, `runtime_slower`: 77, `stale_realized_worse`: 11

Sample flagged cases (showing up to 12, time/stale regressions first):

| Scenario | Candidate vs Baseline | Stale/UNK | Reasons | Deltas |
|---|---|---|---|---|
| `BENCH-001` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-9726.82, realized_unweighted_avg_delta_min=-148.6, realized_worst_victim_delta_min=-327.4, runtime_delta_ms=+1.899 |
| `BENCH-010` | `greedy` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-3811.39, realized_unweighted_avg_delta_min=-65.39, realized_worst_victim_delta_min=-115.77, runtime_delta_ms=+0.394 |
| `BENCH-026` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-2547.35, realized_unweighted_avg_delta_min=-62.55, realized_worst_victim_delta_min=-113.47, runtime_delta_ms=+0.24 |
| `BENCH-027` | `greedy` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-5864.31, realized_unweighted_avg_delta_min=-141.14, realized_worst_victim_delta_min=-328.43, runtime_delta_ms=+0.051 |
| `BENCH-031` | `greedy` vs `naive_nearest` | yes | planned_unweighted_avg_worse, stale_realized_worse | planned_unweighted_avg_delta_min=+8.19, realized_objective_delta=-19.52, realized_unweighted_avg_delta_min=+8.19, realized_worst_victim_delta_min=-10.44 |
| `BENCH-046` | `greedy` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-6190.96, realized_unweighted_avg_delta_min=-136.53, realized_worst_victim_delta_min=-280.51, runtime_delta_ms=+0.317 |
| `BENCH-048` | `greedy` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-7239.26, realized_unweighted_avg_delta_min=-106.43, realized_worst_victim_delta_min=-225.66, runtime_delta_ms=+0.348 |
| `BENCH-054` | `greedy` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-6122.05, realized_unweighted_avg_delta_min=-135.46, realized_worst_victim_delta_min=-266.41, runtime_delta_ms=+0.116 |
| `BENCH-056` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+2, realized_objective_delta=-1240.09, realized_unweighted_avg_delta_min=-46.67, realized_worst_victim_delta_min=-75.59, runtime_delta_ms=+0.227 |
| `BENCH-081` | `greedy` vs `naive_nearest` | yes | runtime_slower, stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-2042.23, realized_unweighted_avg_delta_min=-77.87, realized_worst_victim_delta_min=-147.51, runtime_delta_ms=+0.415 |
| `BENCH-091` | `greedy` vs `naive_nearest` | yes | stale_realized_worse | realized_capability_mismatch_delta=+1, realized_objective_delta=-9079.67, realized_unweighted_avg_delta_min=-102.08, realized_worst_victim_delta_min=-210.23 |
| `BENCH-002` | `greedy` vs `naive_nearest` | healthy UNK | runtime_slower | runtime_delta_ms=+1.166 |

_(67 more flagged pairs omitted; see JSON export.)_
