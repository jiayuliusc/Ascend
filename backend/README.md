# Ascend API

HTTP bridge between the UI (`Alumni Career Platform/`) and the agents. It calls each agent's
deterministic core in-process, so no Agentverse mailbox, agent seeds or LLM keys are needed.
The full HTTP contract is in [CONTRACTS.md §5](../CONTRACTS.md); frozen fixtures are in
`contracts/http/`.

| UI step | Endpoint | Agent |
| --- | --- | --- |
| start form (+ résumé) | `POST /api/start` | PathFinder résumé parser + LinkedIn data (`pathwise_linkedin`) |
| review | `GET /api/profile`, `POST /api/profile/corrections` | PathFinder profile (constrained user edits) |
| alumni | `GET /api/alumni` | retained result of the search above (status, stats, warnings) |
| pathfinder | `GET /api/trajectories` | PathFinder scoring + routes; alumni evidence policy in `evidence.py` |
| confirm path | `POST /api/plan` | PathFinder handoff (schema 2.0) → GoalPlanner |
| plan | `GET /api/plan`, `POST /api/plan/confirm`, `/refresh`, `/tasks/{id}/details` | GoalPlanner |
| study | `POST /api/timer…`, `POST /api/sessions` | persisted here; effort sent to GoalPlanner as `study-feedback-1.0` |
| evidence | `POST /api/plan/tasks/{id}/complete` | GoalPlanner completion (evidence + prerequisites) |
| "move it" | `POST /api/plan/defer` | GoalPlanner replan of the earliest overdue task |
| progress | `GET /api/progress` | StudyCoach insights plus timezone-aware persisted adherence |

## Run (one process)

```bash
cd backend
uv sync                                            # Python 3.12 or 3.13
uv run uvicorn server:app --port 8787              # single process: it owns the SQLite file
# in another terminal
cd "Alumni Career Platform" && pnpm install --frozen-lockfile && pnpm dev   # :8443, proxies /api → :8787
```

Don't use `--workers N`. A second process using the same database refuses to start.
`--reload` works because the reloader runs a single worker.

Progress is saved to `backend/.data/ascend.sqlite3` (git-ignored). It holds parsed profile
facts, anonymized alumni summaries (first name only), plan state and study logs. It never holds
raw résumé files or credentials. Override with `ASCEND_DB_PATH=/path/file.sqlite3`; set
`ASCEND_DB_PATH=off` for memory only. Delete the file to reset all local progress.

`VITE_USE_MOCKS=true` runs the UI against a static preview service with no backend. That is only
a visual preview. Acceptance testing uses `VITE_USE_MOCKS=false` against this server in mock mode.

## Tests (offline, hermetic)

```bash
PYTHON_DOTENV_DISABLED=1 PATHWISE_LINKEDIN_MODE=mock ONET_API_KEY= uv run pytest -q
```

`tests/conftest.py` forces mock mode, disables dotenv, blanks keys and points the cache and DB
at a temp folder, **even if your shell exports live settings**. Any socket, urllib or httpx
network call fails the test.

## Keys (all optional, see `.env.example`)

- **No keys (default):** alumni come from offline fixtures: the LinkedIn agent's mock fixtures
  plus backend-owned synthetic ones (`demo_fixtures/`). Supported demo searches:
  - "Software Engineer" at "Google" (2 alumni), at "Stripe" (1 alumni, too few to plan)
  - "Investment Banking Analyst" at "Goldman Sachs" (3 synthetic alumni, one with a 20-entry history)
  - anything else returns an empty result, with the warning kept.
- `PATHWISE_LINKEDIN_MODE=live` + `SOCIALFETCH_API_KEY`: real USC alumni searches. These spend
  credits, capped by `PATHWISE_MAX_CREDITS`. **Not exercised in this integration (unverified).**
- `ONET_API_KEY`: PathFinder benchmarks the role against O*NET. **Unverified here.** Without it,
  the skill bar comes from skills listed by ≥2 usable alumni histories (level capped at 3/4).
- `OPENROUTER_API_KEY`: enables richer, role-specific GoalPlanner task guidance. Set
  `OPENROUTER_MODEL` to any compatible OpenRouter model id (the example uses `openai/gpt-5.2`).
  An ASI:One/Agentverse key cannot be used as an OpenRouter key. Without this key, deterministic
  planning remains available.

## Setup checks

- `curl localhost:8787/api/health`: shows mode/configured flags only. It never calls a metered provider.
- Hero images: `pnpm check:assets` (also runs as part of `pnpm build`) fails if a PNG, JPG or MP4
  under `public/` is still a Git LFS pointer. Fix with `git lfs install && git lfs pull`.

## Known limitations

- StudyCoach provides accountability insights from the persisted plan and session log. The bridge
  remains the transactional owner of timers, logs and GoalPlanner feedback so retries and restarts
  cannot split state. The browser timer is manual and does not monitor other apps.
- Availability is a fixed, disclosed schedule (Mon/Wed/Fri 18:00–21:00, Sat 10:00–13:00, 10 h/week)
  in the user's timezone. Only the timezone is collected.
- USC only. One local server process. Sessions are keyed by a browser-generated id, not an account.
- GoalPlanner only has offline exercise recipes for ML, statistics, SQL, Python, research and
  writing. Other skills get "define a work sample" briefs, and specialist tasks wait for the user's
  details ("add details" on the task), so the plan often stays a **draft** while ready tasks can still be worked.
- Credited effort stays below the estimate until evidence is accepted (CONTRACTS.md §4).
