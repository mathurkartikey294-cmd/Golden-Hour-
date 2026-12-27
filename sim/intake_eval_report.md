# T21 Intake Evaluation Report (Hinglish / Hindi / English)

## 1. Executive Summary & Methodology

- **Dataset:** `sim/intake_eval_dataset.json` — **120 synthetic zero-PII road-crash reports** (40 Hinglish, 40 Hindi Devanagari, 40 English) across 10 edge-case categories.
- **Parser evaluated:** `backend.app.ai.intake.extract_intake_from_text` (deterministic fallback mode).
- **Mode:** **100% deterministic fallback mode** (`model=""`, temporary cleared `GEMINI_*` env vars, `_BlockedGeminiClient` sentinel). Fallback used: **120/120** samples.
- **Honesty note:** This dataset is **synthetic** (not yet validated on 100+ unscripted real emergency calls/team blind reports). Do not quote synthetic rule accuracy as real-world field accuracy.
- **Forbidden-key safety check** (`priority`, `provisional`, `unstable`, `medical_advice`, `first_aid`, `hospital_id`, `ambulance_id`, `diagnosis`, `advice`, `triage`, `hospital`, `recommendation`): **0 violations**.
- **Zero-PII audit check** (10-digit phones, 12-digit/grouped Aadhaar, emails, Aadhaar keyword, vehicle plates): **0 warnings**.
- **Strict all-fields exact match:** **100.0% (120/120)** (0 failing sample(s) listed in full in Section 6).
- **Headline takeaway:** After fixing clause-local negation guards, Devanagari inflection boundaries, `glass_debris`, `airway_compromised`/`uncontrolled_bleeding`, revised counts, and multi-victim unconscious scoping, deterministic fallback reached **100.0% (120/120)** on the synthetic benchmark with **0** forbidden keys and **0** PII warnings. Live real-world blind Hinglish/Hindi call evaluation remains necessary before claiming field accuracy.

## 2. Overall Per-Field Metrics

| Field / Metric | Exact Match (all 120) | Stated-Only Accuracy | Precision | Recall | F1 (Micro / Macro) | Notes |
|---|---:|---:|---:|---:|---:|---|
| `victim_count` | 100.0% (120/120) | — | — | — | — | Exact integer match |
| `injury_tags` (multi-label) | 100.0% (120/120) | — | 100.0% | 100.0% | 100.0% / 100.0% | TP=48, FP=0, FN=0 |
| `hazards` (multi-label) | 100.0% (120/120) | — | 100.0% | 100.0% | 100.0% / 100.0% | TP=112, FP=0, FN=0 |
| `any_unresponsive` | 100.0% (120/120) | 100.0% (12/12) | — | — | — | FP_true=0, FN_true=0 |
| `any_abnormal_breathing` | 100.0% (120/120) | 100.0% (12/12) | — | — | — | FP_true=0, FN_true=0 |
| `any_heavy_bleeding` | 100.0% (120/120) | 100.0% (15/15) | — | — | — | FP_true=0, FN_true=0 |
| `any_airway_compromised` | 100.0% (120/120) | 100.0% (3/3) | — | — | — | FP_true=0, FN_true=0 |
| `any_uncontrolled_bleeding` | 100.0% (120/120) | 100.0% (6/6) | — | — | — | FP_true=0, FN_true=0 |
| `can_walk_all` | 100.0% (120/120) | 100.0% (11/11) | — | — | — | `null` kept unknown unless stated |
| `single_victim_scoping` (`count_red_flag_victims`) | — | 100.0% (15/15) | — | — | — | Not copied to all victims: 100.0% (15/15) |
| **All fields exact match** | **100.0% (120/120)** | — | — | — | — | 0 sample(s) with ≥1 diff |

> **Note:** In `any_*` rows, `FP_true` counts samples where the text said `false` (negated) or `null` (unknown) yet the parser emitted `true`; `FN_true` counts samples where the text stated `true` yet the parser emitted `false`/`null`.

## 3. Per-Language Breakdown

| Language | Samples | All-Fields Exact | `victim_count` | `injury_tags` Exact / F1 | `hazards` Exact / F1 | `unresponsive` Exact | `abnormal_breathing` Exact | `heavy_bleeding` Exact | `can_walk_all` Exact | Scoping Exact |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `hinglish` | 40 | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) / 100.0% | 100.0% (40/40) / 100.0% | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | 100.0% (5/5) |
| `hindi` | 40 | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) / 100.0% | 100.0% (40/40) / 100.0% | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | 100.0% (5/5) |
| `english` | 40 | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) / 100.0% | 100.0% (40/40) / 100.0% | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | 100.0% (5/5) |

## 4. Per-Category Breakdown

| Category | n | All-Fields Exact | `victim_count` | `injury_tags` Exact / F1 | `hazards` Exact / F1 | Scoping Exact |
|---|---:|---:|---:|---:|---:|---:|
| `ambiguous` | 9 | 100.0% (9/9) | 100.0% (9/9) | 100.0% (9/9) / N/A | 100.0% (9/9) / 100.0% | N/A |
| `counts_conflict` | 9 | 100.0% (9/9) | 100.0% (9/9) | 100.0% (9/9) / N/A | 100.0% (9/9) / 100.0% | N/A |
| `counts_range_missing` | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) / N/A | 100.0% (12/12) / 100.0% | N/A |
| `counts_standard` | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) / 100.0% | 100.0% (12/12) / 100.0% | N/A |
| `counts_word_script` | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) / 100.0% | 100.0% (12/12) / 100.0% | 100.0% (3/3) |
| `minor_and_missing_vitals` | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) / 100.0% | 100.0% (12/12) / 100.0% | N/A |
| `multi_hazard` | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) / N/A | 100.0% (12/12) / 100.0% | N/A |
| `negation` | 15 | 100.0% (15/15) | 100.0% (15/15) | 100.0% (15/15) / 100.0% | 100.0% (15/15) / 100.0% | N/A |
| `severe_injury_critical` | 15 | 100.0% (15/15) | 100.0% (15/15) | 100.0% (15/15) / 100.0% | 100.0% (15/15) / 100.0% | N/A |
| `single_victim_scoping` | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) / 100.0% | 100.0% (12/12) / 100.0% | 100.0% (12/12) |

## 5. Per-Label Precision / Recall / F1

### 5.1 Injury Tags (`SUPPORTED_INJURY_TAGS`)

| Tag | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `severe_bleeding` | 12 | 12 | 12 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `unconscious_breathing` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `not_breathing` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `head_injury` | 9 | 9 | 9 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `suspected_spine_injury` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `limb_fracture` | 6 | 6 | 6 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `burn` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `minor_cut` | 9 | 9 | 9 | 0 | 0 | 100.0% | 100.0% | 100.0% |

### 5.2 Hazards (`SUPPORTED_HAZARDS`)

| Hazard | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `vehicle_collision` | 53 | 53 | 53 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `fire` | 6 | 6 | 6 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `smoke` | 9 | 9 | 9 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `fuel_leak` | 10 | 10 | 10 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `trapped` | 6 | 6 | 6 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `rollover` | 10 | 10 | 10 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `traffic_congestion` | 12 | 12 | 12 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `glass_debris` | 6 | 6 | 6 | 0 | 0 | 100.0% | 100.0% | 100.0% |

## 6. Explicit Failure List (Zero Hidden Failures)

Total failing samples: **0 / 120**.

Failure frequency by field:

| ID | Lang | Category | Input Text | Expected vs Predicted Diff |
|---|---|---|---|---|

## 7. Remaining Gaps & Follow-Up (`T21`)

- **Remaining synthetic failures:** **0/120** sample(s) listed in Section 6 (no failures hidden).
- **Negation failures:** **0/15** | **Conflict count failures:** **0/9** | **Ambiguous failures:** **0/9** | **Scoping failures:** **0/15**.
- **Field-accuracy caveat:** Because keyword fixes were informed by these failure categories, real-world validation must use a fresh **held-out blind set** written by humans who did not inspect `intake.py`.
- **Key label health:** `glass_debris` TP=6/FN=0, `vehicle_collision` TP=53/FP=0, `airway_compromised` FN=0, `uncontrolled_bleeding` FN=0.

## 8. Gated 6-Sample Live Gemini Comparison (`gemini-3.5-flash-lite`)

Run on 2026-12-27 using local `.env` (zero secrets printed or committed) on the hardest `counts_conflict`, `negation`, and `single_victim_scoping` slices across all 3 languages:

| ID | Lang / Category | Fallback Used? | Elapsed | Expected vs Got Count | Unresponsive Array | Hazards | Notes |
|---|---|---|---:|---|---|---|---|
| `HL-015` | `hinglish/counts_conflict` | `False` | `15.06s` | 6 vs **6** | `[None x 6]` | `['vehicle_collision']` | Exceeded nominal `12s` per-phase timeout slightly (`httpx` wall clock) |
| `HL-029` | `hinglish/negation` | `False` | `5.20s` | 1 vs **1** | `[False]` | `['vehicle_collision']` | Handled `"behosh nahi hai"` cleanly |
| `HI-019` | `hindi/single_victim_scoping` | `False` | `5.16s` | 4 vs **4** | `[True, True, False, False]` | `['vehicle_collision']` | Added conservative `unconscious_breathing` tag even though breathing was unstated |
| `HI-029` | `hindi/negation` | `False` | `6.17s` | 1 vs **1** | `[False]` | `['vehicle_collision']` | Handled `"बेहोश नहीं है"` cleanly |
| `EN-019` | `english/single_victim_scoping` | `False` | `4.02s` | 4 vs **4** | `[True, True, False, False]` | `['vehicle_collision']` | Scoped 2/4 unconscious cleanly |
| `EN-029` | `english/negation` | `False` | `5.00s` | 1 vs **1** | `[False]` | `['vehicle_collision']` | Handled `"not unconscious"` cleanly |

**Result:** **6/6** live Gemini calls matched `victim_count`, negation, and multi-victim unconscious scoping (`used_fallback=False`, zero `priority` fields emitted). Note `HI-019`'s minor extra `unconscious_breathing` tag and `HL-015`'s `15.06s` wall time.
