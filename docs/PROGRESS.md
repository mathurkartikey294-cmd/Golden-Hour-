# Progress Log

Append-only. Every PR must add an entry with: date, task ID, owner, what changed, what is left, and any problems/blockers.

## Template
```markdown
### YYYY-MM-DD — TXX (Owner)
- **Changed:** ...
- **Left:** ...
- **Problems:** None / ...
```

---

### 2026-12-26 — Bootstrap (Kartikey)
- **Changed:** Initialized repository structure, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md`, `.env.example`, `.gitignore`, docs (`ARCHITECTURE.md`, `CONTRACTS.md`, `TASKS.md`, `PROGRESS.md`, `DECISIONS.md`), shared Pydantic v2 contracts and example JSON fixtures, fictional Delhi seed data (`8` hospitals, `4` ambulances, `MCI-104` scenario, `first_aid.json` with `TODO_VERIFIED_TEXT` placeholders only), empty backend/sim/frontend stubs, CI workflow (`pytest` + frontend build), and PR template. No feature logic implemented.
- **Left:** Team review and freeze of `T01` (including ADR-006 on partial-override clearing and confirming `POST /incidents/{id}/split`), inviting Pushpit and Attishay as collaborators on GitHub, then Phase 1 tasks `T02`–`T14`.
- **Problems:** `gh` CLI is not installed on this machine, so collaborator invites must be sent via GitHub UI or after installing/authenticating `gh`. Repo was created as public by Kartikey (not private).
