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
| study session | `POST /api/sessions` | logged here, sent to GoalPlanner as `study-feedback-1.0` |
| "move it" nudge | `POST /api/plan/defer` | GoalPlanner replan (task reported missed: scheduling conflict) |
| progress | `GET /api/progress` | computed here |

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

- **There is no Study & Accountability agent yet.** Session logging, streaks and nudges are a
  stand-in in `bridge.py`. It speaks GoalPlanner's StudyCoach feedback contract, so a real agent
  can replace it.
- State is kept in memory per browser (`X-Session-Id` in localStorage) and is lost on restart.
- Study availability isn't collected yet. Plans use `DEFAULT_CONSTRAINTS` (10 h/week, weekday
  evenings plus Saturday morning) and the browser's timezone.
- The LinkedIn URL field is not used: none of the agents import a user's own LinkedIn profile.
- GoalPlanner only has offline exercise recipes for ML, statistics, SQL, Python, research and
  writing. For other skills, e.g. Go or Kubernetes, it schedules "define a work sample" briefs
  and keeps the plan as a draft. The UI shows that note above the plan.
- Plan checkboxes are visual only. Marking a task complete in GoalPlanner requires evidence, and
  the UI doesn't collect it yet.
