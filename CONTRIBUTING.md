# Contributing to Golden Hour

The single source of truth for rules, ownership, and workflow is [`AGENTS.md`](AGENTS.md). This is the quick contributor guide.

## 1. Before Writing Any Code
Never edit directly on `main`. Always start from the latest `main` and create a task branch first:

```bash
git checkout main
git pull
git checkout -b <yourname>/<task-id>-short-title
```

Examples:
- `pushpit/T05-rest-ws-state`
- `attishay/T08-gemini-intake`
- `kartikey/T03-start-triage`

## 2. Scope & Ownership
- Take **one** task from [`docs/TASKS.md`](docs/TASKS.md) owned by you whose dependencies are done.
- Edit only folders you own (see table in [`AGENTS.md`](AGENTS.md)).
- Any change under `contracts/` requires approval from **Kartikey, Pushpit, and Attishay**.

## 3. Commits & Pull Requests
- Commit format: `TXX: short imperative summary` (e.g., `T03: add START triage rules`).
- Run tests (`pytest` / `cd frontend && npm run build`) and include real output in the PR.
- Append an entry to [`docs/PROGRESS.md`](docs/PROGRESS.md).
- Push your branch (`git push -u origin <branch>`), open a PR using the template, and **STOP**.
- **Merge rule:** Pushpit and Attishay must **not** self-merge or push to `main`. **Kartikey reviews and merges** their PRs. Pushpit or Attishay reviews Kartikey's own PRs before merge.

## 4. Never
- Commit `.env`, secrets, real PII/Aadhaar, or media files (see [`docs/DATA_POLICY.md`](docs/DATA_POLICY.md)).
- Write or edit medical advice in `data/first_aid.json` using an AI agent.
- Run `git push --force` or `git push origin main`.
