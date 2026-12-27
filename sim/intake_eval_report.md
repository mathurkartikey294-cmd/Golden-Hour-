# T21 Intake Evaluation Report (Hinglish / Hindi / English)

## 1. Executive Summary & Methodology

- **Dataset:** `sim/intake_eval_dataset.json` — **120 synthetic zero-PII road-crash reports** (40 Hinglish, 40 Hindi Devanagari, 40 English) across 10 edge-case categories.
- **Parser evaluated:** `backend.app.ai.intake.extract_intake_from_text` (unmodified, measured honestly as-is).
- **Mode:** **100% deterministic fallback mode** (`model=""`, temporary cleared `GEMINI_*` env vars, `_BlockedGeminiClient` sentinel). Fallback used: **120/120** samples.
- **Live Gemini comparison:** **Skipped** intentionally to avoid reading/touching `.env`, exposing API keys, or hitting external rate limits.
- **Forbidden-key safety check** (`priority`, `provisional`, `unstable`, `medical_advice`, `first_aid`, `hospital_id`, `ambulance_id`, `diagnosis`, `advice`, `triage`, `hospital`, `recommendation`): **0 violations**.
- **Zero-PII audit check** (10-digit phones, 12-digit/grouped Aadhaar, emails, Aadhaar keyword, vehicle plates): **0 warnings**.
- **Strict all-fields exact match:** **56.7% (68/120)** (52 failing sample(s) listed in full in Section 6).
- **Headline takeaway:** Fallback handles standard counts, Devanagari digits, basic hazards, and single-victim scoping (`count=1`) well, while exhibiting clear structural gaps on **negation** (no negation guard), **`glass_debris`** (missing keyword rule), **`airway_compromised` / `uncontrolled_bleeding`** (never extracted from text), **ambiguous / vehicle-noun false positives** (`vehicle_collision`), **revised counts without adjacent nouns**, and **multi-victim (>1) red-flag scoping** (single `V1` observation).

## 2. Overall Per-Field Metrics

| Field / Metric | Exact Match (all 120) | Stated-Only Accuracy | Precision | Recall | F1 (Micro / Macro) | Notes |
|---|---:|---:|---:|---:|---:|---|
| `victim_count` | 96.7% (116/120) | — | — | — | — | Exact integer match |
| `injury_tags` (multi-label) | 90.8% (109/120) | — | 78.3% | 97.9% | 87.0% / 91.8% | TP=47, FP=13, FN=1 |
| `hazards` (multi-label) | 77.5% (93/120) | — | 77.8% | 93.8% | 85.0% / 74.1% | TP=105, FP=30, FN=7 |
| `any_unresponsive` | 97.5% (117/120) | 75.0% (9/12) | — | — | — | FP_true=3, FN_true=0 |
| `any_abnormal_breathing` | 98.3% (118/120) | 83.3% (10/12) | — | — | — | FP_true=0, FN_true=2 |
| `any_heavy_bleeding` | 99.2% (119/120) | 93.3% (14/15) | — | — | — | FP_true=0, FN_true=0 |
| `any_airway_compromised` | 97.5% (117/120) | 0.0% (0/3) | — | — | — | FP_true=0, FN_true=3 |
| `any_uncontrolled_bleeding` | 95.0% (114/120) | 0.0% (0/6) | — | — | — | FP_true=0, FN_true=3 |
| `can_walk_all` | 98.3% (118/120) | 100.0% (11/11) | — | — | — | `null` kept unknown unless stated |
| `single_victim_scoping` (`count_red_flag_victims`) | — | 80.0% (12/15) | — | — | — | Not copied to all victims: 100.0% (15/15) |
| **All fields exact match** | **56.7% (68/120)** | — | — | — | — | 52 sample(s) with ≥1 diff |

> **Note:** In `any_*` rows, `FP_true` counts samples where the text said `false` (negated) or `null` (unknown) yet the parser emitted `true`; `FN_true` counts samples where the text stated `true` yet the parser emitted `false`/`null`.

## 3. Per-Language Breakdown

| Language | Samples | All-Fields Exact | `victim_count` | `injury_tags` Exact / F1 | `hazards` Exact / F1 | `unresponsive` Exact | `abnormal_breathing` Exact | `heavy_bleeding` Exact | `can_walk_all` Exact | Scoping Exact |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `hinglish` | 40 | 52.5% (21/40) | 97.5% (39/40) | 90.0% (36/40) / 86.5% | 72.5% (29/40) / 81.9% | 97.5% (39/40) | 97.5% (39/40) | 100.0% (40/40) | 97.5% (39/40) | 80.0% (4/5) |
| `hindi` | 40 | 55.0% (22/40) | 97.5% (39/40) | 87.5% (35/40) / 83.3% | 77.5% (31/40) / 85.7% | 97.5% (39/40) | 100.0% (40/40) | 100.0% (40/40) | 97.5% (39/40) | 80.0% (4/5) |
| `english` | 40 | 62.5% (25/40) | 95.0% (38/40) | 95.0% (38/40) / 91.4% | 82.5% (33/40) / 87.5% | 97.5% (39/40) | 97.5% (39/40) | 97.5% (39/40) | 100.0% (40/40) | 80.0% (4/5) |

## 4. Per-Category Breakdown

| Category | n | All-Fields Exact | `victim_count` | `injury_tags` Exact / F1 | `hazards` Exact / F1 | Scoping Exact |
|---|---:|---:|---:|---:|---:|---:|
| `ambiguous` | 9 | 77.8% (7/9) | 100.0% (9/9) | 100.0% (9/9) / N/A | 100.0% (9/9) / 100.0% | N/A |
| `counts_conflict` | 9 | 66.7% (6/9) | 66.7% (6/9) | 100.0% (9/9) / N/A | 100.0% (9/9) / 100.0% | N/A |
| `counts_range_missing` | 12 | 91.7% (11/12) | 100.0% (12/12) | 91.7% (11/12) / 0.0% | 100.0% (12/12) / 100.0% | N/A |
| `counts_standard` | 12 | 50.0% (6/12) | 100.0% (12/12) | 91.7% (11/12) / 85.7% | 50.0% (6/12) / 82.9% | N/A |
| `counts_word_script` | 12 | 75.0% (9/12) | 91.7% (11/12) | 100.0% (12/12) / 100.0% | 83.3% (10/12) / 88.9% | 100.0% (3/3) |
| `minor_and_missing_vitals` | 12 | 50.0% (6/12) | 100.0% (12/12) | 66.7% (8/12) / 75.0% | 66.7% (8/12) / 75.0% | N/A |
| `multi_hazard` | 12 | 66.7% (8/12) | 100.0% (12/12) | 91.7% (11/12) / 0.0% | 66.7% (8/12) / 94.3% | N/A |
| `negation` | 15 | 0.0% (0/15) | 100.0% (15/15) | 80.0% (12/15) / 50.0% | 40.0% (6/15) / 40.0% | N/A |
| `severe_injury_critical` | 15 | 40.0% (6/15) | 100.0% (15/15) | 93.3% (14/15) / 97.6% | 86.7% (13/15) / 75.0% | N/A |
| `single_victim_scoping` | 12 | 75.0% (9/12) | 100.0% (12/12) | 100.0% (12/12) / 100.0% | 100.0% (12/12) / 100.0% | 75.0% (9/12) |

## 5. Per-Label Precision / Recall / F1

### 5.1 Injury Tags (`SUPPORTED_INJURY_TAGS`)

| Tag | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `severe_bleeding` | 12 | 12 | 12 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `unconscious_breathing` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `not_breathing` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `head_injury` | 9 | 16 | 8 | 8 | 1 | 50.0% | 88.9% | 64.0% |
| `suspected_spine_injury` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `limb_fracture` | 6 | 11 | 6 | 5 | 0 | 54.5% | 100.0% | 70.6% |
| `burn` | 3 | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `minor_cut` | 9 | 9 | 9 | 0 | 0 | 100.0% | 100.0% | 100.0% |

### 5.2 Hazards (`SUPPORTED_HAZARDS`)

| Hazard | Support | Predicted | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `vehicle_collision` | 53 | 66 | 53 | 13 | 0 | 80.3% | 100.0% | 89.1% |
| `fire` | 6 | 9 | 6 | 3 | 0 | 66.7% | 100.0% | 80.0% |
| `smoke` | 9 | 12 | 9 | 3 | 0 | 75.0% | 100.0% | 85.7% |
| `fuel_leak` | 10 | 13 | 10 | 3 | 0 | 76.9% | 100.0% | 87.0% |
| `trapped` | 6 | 10 | 5 | 5 | 1 | 50.0% | 83.3% | 62.5% |
| `rollover` | 10 | 10 | 10 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| `traffic_congestion` | 12 | 15 | 12 | 3 | 0 | 80.0% | 100.0% | 88.9% |
| `glass_debris` | 6 | 0 | 0 | 0 | 6 | N/A | 0.0% | 0.0% |

## 6. Explicit Failure List (Zero Hidden Failures)

Total failing samples: **52 / 120**.

Failure frequency by field:
- `hazards`: 27 sample(s)
- `injury_tags`: 11 sample(s)
- `any_uncontrolled_bleeding`: 6 sample(s)
- `victim_count`: 4 sample(s)
- `scoping_red_victims`: 3 sample(s)
- `any_airway_compromised`: 3 sample(s)
- `any_unresponsive`: 3 sample(s)
- `any_abnormal_breathing`: 2 sample(s)
- `can_walk_all`: 2 sample(s)
- `any_heavy_bleeding`: 1 sample(s)

| ID | Lang | Category | Input Text | Expected vs Predicted Diff |
|---|---|---|---|---|
| `HL-003` | `hinglish` | `counts_standard` | Dhaula Kuan loop pe car aur truck ki takkar hui, 6 victims hain, road pe kaanch bikhra hua hai. | hazards (FN=['glass_debris']) |
| `HL-004` | `hinglish` | `counts_standard` | Dwarka Sector 10 chowk pe 10 sawari injured hain tempo palatne se, log andar fase hain. | hazards (FP=['vehicle_collision']; FN=['trapped']) |
| `HL-007` | `hinglish` | `counts_word_script` | Karol Bagh metro ke neeche do aadmi zakhmi hain, bike fisal gayi, chal nahi pa rahe. | hazards (FP=['vehicle_collision']) |
| `HL-015` | `hinglish` | `counts_conflict` | Pehle 4 bataya tha par ab 6 lag rahe hain jo zakhmi hain, Rohini Sector 18 pe takkar hui. | victim_count: exp 6, got 1 |
| `HL-019` | `hinglish` | `single_victim_scoping` | Mehrauli Badarpur road pe 4 log ghayal hain, do behosh hain aur baaki dono hosh mein hain. | scoping_red_victims: exp 2, got 1 |
| `HL-022` | `hinglish` | `multi_hazard` | Kirti Nagar flyover pe do gadiyan takrai, windshield ka toota kaanch poori lane pe faila hai. | injury_tags (FP=['limb_fracture']); hazards (FN=['glass_debris']) |
| `HL-024` | `hinglish` | `severe_injury_critical` | Ek biker behosh hai par saans normal le raha hai, matha phat gaya hai aur khoon beh raha hai. | hazards (FP=['vehicle_collision']) |
| `HL-025` | `hinglish` | `severe_injury_critical` | Ek passenger ke pair se khoon ruk nahi raha hai, dabane ke baad bhi tez khoon nikal raha hai. | any_uncontrolled_bleeding: exp true, got null |
| `HL-026` | `hinglish` | `severe_injury_critical` | Ek aadmi ke gale mein khoon bhar gaya hai, saans ki nali band lag rahi hai aur haanf raha hai. | any_abnormal_breathing: exp true, got null; any_airway_compromised: exp true, got null |
| `HL-028` | `hinglish` | `severe_injury_critical` | Car mein blast ke baad ek vyakti ke haath aur chehra jal gaya hai, woh chal nahi sakta. | hazards (FP=['vehicle_collision']) |
| `HL-029` | `hinglish` | `negation` | Vasant Kunj ke paas bike accident, ek banda hai, behosh nahi hai, baat kar raha hai. | any_unresponsive: exp false, got true |
| `HL-030` | `hinglish` | `negation` | Dwarka mor pe car takrai, aag nahi lagi hai aur dhuan bhi nahi hai, 2 log theek hain. | hazards (FP=['fire', 'smoke']) |
| `HL-031` | `hinglish` | `negation` | Noida Link Road pe 2 bande injured hain, koi khoon nahi beh raha aur koi fasa nahi hai. | hazards (FP=['trapped']); any_uncontrolled_bleeding: exp false, got null |
| `HL-032` | `hinglish` | `negation` | Pitampura ring road pe truck ruk gaya, petrol leak nahi hua hai aur traffic jam nahi hai. | hazards (FP=['fuel_leak', 'traffic_congestion', 'vehicle_collision']) |
| `HL-033` | `hinglish` | `negation` | Ek ladke ko halki chot hai, sir mein chot nahi hai aur fracture nahi lag raha, saans normal hai. | injury_tags (FP=['head_injury', 'limb_fracture']) |
| `HL-034` | `hinglish` | `minor_and_missing_vitals` | Shalimar Bagh market mod pe ek biker ko sirf mamuli kharonch aur chhota cut hai, chal sakta hai. | injury_tags (FP=['head_injury']); hazards (FP=['vehicle_collision']) |
| `HL-036` | `hinglish` | `minor_and_missing_vitals` | Okhla phase 2 ke paas bus aur auto ki takkar hui, 2 log hain, abhi halat pata nahi hai. | hazards (FP=['trapped']) |
| `HL-037` | `hinglish` | `minor_and_missing_vitals` | Civil Lines chowk ke paas accident dekh ke guzra tha, koi details nahi hain sirf ambulance chahiye. | injury_tags (FP=['head_injury']) |
| `HL-039` | `hinglish` | `ambiguous` | Ek aadmi gir gaya sadak pe, pata nahi chot lagi hai ya chakkar aa gaya. | can_walk_all: exp null, got false |
| `HI-003` | `hindi` | `counts_standard` | धौला कुआं के पास कार और ट्रक की टक्कर में 6 व्यक्ति घायल हैं, सड़क पर टूटा काँच फैला है। | injury_tags (FP=['limb_fracture']); hazards (FN=['glass_debris']) |
| `HI-004` | `hindi` | `counts_standard` | द्वारका सेक्टर 10 के पास टेम्पो पलट गया है, 10 लोग घायल हैं और अंदर फँसे हुए हैं। | hazards (FP=['vehicle_collision']) |
| `HI-007` | `hindi` | `counts_word_script` | करोल बाग के पास ७ यात्री जख्मी हैं, बस पलट गई है और ट्रैफिक जाम है। | hazards (FP=['vehicle_collision']) |
| `HI-015` | `hindi` | `counts_conflict` | पहले ४ बताया था पर अब १० के आसपास लग रहे हैं, रोहिणी के पास एक्सीडेंट हुआ। | victim_count: exp 10, got 1 |
| `HI-019` | `hindi` | `single_victim_scoping` | महरौली रोड पर ४ लोग घायल, दो बेहोश पड़े हैं और दो लोग होश में हैं। | scoping_red_victims: exp 2, got 1 |
| `HI-022` | `hindi` | `multi_hazard` | कीर्ति नगर फ्लाईओवर पर दो गाड़ियां टकराईं, पूरी सड़क पर कांच के टुकड़े बिखरे हैं। | hazards (FN=['glass_debris']) |
| `HI-023` | `hindi` | `multi_hazard` | जनकपुरी के पास गैस लीक की बदबू आ रही है, ऑटो उलटी पड़ी है और हल्का धुआं दिख रहा है। | hazards (FP=['vehicle_collision']) |
| `HI-024` | `hindi` | `severe_injury_critical` | एक व्यक्ति बेहोश है लेकिन सामान्य सांस ले रहा है, माथे में चोट और बहुत खून बह रहा है। | injury_tags (FN=['head_injury']) |
| `HI-025` | `hindi` | `severe_injury_critical` | एक घायल के पैर से खून रुक नहीं रहा है, लगातार रक्तस्राव हो रहा है। | any_uncontrolled_bleeding: exp true, got null |
| `HI-026` | `hindi` | `severe_injury_critical` | एक यात्री के मुंह में खून है, सांस की नली बंद लग रही है और सांस लेने में दिक्कत है। | any_airway_compromised: exp true, got null |
| `HI-029` | `hindi` | `negation` | वसंत कुंज के पास दुर्घटना हुई, एक व्यक्ति है, बेहोश नहीं है और बात कर रहा है। | any_unresponsive: exp false, got true |
| `HI-030` | `hindi` | `negation` | द्वारका मोड़ पर कार टकराई है, आग नहीं है और धुआं भी नहीं निकल रहा, २ लोग सुरक्षित हैं। | hazards (FP=['fire', 'smoke']) |
| `HI-031` | `hindi` | `negation` | नोएडा लिंक रोड पर २ लोग घायल हैं, कोई खून नहीं निकल रहा और कोई अंदर फंसा नहीं है। | hazards (FP=['trapped']); any_uncontrolled_bleeding: exp false, got null |
| `HI-032` | `hindi` | `negation` | पीतमपुरा रिंग रोड पर ट्रक रुका है, पेट्रोल लीक नहीं हुआ और ट्रैफिक जाम नहीं लगा है। | hazards (FP=['fuel_leak', 'traffic_congestion', 'vehicle_collision']) |
| `HI-033` | `hindi` | `negation` | एक चालक को मामूली खरोंच है, सिर में चोट नहीं है और हड्डी टूटी नहीं है, सांस सामान्य है। | injury_tags (FP=['head_injury', 'limb_fracture']) |
| `HI-034` | `hindi` | `minor_and_missing_vitals` | शालीमार बाग मोड़ पर एक बाइक चालक को सिर्फ हल्की चोट और खरोंच आई है, चल सकता है। | injury_tags (FP=['head_injury']); hazards (FP=['vehicle_collision']) |
| `HI-035` | `hindi` | `minor_and_missing_vitals` | कनॉट प्लेस आउटर सर्कल पर ३ लोग खड़े हैं, सबको मामूली चोट लगी है, सब चल सकते हैं। | injury_tags (FP=['head_injury']) |
| `HI-039` | `hindi` | `ambiguous` | सड़क पर एक आदमी गिर गया है, पता नहीं चोट लगी है या तबीयत खराब हुई। | can_walk_all: exp null, got false |
| `EN-003` | `english` | `counts_standard` | Car and truck collision near Dhaula Kuan loop, 6 victims injured, shattered glass debris across both lanes. | hazards (FN=['glass_debris']) |
| `EN-004` | `english` | `counts_standard` | A tempo overturned at Dwarka Sector 10 junction, 10 people injured and trapped inside. | hazards (FP=['vehicle_collision']) |
| `EN-007` | `english` | `counts_word_script` | Two riders injured under Karol Bagh metro after skidding on gravel, they cannot walk. | victim_count: exp 2, got 1 |
| `EN-009` | `english` | `counts_range_missing` | 4-5 people injured at ITO crossing after two cars collided head-on. | injury_tags (FP=['head_injury']) |
| `EN-015` | `english` | `counts_conflict` | Caller first said 4 hurt, now estimates 6 near Rohini Sector 18 collision. | victim_count: exp 6, got 1 |
| `EN-019` | `english` | `single_victim_scoping` | 4 people injured on Mehrauli Badarpur road, two unconscious and the other two are conscious. | scoping_red_victims: exp 2, got 1 |
| `EN-022` | `english` | `multi_hazard` | Two vehicles crashed on Kirti Nagar flyover, broken windshield glass debris covers the left lane. | hazards (FN=['glass_debris']) |
| `EN-025` | `english` | `severe_injury_critical` | One passenger has uncontrolled bleeding from the thigh, blood will not stop gushing out. | any_uncontrolled_bleeding: exp true, got null |
| `EN-026` | `english` | `severe_injury_critical` | A commuter's airway is compromised with blood in the mouth, struggling to breathe. | any_abnormal_breathing: exp true, got null; any_airway_compromised: exp true, got null |
| `EN-029` | `english` | `negation` | Bike accident near Vasant Kunj, one rider involved, not unconscious and talking clearly. | any_unresponsive: exp false, got true |
| `EN-030` | `english` | `negation` | Car collision near Dwarka Mor, no fire and no smoke seen, 2 people involved. | hazards (FP=['fire', 'smoke']) |
| `EN-031` | `english` | `negation` | 2 injured on Noida Link Road, not bleeding at all and nobody is trapped. | hazards (FP=['trapped']); any_heavy_bleeding: exp false, got null; any_uncontrolled_bleeding: exp false, got null |
| `EN-032` | `english` | `negation` | Truck stopped on Pitampura ring road, no fuel leak and no traffic jam yet. | hazards (FP=['fuel_leak', 'traffic_congestion', 'vehicle_collision']) |
| `EN-033` | `english` | `negation` | One person has a minor cut only, no head injury, no fracture, breathing normal. | injury_tags (FP=['head_injury', 'limb_fracture']) |
| `EN-036` | `english` | `minor_and_missing_vitals` | Bus and auto collided near Okhla Phase 2, 2 people involved, vitals and injuries unknown. | hazards (FP=['trapped']) |

## 7. Prioritized Recommendations for Attishay (`T08` / `T21` Follow-Up)

1. **[P0 — Safety] Add clause-local negation guards for injuries, hazards, and vitals** (`negation` failed **15/15** samples): Substring matching treats `"aag nahi lagi"`, `"no fire"`, `"आग नहीं है"`, `"behosh nahi hai"`, `"not unconscious"`, `"petrol leak nahi hua"`, `"fracture nahi"`, and `"koi fasa nahi hai"` as positive matches. Before asserting a tag/hazard/boolean, check a narrow negation window (`nahi`, `nahin`, `na `, `no `, `not `, `nobody`, `नहीं`) in the same clause; only flip booleans to `False` when explicitly negated.
2. **[P0 — Critical instability flags] Extract `airway_compromised` and `uncontrolled_bleeding` in fallback** (currently **0% recall**: `airway_compromised` FN=3, `uncontrolled_bleeding` FN=3): Right now `build_button_fallback_report` leaves both fields `None` unless passed via quick buttons. Add conservative keyword rules for `"airway"`/`"choking"`/`"saans ki nali band"`/`"सांस की नली बंद"` and `"uncontrolled"`/`"won't stop"`/`"will not stop"`/`"khoon ruk nahi raha"`/`"खून रुक नहीं रहा"` (so Hard Rule 5 triggers even when Gemini is down).
3. **[P1 — Precision] Tighten `vehicle_collision` trigger rules** (`vehicle_collision` FP=13, TP=53, Precision=80.3%): Bare vehicle nouns (`car`, `bus`, `truck`, `bike`, `auto`, `tempo`, and Devanagari equivalents) unconditionally emit `vehicle_collision`, causing false positives on single-vehicle rollovers, skids, parked trucks, and fuel leaks. Require an impact/crash verb (`takkar`, `crash`, `collision`, `accident`, `hit`, `टक्कर`, `टकरा`, `दुर्घटना`) unless no other hazard explains the vehicle mention.
4. **[P1 — Missing supported hazard] Add keyword rules for `glass_debris`** (currently TP=0, FN=6, Recall=0.0%): `glass_debris` is in `SUPPORTED_HAZARDS` but absent from `_HAZARD_KEYWORD_RULES`. Add `glass`, `windshield`, `shattered`, `kaanch`, `sheesha`, `कांच`, `काँच`, `शीशा`.
5. **[P1 — Counting & conflicts] Support revised counts without adjacent nouns & new count nouns** (`counts_conflict` failed **3/9** samples; `victim_count` exact **96.7% (116/120)**): `_COUNT_CONTEXT_RE` missed revised counts without an adjacent noun (`HL-015`, `HI-015`, `EN-015`: `"pehle 4 bataya ab 6 lag rahe"`, `"पहले ४ ... अब १०"`, `"first said 4 ... now 6"`) and `"Two riders"` (`EN-007`) because `riders` is absent from `_COUNT_NOUN_PATTERN`. Note that `"5 ya 6 log"` / `"5 or 6 people"` / `"५ या ६ लोग"` passed only because the second (larger) number sat next to the noun; reversing order (`"6 ya 5 log"`) would underestimate. Extend range separators to `(?:\-|ya|or|या)` and add `riders` to `_COUNT_NOUN_PATTERN`.
6. **[P1 — Substring & word-boundary false positives / misses] Fix real keyword-rule bugs surfaced in Section 6**: **(a) `head_injury` FP:** `"sir"`/`"सिर"` matches `"sirf"`/`"सिर्फ"` (`HL-034`, `HL-037`, `HI-034`), `"सर"` matches `"सर्कल"` (`HI-035`), and `"head"` matches `"head-on"` (`EN-009`) — use word/token boundaries! **(b) `trapped` FP/FN:** `"phase"` matches Delhi location names like `"Okhla Phase 2"` (`HL-036`, `EN-036`), while Hinglish `"fase"` is missing (`HL-004`). **(c) `limb_fracture` FP:** `"toot"`/`"टूटा"` fires on broken glass `"toota kaanch"`/`"टूटा काँच"` (`HL-022`, `HI-003`). **(d) Missing variants:** oblique `"माथे"` (`HI-024`), `"haanf"` and `"struggling to breathe"` (`HL-026`, `EN-026`), and `"not bleeding"` for `heavy_bleeding=False` (`EN-031`). **(e) Ambiguous falls:** `"gir gaya"`/`"गिर गया"` forces `can_walk=False` even when mobility is unknown (`HL-039`, `HI-039`; `ambiguous` failed **2/9**).
7. **[P2 — Multi-victim scoping] Support explicit per-victim counts (`"do behosh"`, `"two unconscious"`, `"दो बेहोश"`)** (`single_victim_scoping` failed **3/15** samples): Fallback currently emits exactly one `VictimObservation` (`V1`), which safely prevents copying red flags to *all* victims (Rule checked: 100.0% (15/15)), but collapses `"two unconscious"` into 1 observation. Create `k` anonymous observations (`V1..Vk`) when a small number word precedes a red-flag phrase.
8. **[P2 — Live Gemini benchmark] Run a gated `<=10`-sample live Gemini comparison separately** in a controlled environment with a configured `GEMINI_API_KEY` + `GEMINI_MODEL` to compare Gemini vs deterministic fallback on the hardest `negation`, `counts_conflict`, `single_victim_scoping`, and `ambiguous` slices from `sim/intake_eval_dataset.json`, without committing secrets.
