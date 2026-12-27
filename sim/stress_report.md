# T17 Multi-Crash Stress Test Report

> **SIMULATED LIVE DATA DISCLAIMER:** Hospital coordinates and static capabilities come from verified public records (`data/hospitals_public_draft.json`, 36 Delhi NCT hospitals). **All live `free_resus_bays`, `ct_available` overrides, `ACCEPT`/`DIVERT`/`UNKNOWN` statuses, ambulance locations/availability, road jams, and incident casualties are SIMULATED** (`seed=42`). `PM-RAHAT` `designated` is set to `false` on every hospital because the public draft marks it `null`. Objective weights (`RED=10`, `YELLOW=3`, `GREEN=1`), `queue_penalty_min=20`, `unknown_hospital_penalty_min=25`, and `als_max_extra_wait_min=8` are configurable heuristics — NOT medically validated.

## 1. Scenario Setup

- **Command:** `.\.venv\Scripts\python.exe -m sim.stress_test`
- **Seed / Base UTC:** `seed=42`, `2026-12-27T09:00:00+00:00`
- **Hospitals:** 36 real Delhi NCT hospitals (36 coords verified, `69` total **SIMULATED** free resus bays, `26` CT available after overrides, `9` burns-capable, `26` neuro-capable, `designated=False` on all 36)
- **Crashes:** 3 simultaneous incidents totaling **50 victims** (`47` non-`BLACK`, `3` paramedic `BLACK`), triaged deterministically through `backend/app/core/triage.py`
- **Fleet:** 15 simulated ambulances (7 `ALS`, 8 `BLS`) with staggered `available_at` (0–10 min)
- **Dead OSRM Endpoint:** `http://127.0.0.1:1` (`timeout_sec=0.1`)

### Crashes

| ID | Corridor | Coords | Victims | RED (Unstable) | YELLOW | GREEN | BLACK | Head Injury | Burn |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `MCI-A` | Mukarba Chowk / NH-44 (North Delhi) | `28.7383, 77.1573` | 18 | 7 (3) | 6 | 4 | 1 | 5 | 3 |
| `MCI-B` | ITO / Ring Road (Central Delhi) | `28.6279, 77.2410` | 17 | 6 (3) | 6 | 4 | 1 | 6 | 2 |
| `MCI-C` | AIIMS / Dhaula Kuan corridor (South Delhi) | `28.5820, 77.1850` | 15 | 5 (2) | 5 | 4 | 1 | 4 | 2 |

### Simulated Live Overrides & Road Jams

- **Silent `UNKNOWN` (6):** `DEL-H18`, `DEL-H09`, `DEL-H32`, `DEL-H07`, `DEL-H33`, `DEL-H24`
- **`DIVERT` overrides (2):** `DEL-H19`, `DEL-H01` (advisory for `UNSTABLE`)
- **`CT_DOWN` overrides (2):** `DEL-H13`, `DEL-H36` (affects only CT-requiring victims)
- **`NO_BAY` override (1):** `DEL-H03` (`free_resus_bays=0`)
- **Road-jam overrides (`road_jam_extra_min`):** `('MCI-A', 'DEL-H25')`: +12m, `('MCI-A', 'DEL-H12')`: +14m, `('MCI-B', 'DEL-H21')`: +15m, `('MCI-B', 'DEL-H04')`: +10m, `('MCI-C', 'DEL-H01')`: +11m, `('MCI-C', 'DEL-H28')`: +13m, `AMB-01`: +9m, `AMB-06`: +7m

### Ambulance Fleet (SIMULATED)

| ID | Type | Zone | Coords | `available_at` offset |
|---|---|---|---|---:|
| `AMB-01` | `ALS` | Rohini Sec-16 (North) | `28.7490, 77.1410` | +0 min |
| `AMB-02` | `BLS` | Model Town (North) | `28.7180, 77.1850` | +0 min |
| `AMB-03` | `ALS` | Pitampura (NW) | `28.6950, 77.1250` | +4 min |
| `AMB-04` | `BLS` | Burari (North) | `28.7580, 77.2000` | +6 min |
| `AMB-05` | `BLS` | Civil Lines (North-Central) | `28.6780, 77.2220` | +2 min |
| `AMB-06` | `ALS` | ITO / IP Estate (Central) | `28.6340, 77.2450` | +0 min |
| `AMB-07` | `BLS` | Connaught Place (Central) | `28.6420, 77.2020` | +0 min |
| `AMB-08` | `ALS` | Karol Bagh (Central-West) | `28.6510, 77.1750` | +5 min |
| `AMB-09` | `BLS` | Mayur Vihar (East) | `28.6180, 77.2920` | +8 min |
| `AMB-10` | `BLS` | Dilshad Garden (NE) | `28.6790, 77.3020` | +10 min |
| `AMB-11` | `ALS` | Dhaula Kuan (SW-South) | `28.5790, 77.1710` | +0 min |
| `AMB-12` | `BLS` | AIIMS / South Ext (South) | `28.5670, 77.2110` | +0 min |
| `AMB-13` | `ALS` | Saket (South) | `28.5370, 77.2180` | +3 min |
| `AMB-14` | `BLS` | Dwarka Sec-6 (SW) | `28.5910, 77.0810` | +7 min |
| `AMB-15` | `ALS` | Okhla (SE) | `28.5560, 77.2690` | +9 min |

## 2. Aggregate Results Across Modes

| Mode | Limit | Router | Assigned / Exp | Avg ETA (m) | Worst ETA (m) | Weighted Obj | Wall (ms) | Status (crashes) | CP-SAT Calls | Max Trip | Two-Tier | Overlaps | Bay Ovf (global) | OSRM FB |
|---|---:|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|
| `normal_5s_independent` | `5s` | `haversine+jams` | 47/47 | 40.61 | 77.66 | 7914.98 | 20502.8 | FALLBACK:3 | 3 (UNKNOWN:3) | 3 | 5 | 22 | 16 | 0/261 |
| `normal_5s_sequential` | `5s` | `haversine+jams` | 47/47 | 85.87 | 147.47 | 18183.33 | 22134.7 | FALLBACK:3 | 3 (UNKNOWN:3) | 3 | 3 | 0 | 0 | 0/261 |
| `tight_005s_independent` | `0.05s` | `haversine+jams` | 47/47 | 40.61 | 77.66 | 7914.98 | 13679.5 | FALLBACK:3 | 3 (UNKNOWN:3) | 3 | 5 | 22 | 16 | 0/261 |
| `tight_005s_sequential` | `0.05s` | `haversine+jams` | 47/47 | 85.87 | 147.47 | 18183.33 | 13298.0 | FALLBACK:3 | 3 (UNKNOWN:3) | 3 | 3 | 0 | 0 | 0/261 |
| `forced_fallback_probe` | `0.05s` | `haversine+jams` | 47/47 | 85.87 | 147.47 | 18183.33 | 9597.2 | FALLBACK:3 | 3 (UNKNOWN:3) | 3 | 3 | 0 | 0 | 0/261 |
| `dead_osrm_fallback` | `5s` | `osrm(http://127.0.0.1:1)` | 47/47 | 85.87 | 147.47 | 18183.33 | 66076.6 | FALLBACK:3 | 3 (UNKNOWN:3) | 3 | 3 | 0 | 0 | 261/261 |

## 3. Invariant Verification Matrix

| Mode | Unassigned | Dup | BLACK Asgn | Invalid Ref | DIVERT (Unst / St-Viol) | ALS Viol (on BLS) | UNKN (`call` missing) | Cap Mismatch (non-2T / tot) | CT_DOWN Viol |
|---|---:|---:|---:|---:|---|---:|---|---:|---:|
| `normal_5s_independent` | 0 | 0 | 0 | 0 | 0 (0 / 0) | 0 (7/18) | 0 (0) | 0 / 5 | 0 |
| `normal_5s_sequential` | 0 | 0 | 0 | 0 | 2 (2 / 0) | 0 (7/18) | 0 (0) | 0 / 3 | 0 |
| `tight_005s_independent` | 0 | 0 | 0 | 0 | 0 (0 / 0) | 0 (7/18) | 0 (0) | 0 / 5 | 0 |
| `tight_005s_sequential` | 0 | 0 | 0 | 0 | 2 (2 / 0) | 0 (7/18) | 0 (0) | 0 / 3 | 0 |
| `forced_fallback_probe` | 0 | 0 | 0 | 0 | 2 (2 / 0) | 0 (7/18) | 0 (0) | 0 / 3 | 0 |
| `dead_osrm_fallback` | 0 | 0 | 0 | 0 | 2 (2 / 0) | 0 (7/18) | 0 (0) | 0 / 3 | 0 |

## 4. Per-Crash Breakdown

### `normal_5s_independent` (`time_limit_sec=5`, `haversine+jams`)

| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|
| `MCI-A` | 17/17 | 51.56 | 77.66 | 3736.17 | 7918.6 | 2773.0 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-B` | 16/16 | 34.44 | 49.52 | 2315.60 | 6679.5 | 2004.5 | `FALLBACK` | 1 (UNKNOWN:1) | 3 | 4 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-C` | 14/14 | 34.35 | 49.78 | 1863.21 | 5887.2 | 1691.8 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 1 | 0/0 | 0 | 0/87 | 4 |

### `normal_5s_sequential` (`time_limit_sec=5`, `haversine+jams`)

| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|
| `MCI-A` | 17/17 | 51.56 | 77.66 | 3736.17 | 8022.2 | 2810.7 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-B` | 16/16 | 85.15 | 109.54 | 6146.74 | 8921.1 | 3823.0 | `FALLBACK` | 1 (UNKNOWN:1) | 3 | 4 | 0 | 1/0 | 0 | 0/87 | 4 |
| `MCI-C` | 14/14 | 128.34 | 147.47 | 8300.42 | 5181.3 | 1663.4 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 1 | 1 | 1/0 | 0 | 0/87 | 4 |

### `tight_005s_independent` (`time_limit_sec=0.05`, `haversine+jams`)

| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|
| `MCI-A` | 17/17 | 51.56 | 77.66 | 3736.17 | 5360.5 | 5070.5 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-B` | 16/16 | 34.44 | 49.52 | 2315.60 | 3899.5 | 3413.8 | `FALLBACK` | 1 (UNKNOWN:1) | 3 | 4 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-C` | 14/14 | 34.35 | 49.78 | 1863.21 | 4216.5 | 3918.2 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 1 | 0/0 | 0 | 0/87 | 4 |

### `tight_005s_sequential` (`time_limit_sec=0.05`, `haversine+jams`)

| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|
| `MCI-A` | 17/17 | 51.56 | 77.66 | 3736.17 | 4246.8 | 3909.8 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-B` | 16/16 | 85.15 | 109.54 | 6146.74 | 5446.6 | 4682.9 | `FALLBACK` | 1 (UNKNOWN:1) | 3 | 4 | 0 | 1/0 | 0 | 0/87 | 4 |
| `MCI-C` | 14/14 | 128.34 | 147.47 | 8300.42 | 3588.8 | 3341.5 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 1 | 1 | 1/0 | 0 | 0/87 | 4 |

### `forced_fallback_probe` (`time_limit_sec=0.05`, `haversine+jams`)

| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|
| `MCI-A` | 17/17 | 51.56 | 77.66 | 3736.17 | 3594.5 | 3590.9 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 2 | 0/0 | 0 | 0/87 | 4 |
| `MCI-B` | 16/16 | 85.15 | 109.54 | 6146.74 | 3269.4 | 3261.2 | `FALLBACK` | 1 (UNKNOWN:1) | 3 | 4 | 0 | 1/0 | 0 | 0/87 | 4 |
| `MCI-C` | 14/14 | 128.34 | 147.47 | 8300.42 | 2723.2 | 2720.2 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 1 | 1 | 1/0 | 0 | 0/87 | 4 |

### `dead_osrm_fallback` (`time_limit_sec=5`, `osrm(http://127.0.0.1:1)`)

| Crash | Assigned | Avg (m) | Worst (m) | Obj | Runtime (ms) | Build+OH (ms) | Status | Calls (statuses) | Max Trip | Multi-Trip | 2-Tier | DIVERT (U/S) | UNKN | Route FB | Jam Calls |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|---:|---:|---:|
| `MCI-A` | 17/17 | 51.56 | 77.66 | 3736.17 | 20999.5 | 6114.0 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 3 | 2 | 0/0 | 0 | 87/87 | 4 |
| `MCI-B` | 16/16 | 85.15 | 109.54 | 6146.74 | 19719.8 | 5316.9 | `FALLBACK` | 1 (UNKNOWN:1) | 3 | 4 | 0 | 1/0 | 0 | 87/87 | 4 |
| `MCI-C` | 14/14 | 128.34 | 147.47 | 8300.42 | 25209.1 | 9882.8 | `FALLBACK` | 1 (UNKNOWN:1) | 2 | 1 | 1 | 1/0 | 0 | 87/87 | 4 |

### Extended Single-Crash CP-SAT Probe (`MCI-A`, `time_limit_sec=20`)

- **Non-`BLACK` victims:** `17`, **`_max_free_trips(17, 15)`:** `17`
- **Solver status:** `FALLBACK` (`cp_sat_calls=1`, `UNKNOWN:1`)
- **Runtime:** total `33450.5` ms (CP-SAT solve `21189.2` ms, Python model build + overhead `12253.2` ms)
- **Plan metrics vs 5.0s greedy fallback:** avg ETA `51.56` min, worst `77.66` min, weighted obj `3736.17`, unassigned `0`, two-tier `2`

## 5. Findings, Failures, Trade-Offs & Scalability Recommendations

- **`optimizer.py` modified?** NO — `optimize_incident` already enforces `max_time_in_seconds=time_limit_sec` and falls back to `_greedy_fallback` when CP-SAT returns `INFEASIBLE` or `UNKNOWN`.
- **HEADLINE BOTTLENECK — CP-SAT timed out with `UNKNOWN` -> `FALLBACK` on ALL 3 crashes even at `5.0s`:** Both `normal_5s_independent` (`FALLBACK:3`, wall `20502.8` ms) and `normal_5s_sequential` (`FALLBACK:3`, wall `22134.7` ms) fell back to deterministic `_greedy_fallback` with zero invariant violations (`47/47` assigned). Python model construction + overhead alone consumed `11934.1` ms across the 3 crashes (`~1.4–2.1s`/crash), explaining why `tight_005s_sequential` took `13298.0` ms despite a `0.05s` solve cap. Raising `MCI-A` to `time_limit_sec=20` yielded `FALLBACK` (total `33450.5` ms, CP-SAT `21189.2` ms, build+overhead `12253.2` ms, obj `3736.17` vs 5.0s fallback `3736.17`).
- **Independent vs Sequential Contention & Starvation Trade-off:** `normal_5s_independent` leaves `22` cross-crash ambulance time-window overlaps and `16` global bay-overflow victims (optimistic avg ETA `40.61` min, obj `7914.98`). `normal_5s_sequential` eliminates ambulance double-booking (`0` overlaps) and bay overflow (`0`), **at the cost of starving the last crash**: `MCI-C` avg ETA jumps from `34.35` min to `128.34` min (worst `147.47` min) because `MCI-A` and `MCI-B` consume all 15 ambulances first. Joint multi-incident dispatch (or reserved per-corridor fleet slices) is required for simultaneous MCIs.
- **Cross-Incident Head-Injury Queue Blind Spot:** `optimize_incident` accepts single-incident assignments only and `Hospital` carries no cross-incident `head_injury` queue field. `normal_5s_independent` hid `3` overlapping head-injury arrivals across crashes; `normal_5s_sequential` happened to hit `0` only because bay depletion spread later arrivals away from saturated hospitals (the blind spot still exists in the API contract).
- **Shared Wall-Clock Timeout Gap:** `optimize_incident` passes the full `time_limit_sec` independently to Pass 1 AND each ALS follow-up promotion pass (`up to len(free_victims)` iterations). When Pass 1 returned `UNKNOWN`, only 1 call executed (`3` total calls); if Pass 1 instead returns `FEASIBLE` right at the limit, worst-case runtime could scale up to `(1 + len(free_victims)) × time_limit_sec`.
- **Tight Timeout (`0.05s`) & Forced `UNKNOWN` Probe:** `tight_005s_independent` (`FALLBACK:3`, wall `13679.5` ms, obj `7914.98`), `tight_005s_sequential` (`FALLBACK:3`, wall `13298.0` ms, obj `18183.33`), and `forced_fallback_probe` (`FALLBACK:3`, wall `9597.2` ms, obj `18183.33`) all produced identical valid `_greedy_fallback` plans (`unassigned=0`, `black_assigned=0`, `duplicate_victims=0`, `als_rule_violations=0`).
- **Dead OSRM Fallback (`dead_osrm_fallback`):** Pointing `OsrmRouter` at `http://127.0.0.1:1` (`timeout_sec=0.1`) caused `261/261` route lookups to fall back cleanly to `HaversineRouter` (`used_fallback=True`, `0` zero-distance skips), zero crashes, total routing latency `29000.9` ms (~`111.1` ms/call), matching `normal_5s_sequential` objective (`18183.33` vs `18183.33`).
- **`_max_free_trips` Scaling Cliff:** In `optimizer.py`, `if n_free * n_ambulances <= 400: max_trips = n_free`. With 17 free victims and 15 ambulances (`255 <= 400`), CP-SAT allocates `17 × 15 × 17 = 4,335` trip-assignment booleans per crash even though only 2–3 trips per ambulance are physically needed. Tightening this cap (`min(n_free, max(4, ceil(n_free / n_amb) + 2))`) is the highest-leverage speedup for both model build time and presolve.
- **Silent `UNKNOWN` Assignment Note:** All 6 silent `UNKNOWN` hospitals had `0` assignments in this run because `69` simulated free bays across 30 `ACCEPT`/override hospitals absorbed all 47 victims without needing `UNKNOWN` hospitals (`call_hospital_missing=0`). Running a tighter-capacity surge (`<30` total free bays) would directly exercise the `UNKNOWN` `call_hospital=True` path in the stress suite.
- **Recommended Next Steps for Production Scale:** (1) Tighten `_max_free_trips` and skip unreachable `(victim, amb, k)` pairs to shrink model build time from `~1.7s` down to `<0.2s` so CP-SAT solves within `5.0s`. (2) Add a shared monotonic wall-clock deadline across Pass 1 + ALS promotion passes in `optimize_incident`. (3) Warm-start CP-SAT with `_greedy_fallback` hints so even a `1–5s` solve returns a strong `FEASIBLE` incumbent instead of `UNKNOWN`. (4) Support joint multi-incident dispatch (or reserved fleet quotas + cross-incident `head_injury` queue carryover) so `MCI-C` isn't starved by `MCI-A`/`MCI-B`. (5) Add a short failure circuit-breaker for dead OSRM hosts so blackholed endpoints do not incur `261 × timeout_sec` per dispatch wave. (6) Verify the remaining 31 partial-capability draft Delhi hospitals before exiting draft mode.

### Cross-Crash Contention Snapshot (Normal `5.0s`)

- **`normal_5s_independent`:** ambulance time-window overlaps = `22`, global bay overflow victims = `16`, cross-crash hidden head-injury queue victims = `3`, overloaded hospitals = `DEL-H02` (5/3 bays), `DEL-H05` (2/1 bays), `DEL-H06` (2/1 bays), `DEL-H08` (2/1 bays), `DEL-H13` (9/3 bays), `DEL-H21` (6/3 bays), `DEL-H29` (3/1 bays)
- **`normal_5s_sequential`:** ambulance time-window overlaps = `0`, global bay overflow victims = `0`, cross-crash hidden head-injury queue victims = `0`, overloaded hospitals = none
