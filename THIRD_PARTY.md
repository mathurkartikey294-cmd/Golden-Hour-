# Third-Party Libraries, Services, and Data

Attribution and license summary for external software, APIs, and data sources used by **Golden Hour**. Update this file whenever a new dependency or data source is added.

## Software Libraries
| Component | Used for | License | Notes |
|---|---|---|---|
| FastAPI | Backend REST & WebSocket API | MIT | Python dependency |
| Uvicorn | ASGI server | BSD-3-Clause | Python dependency |
| Pydantic v2 | Shared contracts & validation | MIT | Python dependency |
| Google OR-Tools | CP-SAT assignment optimizer (`T04`) | Apache-2.0 | Python dependency |
| pytest / httpx | Testing | MIT / BSD-3-Clause | Python dev/test dependencies |
| python-telegram-bot | Hospital 1-tap bot (`T12`) | LGPL-3.0 | Python dependency |
| google-genai | Gemini API client (`T08`) | Apache-2.0 | Model name read from `GEMINI_MODEL` env var |
| Next.js / React | Frontend web app (`T09`, `T11`, `T14`) | MIT | Node dependencies |
| Leaflet *(planned `T11`)* | Command map UI | BSD-2-Clause | Add to `frontend/package.json` in `T11` |

## External Services & Map/Routing Data
| Service / Source | Used for | Terms / Attribution |
|---|---|---|
| OpenStreetMap tiles *(planned `T11`)* | Map display | ODbL — display `© OpenStreetMap contributors` on map |
| OSRM *(planned `T16`)* | Optional road ETA routing | BSD-2-Clause (haversine fallback stays active) |
| Telegram Bot API *(planned `T12`)* | Hospital response pings | Telegram Terms of Service (test chats only; zero patient PII) |
| Gemini API *(planned `T08`)* | Structured `IntakeReport` extraction | Google API Terms (never send real patient PII) |

## External Content & Data Sources (Human-Verified)
| File | Source | Status |
|---|---|---|
| `data/hospitals.json` | Fictional Delhi seed entries (`SIM-H01`..`SIM-H08`) | Simulated (until `T15` adds public sources with URL + date) |
| `data/ambulances.json` | Fictional Delhi seed entries (`SIM-A01`..`SIM-A04`) | Simulated |
| `data/first_aid.json` | Verified guidelines (e.g., WHO / Indian Red Cross) | `TODO_VERIFIED_TEXT` placeholders — paste source name, URL, and terms when verified |
