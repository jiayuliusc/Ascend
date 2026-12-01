# Ascend API

HTTP bridge between the UI (`Alumni Career Platform/`) and the agents. It calls each
agent's deterministic core in-process, so no Agentverse mailbox, agent seeds or LLM keys
are needed.

| UI step | Endpoint | Agent |
| --- | --- | --- |
| start form (+ résumé) | `POST /api/start` | PathFinder résumé parser + LinkedIn data (`pathwise_linkedin`) |
| alumni | `GET /api/alumni` | cached result of the search above |
| pathfinder | `GET /api/trajectories` | PathFinder scoring + trajectory options |
| confirm path | `POST /api/plan` | PathFinder handoff payload (schema 2.0) → GoalPlanner |
| plan | `GET /api/plan` | GoalPlanner |
| study session | `POST /api/sessions` | StudyCoach logs it → `study-feedback-1.0` → GoalPlanner |
| "move it" nudge | `POST /api/plan/defer` | StudyCoach reports the slipping task missed → GoalPlanner replans |
| progress | `GET /api/progress` | StudyCoach: hours, streak, nudge, plus `insights` (adherence, focus, slipping, next) |
| complete a task | `POST /api/tasks/{id}/complete` | StudyCoach (evidence required) → GoalPlanner unlocks dependent work |

## Run

```bash
cd backend
uv sync
uv run uvicorn server:app --reload --port 8787
# in another terminal
cd "Alumni Career Platform" && pnpm install && pnpm dev   # http://localhost:8443, proxies /api → :8787
uv run pytest -q   # offline end-to-end tests
```

Set `VITE_USE_MOCKS=true` to run the UI without this server, or `VITE_API_URL` if the API is on
another origin (then set `ASCEND_CORS_ORIGINS` here too).

## Keys (all optional, see `.env.example`)

- **No keys:** LinkedIn search uses the agent's bundled mock fixtures. Only a few queries match,
  e.g. "Software Engineer" at "Google" (2 alumni) or at "Stripe" (1 alumni).
- `PATHWISE_LINKEDIN_MODE=live` + `SOCIALFETCH_API_KEY`: real USC alumni searches. These spend
  credits, capped by `PATHWISE_MAX_CREDITS`, and are cached in `.cache/`.
- `ONET_API_KEY`: PathFinder benchmarks the role against O*NET. Without it, the bridge builds the
  skill benchmark from skills that recur among the matched alumni (required level capped at 3/4).

## Known gaps

- Study is handled by StudyCoach (`agents/study-accountability`). The original stand-in is still
  in `bridge.py` as a fallback: set `ASCEND_STUDY_ENGINE=standin`. `/api/health` reports which
  engine is running.
- State is kept in memory per browser (`X-Session-Id` in localStorage) and is lost on restart.
- Study availability isn't collected yet. Plans use `DEFAULT_CONSTRAINTS` (10 h/week, weekday
  evenings plus Saturday morning) and the browser's timezone.
- The LinkedIn URL field is not used: none of the agents import a user's own LinkedIn profile.
- GoalPlanner only has offline exercise recipes for ML, statistics, SQL, Python, research and
  writing. For other skills, e.g. Go or Kubernetes, it schedules "define a work sample" briefs
  and keeps the plan as a draft. The UI shows that note above the plan.
- Plan checkboxes are visual only. Task completion with evidence exists in the API
  (`POST /api/tasks/{id}/complete`) but the UI doesn't collect evidence yet.
