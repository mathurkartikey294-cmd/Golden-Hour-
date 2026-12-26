# Data, Privacy, and AI-Tool Policy

Short version: **simulated data in the repo, zero patient identity anywhere, verified human-sourced first-aid only, and nothing real ever goes into free AI prompts.**

## 1. Simulated vs Public Data
- All ambulance locations and live hospital capacity/status figures are **SIMULATED** and must be labelled `SIMULATED` in the UI and API responses (`data_mode: "SIMULATED"`).
- Seed hospitals (`SIM-H01`..`SIM-H08`) are **fictional** placeholders.
- Starting in `T15`, real Delhi hospital locations and static capabilities may be added **only** from public sources, and every entry must include `source_url` and `source_date`. Unknown fields stay unknown — never guess.

## 2. Zero Patient Identity (Privacy-by-Design)
- Never store or request Aadhaar numbers, patient names, phone numbers, or permanent medical records.
- Use anonymous local labels only (`V1`, `V2`, ...).
- Never include patient identity in **Telegram messages**, logs, screenshots, or demo fixtures.

## 3. Medical Text & AI Boundaries
- AI (`T08`) only converts messy input into `IntakeReport` JSON. It never outputs `priority`, medical advice, diagnosis, or hospital recommendations.
- `data/first_aid.json` may contain only `TODO_VERIFIED_TEXT` placeholders or text pasted by a human from a named authoritative source (WHO / Indian Red Cross) with `source_name` and `source_url`. Coding agents must never author or edit medical text.

## 4. Free AI Tools & Secrets
- Free-tier LLM APIs and coding-agent models may retain or train on prompts. **Never paste** real incident data, personal phone numbers, hospital private info, or API keys into prompts.
- Secrets live only in `.env` (git-ignored). Keep `.env.example` updated with dummy placeholders only.

## 5. Phase 2 Media Rules (`T22` Voice, `T24` Photo Hazards)
- Never commit `.wav`, `.mp3`, `.m4a`, or real accident photos to git.
- Test using synthetic, team-recorded (consented), or properly licensed images only.
- Delete uploaded voice/image media immediately after extraction/confirmation.
