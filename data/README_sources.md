# Delhi Hospitals Public-Source Draft (`T15`)

> **WARNING — Fictional seed untouched:** `data/hospitals.json` (`SIM-H01`..`SIM-H08`) was **NOT modified**. It remains the fictional seed dataset so `T02` validation tests (`backend/tests/test_seed_data.py`) stay green. `data/hospitals_public_draft.json` is a **separate draft** for future promotion after human review.

> **SIMULATED LIVE DATA:** All live capacity/status fields remain unpopulated (`null` / `"UNKNOWN"`) with `simulated: true` and `live_capacity_simulated: true`. Golden Hour does **not** have a live public ER bay, CT uptime, or hospital status feed.

## 1. Summary Counts (`data/hospitals_public_draft.json`)

- Initial capability retrieval date: **`2026-12-26`** (`metadata.retrieved_date: "2026-12-26"`).
- URL resolution & coordinate re-verification date: **`2026-12-27`** (`metadata.reverified_date: "2026-12-27"`, `source_date: "2026-12-27"`, `updated_at: "2026-12-27T00:00:00Z"`).

| Metric | Count | Notes |
|---|---|---|
| Total real Delhi NCT hospitals | **36** | `DEL-H01` .. `DEL-H36` (unique IDs and names) |
| Sector: `government` | **20** | Central (AIIMS, JPNATC, Safdarjung, RML, LHMC), GNCTD, and MCD (Hindu Rao, Swami Dayanand) |
| Sector: `trust` | **6** | Sir Ganga Ram, Holy Family, Batra, Mata Chanan Devi, Maharaja Agrasen, Sri Balaji Action |
| Sector: `private` | **10** | Apollo, Max Saket, BLK-Max, Manipal Dwarka, Venkateshwar, St. Stephen's\*, Moolchand, Dharamshila Narayana, PSRI, Saroj |
| Coordinates verified (`lat`/`lng`) | **36** | All within Delhi NCT bounds (`28.40..28.90`, `76.80..77.38`) with canonical `https://` `coords_source_url` |
| Coordinates `null` (unverified) | **0** | `DEL-H16` resolved on `2026-12-27` via OSM `way/1384923957` |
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

### URL Resolution Summary (`2026-12-27`)

All **72** hospital URL fields (`36 source_url + 36 coords_source_url`) and both PM-RAHAT reference links in this document are now canonical `https://` URLs with **0 unresolved grounding redirects** remaining:

| Category | Count | Details |
|---|---|---|
| Original redirects resolved directly via HTTP `302 Location` | **57** | 30 `source_url` + 27 `coords_source_url` |
| Replaced HTTP-404 expired `source_url` (fresh `search_web` + HTTP `302`) | **3** | `DEL-H03`, `DEL-H19`, `DEL-H30` |
| Replaced indirect Wikipedia `source_url` (fresh `search_web` + HTTP `302`) | **3** | `DEL-H01` (`Ashish_Suri` → AIIMS Delhi Wikipedia), `DEL-H28` (`Saket_(Delhi)` → Max Healthcare), `DEL-H29` (`B._K._Kapur` → Max Healthcare) |
| Upgraded to verified OSM campus `coords_source_url` | **6** | `DEL-H04`, `DEL-H05` (also replaced 404), `DEL-H07`, `DEL-H09`, `DEL-H16` (previously `null`), `DEL-H35` (also replaced 404) |
| Replaced HTTP-404 expired `coords_source_url` (`search_web` + OSM API 0.6 + HTTP `302`) | **1** | `DEL-H06` (`https://mapcarta.com/W289405076`, OSM `way/289405076`) |
| Upgraded to verified Wikidata `coords_source_url` | **1** | `DEL-H28` (`https://www.wikidata.org/wiki/Q6795286`, `P625`) |
| Upgraded `http://` → verified `https://` (HTTP `200`) | **1** | `DEL-H17` (`https://wikimapia.org/109387/Lal-Bahadur-Shastri-Hospital-east-Delhi`) |
| Unresolved grounding redirects remaining | **0** | `metadata.url_resolution_summary.unresolved_redirects: 0` |

### Coordinate Verification Changes (`2026-12-27`) & Remaining Caveats

| Hospital | Before (`lat, lng`) | After (`lat, lng`) | Shift | Authoritative Source |
|---|---|---|---|---|
| `DEL-H16` (Indira Gandhi Hospital, Dwarka) | `null, null` | `28.579972, 77.062007` | newly verified | [OSM way/1384923957](https://www.openstreetmap.org/way/1384923957) (`amenity=hospital`, Road 224 Sector 9 Dwarka, ~250 m east of Dwarka District Court `way/1413245947`) |
| `DEL-H04` (RML Hospital) | `28.625, 77.199` | `28.625924, 77.200865` | `0.209 km` | [OSM way/34404757](https://www.openstreetmap.org/way/34404757) |
| `DEL-H05` (Lok Nayak Hospital / LNJP) | `28.63, 77.23` | `28.638809, 77.238673` | `1.295 km` | [OSM way/289405081](https://www.openstreetmap.org/way/289405081) (`wikidata=Q30279844`, matches `P625` `28.639041, 77.23836`) |
| `DEL-H07` (GTB Hospital) | `28.684, 77.309` | `28.685694, 77.307459` | `0.241 km` | [OSM way/479716409](https://www.openstreetmap.org/way/479716409) (`wikidata=Q5620441`) |
| `DEL-H09` (Dr. BSA Hospital) | `28.715, 77.115` | `28.71402, 77.113725` | `0.165 km` | [OSM way/300260591](https://www.openstreetmap.org/way/300260591) (replaced metro-station Wikipedia pin) |
| `DEL-H28` (Max Super Speciality, Saket) | `28.5192, 77.2134` | `28.52763, 77.211979` | `0.948 km` | [Wikidata Q6795286](https://www.wikidata.org/wiki/Q6795286) (replaced `Saket_(Delhi)` locality pin) |
| `DEL-H35` (PSRI Hospital) | `28.5314, 77.224` | `28.53312, 77.225428` | `0.237 km` | [OSM node/4328150391](https://www.openstreetmap.org/node/4328150391) (replaced bus-stop midpoint; agrees within ~45 m of PSRI FY2023-24 environmental statement) |

**Remaining human-review caveats:**
- **Close legitimate pairs (`< 0.8 km`):** `DEL-H01`↔`DEL-H03` (`0.541 km`, AIIMS/Safdarjung across Sri Aurobindo Marg), `DEL-H02`↔`DEL-H03` (`0.424 km`, JPNATC/Safdarjung on Ring Road), `DEL-H05`↔`DEL-H06` (`0.440 km`, LNJP/GB Pant adjacent on JLN Marg campus). (`DEL-H07`↔`DEL-H20` is now `0.818 km` after refining GTB to `way/479716409`; `DEL-H16`↔`DEL-H31` is `0.954 km`; `DEL-H01`↔`DEL-H02` is `0.959 km`; `DEL-H07`↔`DEL-H14` is `0.990 km`.)
- **Ambulance/ER gate pins:** OSM ways/Wikidata pins represent campus centroids or building nodes, not necessarily exact ER ambulance entrances. Verify gate coordinates before production routing.
- **Secondary/sub-unit coordinate links:** `DEL-H12` (Hindu Rao) resolves to its blood bank OSM node (`hindu_rao_hospital_blood_bank`), `DEL-H11` (SGM) points to a DPCC PDF, `DEL-H26` (Sri Balaji Action) points to `hospitalsnearme.in`, and `DEL-H31` (Venkateshwar) points to `cholainsurance.com`. `DEL-H22` (`mapcarta.com/32875740`) was cross-checked within ~38 m of OSM `way/80508236`.
- **Capability re-check for replaced `source_url`s:** For `DEL-H01`, `DEL-H03`, `DEL-H19`, `DEL-H28`, `DEL-H29`, and `DEL-H30`, the `source_url` was upgraded to the canonical hospital page on `2026-12-27`, while `capabilities` remained unchanged from the `2026-12-26` retrieval snippets. Human reviewers should confirm each capability tag directly on the linked page during promotion.

## 2. Why Live & Designation Fields Stay `null` / `"UNKNOWN"`

| Field | Draft Value | Reason |
|---|---|---|
| `designated` (PM-RAHAT) | `null` | Under PM-RAHAT guidelines ([PIB](https://www.pib.gov.in/PressReleaseDetail.aspx?PRID=2354802&reg=19&lang=1) / [NHA LMS](https://lmsbeta.nha.gov.in/course/courseinfonew.php?id=466) — note: original NHA grounding redirect returned HTTP `404`; replaced `2026-12-27` with NHA beta LMS course page), eligible AB PM-JAY empanelled hospitals sync dynamically via NHA TMS 2.0. No static official Delhi PDF list was verified, so designation is never guessed (Rule #13). |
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
| `lat`, `lng` | `lat: float`, `lng: float` | **Required non-null.** Verify exact ambulance/ER gate pin first (all 36 campus pins now verified, gate entrances still need field confirmation). |
| `capabilities` | `capabilities: list[str]` | Copy only human-verified capabilities. Re-verify every tag in `capabilities_unknown` before adding; keep unknown absent (fail-safe) rather than guessing. |
| `free_resus_bays` | `free_resus_bays: int >= 0` | **Must come from a live hospital feed OR an explicit simulator initializer** (with `simulated=True` clearly labelled in UI). |
| `ct_available` | `ct_available: bool` | Use live feed or explicit simulation seeded from `has_ct_static` (`false` if unverified/unknown). |
| `designated` | `designated: bool` | Verify active status on AB PM-JAY / NHA TMS 2.0 portal; otherwise default `false` (tie-breaker only, never above capability — Rule #13). |
| `status` | `status: HospitalStatus` | Keep `HospitalStatus.UNKNOWN` until hospital pings back or simulator explicitly sets `ACCEPT`/`DIVERT`. |
| `updated_at` | `updated_at: datetime` | Set to actual snapshot/simulation timestamp (UTC). |
| `simulated` | `simulated: bool` | Keep `true` whenever bay counts, CT uptime, or status are simulated. |
| `source_url` | `source_url: str \| None` | Already resolved to canonical `https://` URLs; re-check live HTTP status at promotion time. |
| `source_date` | `source_date: str \| None` | Update to the human verification date (`YYYY-MM-DD`). |
| `sector`, `district`, `coords_source_url`, `coords_source_domain`, `coords_source_url_status`, `capabilities_unknown`, `has_ct_static`, `live_capacity_simulated`, `live_capacity_note`, `source_domain`, `source_url_status`, `notes` | *(drop)* | Extra metadata not in `Hospital` (`extra="forbid"`). Keep in this provenance file or a separate metadata table. |

## 4. Verification & Re-check Notes

- Automated checks live in `backend/tests/test_hospitals_draft.py`.
- No patient identity, Aadhaar numbers, private hospital data, phone numbers, or fake addresses are included.
- `data/hospitals.json` (`T02`), `data/ambulances.json`, `data/first_aid.json`, and `data/scenarios/` are untouched.
