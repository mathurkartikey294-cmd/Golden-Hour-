# Delhi Hospitals Public-Source Draft (`T15`)

> **WARNING — Fictional seed untouched:** `data/hospitals.json` (`SIM-H01`..`SIM-H08`) was **NOT modified**. It remains the fictional seed dataset so `T02` validation tests (`backend/tests/test_seed_data.py`) stay green. `data/hospitals_public_draft.json` is a **separate draft** for future promotion after human review.

> **SIMULATED LIVE DATA:** All live capacity/status fields remain unpopulated (`null` / `"UNKNOWN"`) with `simulated: true` and `live_capacity_simulated: true`. Golden Hour does **not** have a live public ER bay, CT uptime, or hospital status feed.

## 1. Summary Counts (`data/hospitals_public_draft.json`)

Retrieved date: **`2026-12-26`** (`source_date: "2026-12-26"`, `updated_at: "2026-12-26T00:00:00Z"`).

| Metric | Count | Notes |
|---|---|---|
| Total real Delhi NCT hospitals | **36** | `DEL-H01` .. `DEL-H36` (unique IDs and names) |
| Sector: `government` | **20** | Central (AIIMS, JPNATC, Safdarjung, RML, LHMC), GNCTD, and MCD (Hindu Rao, Swami Dayanand) |
| Sector: `trust` | **6** | Sir Ganga Ram, Holy Family, Batra, Mata Chanan Devi, Maharaja Agrasen, Sri Balaji Action |
| Sector: `private` | **10** | Apollo, Max Saket, BLK-Max, Manipal Dwarka, Venkateshwar, St. Stephen's\*, Moolchand, Dharamshila Narayana, PSRI, Saroj |
| Coordinates verified (`lat`/`lng`) | **35** | All within Delhi NCT bounds (`28.40..28.90`, `76.80..77.38`) with `coords_source_url` |
| Coordinates `null` (unverified) | **1** | `DEL-H16` (Indira Gandhi Hospital, Dwarka — conflicting/coarse snippets) |
| Capabilities: all 6 verified | **5** | `DEL-H01`, `DEL-H03`, `DEL-H13`, `DEL-H21`, `DEL-H27` |
| Capabilities: partial verified | **31** | Unverified tags explicitly listed in `capabilities_unknown` |
| Capabilities: `null` (none verified) | **0** | Every entry had at least one explicitly cited capability |

\* `DEL-H32` (St. Stephen's Hospital, Tis Hazari) is marked `"private"` strictly to match the returned Wikipedia wording (`"private multi-specialty tertiary care hospital"`). Human reviewers may confirm charitable/mission trust classification when promoting.

### Per-Capability Verification Coverage

| Capability | Verified (`capabilities`) | Unknown (`capabilities_unknown`) |
|---|---|---|
| `trauma` | 33 | 3 (`DEL-H06`, `DEL-H14`, `DEL-H15`) |
| `ct` (`has_ct_static: true`) | 28 | 8 (`DEL-H02`, `DEL-H05`, `DEL-H06`, `DEL-H09`, `DEL-H10`, `DEL-H17`, `DEL-H18`, `DEL-H20`) |
| `neuro` | 26 | 10 |
| `ortho` | 30 | 6 |
| `burns` | 9 | 27 |
| `icu` | 33 | 3 (`DEL-H06`, `DEL-H08`, `DEL-H20`) |

### Geographic Spread (Revenue/Locality District Tags)

| District | Count |
|---|---|
| Central Delhi | 7 |
| West Delhi | 5 |
| South West Delhi | 5 |
| North West Delhi | 4 |
| New Delhi | 3 |
| Shahdara | 3 |
| South Delhi | 3 |
| South East Delhi | 3 |
| East Delhi | 2 |
| North Delhi | 1 |

### Known Coordinate Precision Caveats

- **`DEL-H05` (Lok Nayak Hospital / LNJP):** Wikipedia returned coarse 2-decimal coordinates (`28.63, 77.23`). Confirm exact building gate pin on OpenStreetMap before routing use.
- **`DEL-H04` (RML), `DEL-H07` (GTB), `DEL-H09` (BSA):** Wikipedia returned 3-decimal rounded coordinates.
- **`DEL-H35` (PSRI Hospital):** Midpoint of returned Mapcarta references (`28.5313–28.5315`, `77.2238–77.2242`).
- **`DEL-H16` (Indira Gandhi Hospital, Dwarka):** Left `null` because returned snippets only gave degree-minute rounding or a conflicting range.
- **Close legitimate pairs (< 0.8 km):** `DEL-H01`↔`DEL-H03` (`0.541 km`, AIIMS/Safdarjung across Sri Aurobindo Marg), `DEL-H02`↔`DEL-H03` (`0.424 km`, JPNATC/Safdarjung on Ring Road), `DEL-H07`↔`DEL-H20` (`0.750 km`, GTB/Swami Dayanand in Dilshad Garden).

### Source URL Format Note

Every `source_url` and `coords_source_url` in `data/hospitals_public_draft.json` is stored **verbatim** as returned by the session's `search_web` grounding tool (`https://vertexaisearch.cloud.google.com/grounding-api-redirect/...`). No URLs or Wikipedia slugs were guessed. Each entry also includes `source_domain` and `coords_source_domain` identifying the target site (e.g., `delhi.gov.in`, `en.wikipedia.org`, `mapcarta.com`, `wikidata.org`, official hospital domains). Because grounding redirect links may expire, human reviewers should resolve each redirect to its canonical permalink during promotion.

## 2. Why Live & Designation Fields Stay `null` / `"UNKNOWN"`

| Field | Draft Value | Reason |
|---|---|---|
| `designated` (PM-RAHAT) | `null` | Under PM-RAHAT guidelines ([PIB](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGFSqp6eSjNZxgln8mtE62mF8lTfqivy12kgFsvDY4PmnQYWYTDrcTbNVfu9kNscwmnd0VPfmLYD1452gaQNtcD1so50ru9Msw_0DTYZiYwYOk-4Kqh2V_PKFB_UqfwAu_o8SfyIk7X6anAIzWn_tqY7AXc8Ah5umSCpLaGq8c=) / [NHA](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFLqlCXYUqoN6TXTcWBcdp1kF7BbS5yvBigOzk-fV-Rnh2SH1pMLUdQ2-gncN6LBK3pZR8TXKfJ7q6KMAs1JUk2w7gwv8wuNSzZR9kg1CffiqIGg==)), all eligible AB PM-JAY empanelled hospitals are dynamically designated via NHA TMS 2.0. No static official Delhi PDF list was verified in this session, so designation is never guessed (Rule #13). |
| `free_resus_bays` | `null` | No live public API reports free resuscitation bays. Agents must not invent real bed counts. |
| `ct_available` | `null` | Live CT scanner uptime is never published statically. Documented static CT presence is stored separately in `has_ct_static` (`true` or `null`). |
| `status` | `"UNKNOWN"` | Draft static entries have no live ER response feed. Per Rule #6, silent/unverified hospitals are `UNKNOWN`, never assumed `ACCEPT` or `FULL`. |
| `simulated` / `live_capacity_simulated` | `true` | Any future operational run using these hospitals with synthetic bays/status **must** keep `simulated: true` and display `SIMULATED` in the UI (`docs/DATA_POLICY.md`). |

## 3. Mapping Guide: Draft → Strict `Hospital` Contract (`contracts/schemas.py`)

`data/hospitals_public_draft.json` is **intentionally not drop-in compatible** with `contracts.schemas.Hospital` (`ConfigDict(extra="forbid")`), preventing accidental silent defaults on unverified fields.

To promote a subset of rows in a future PR:

| Draft Field | `Hospital` Field | Promotion Requirement |
|---|---|---|
| `id` | `id: str` | Keep `DEL-Hxx` (do not collide with `SIM-Hxx`). |
| `name` | `name: str` | Copy verbatim after verifying official hospital title. |
| `lat`, `lng` | `lat: float`, `lng: float` | **Required non-null.** Verify exact ambulance/ER gate pin first (resolve `DEL-H16` from `null`, refine `DEL-H05`). |
| `capabilities` | `capabilities: list[str]` | Copy only human-verified capabilities. Re-verify every tag in `capabilities_unknown` before adding; keep unknown absent (fail-safe) rather than guessing. |
| `free_resus_bays` | `free_resus_bays: int >= 0` | **Must come from a live hospital feed OR an explicit simulator initializer** (with `simulated=True` clearly labelled in UI). |
| `ct_available` | `ct_available: bool` | Use live feed or explicit simulation seeded from `has_ct_static` (`false` if unverified/unknown). |
| `designated` | `designated: bool` | Verify active status on AB PM-JAY / NHA TMS 2.0 portal; otherwise default `false` (tie-breaker only, never above capability — Rule #13). |
| `status` | `status: HospitalStatus` | Keep `HospitalStatus.UNKNOWN` until hospital pings back or simulator explicitly sets `ACCEPT`/`DIVERT`. |
| `updated_at` | `updated_at: datetime` | Set to actual snapshot/simulation timestamp (UTC). |
| `simulated` | `simulated: bool` | Keep `true` whenever bay counts, CT uptime, or status are simulated. |
| `source_url` | `source_url: str \| None` | Resolve grounding redirect to permanent canonical URL and re-verify. |
| `source_date` | `source_date: str \| None` | Update to the human verification date (`YYYY-MM-DD`). |
| `sector`, `district`, `coords_source_url`, `coords_source_domain`, `capabilities_unknown`, `has_ct_static`, `live_capacity_simulated`, `live_capacity_note`, `source_domain`, `notes` | *(drop)* | Extra metadata not in `Hospital` (`extra="forbid"`). Keep in this provenance file or a separate metadata table. |

## 4. Verification & Re-check Notes

- No patient identity, Aadhaar numbers, private hospital data, phone numbers, or fake addresses are included.
- `data/hospitals.json` (`T02`), `data/ambulances.json`, `data/first_aid.json`, and `data/scenarios/` are untouched.
