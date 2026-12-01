# StudyCoach: Ascend Study & Accountability Agent

StudyCoach tracks study against the plan GoalPlanner made, tells the student where they
stand, and reports progress back so GoalPlanner can adapt. Its focus-tracking and stats
logic is adapted from [Tunnl](https://github.com/mewsmochi/Tunnl) (a macOS study monitor),
re-targeted from "what is on my screen" to "what did I plan vs. what did I do".

```
GoalPlanner plan ──► StudyCoach ◄── study sessions (UI timer, chat, live timer)
                        │  coverage · streaks · focus % · slipping tasks · nudges
                        └──► study-feedback-1.0 ──► GoalPlanner replans ──► Ascend UI
```

## Quick start

Python 3.12+ and uv.

```bash
cd agents/study-accountability
uv sync
uv run pytest -q                                   # 42 offline tests, incl. GoalPlanner contract tests
uv run python -m study_coach --plan tests/fixtures/handoff.json --today 2026-12-02 --time 22:00
```

The local chat works without keys. Try `review`, `log 40 on split: saved split.json`,
`move`, `start pomodoro`, `stop`, `persona stern`, `done 1: <evidence>`, `help`.

## In the Ascend app

`backend/bridge.py` imports this package in-process (like GoalPlanner) and routes the
Study screen to it: `POST /api/sessions`, `GET /api/progress`, `POST /api/plan/defer`, and
`POST /api/tasks/{id}/complete`. Responses keep the UI's existing `SessionResult`/`Progress`
shapes; `progress.insights` is an additive extension. `ASCEND_STUDY_ENGINE=standin` switches
back to the original stand-in. See `backend/tests/test_study_agent.py` for the end-to-end flow.

## LLM: OpenRouter for testing, ASI:One for the final

Commands are deterministic. Free-form messages ("I studied 40 minutes on the split task")
go to an OpenAI-compatible model that can only call StudyCoach tools, so every number in a
reply comes from code. A failed or timed-out model turn changes nothing.

```bash
cp .env.example .env
# testing:  LLM_PROVIDER=openrouter, OPENROUTER_API_KEY=..., OPENROUTER_MODEL=<any tool-calling model>
# final:    LLM_PROVIDER=asi1, ASI_ONE_API_KEY=...          (same as PathFinder and GoalPlanner)
uv run python -m study_coach --plan tests/fixtures/handoff.json --once "how am I doing this week?"
```

## Agentverse (mailbox agent)

```bash
# .env: AGENT_SEED=<unique, kept forever>  (python -c "import secrets; print(secrets.token_hex(32))")
uv run python agent.py          # or: uv run study-coach ; default port 8002 (PathFinder 8000, GoalPlanner 8001)
```

Open the Agent Inspector link printed at startup → **Connect** → **Mailbox**, sign in to
Agentverse, and keep the process running. The profile (`src/study_coach/PROFILE.md`) and
Chat Protocol manifest are published so ASI:One can route to it.

- **Students** chat directly: paste GoalPlanner's exported plan, then log/review/move. For a
  pasted plan StudyCoach replies with a ready-to-paste `feedback {...}` for GoalPlanner.
- **GoalPlanner forwarding**: set GoalPlanner's `AGENT_4_ADDRESS` to StudyCoach's address and
  StudyCoach's `GOAL_PLANNER_ADDRESS` to GoalPlanner's. Bound handoffs are stored per binding,
  and feedback for a bound plan goes back as `study-feedback-envelope-1.0`. StudyCoach never
  answers GoalPlanner in plain text (that would start a reply loop).
- **Reminders**: hourly check; at most one nudge per day between 9:00 and 21:00 local, only
  when the student is behind. `reminders off` disables them.

## How it works

| Module | Role |
| --- | --- |
| `plan.py`, `schemas.py` | Read GoalPlanner's `goal-handoff-1.0`/`goal-plan-2.0` into a small view (contract, not code import); StudyCoach's own JSON state |
| `tracker.py` | Tunnl's `FocusTracker` state machine, Pomodoro phases, and a session event log |
| `stats.py` | Tunnl's interval maths: durations, productivity, longest focus, distractions; weekly report |
| `accountability.py` | Planned-vs-done coverage, adherence, slipping tasks, attention areas, the nudge |
| `personas.py` | Tunnl's base/kind/stern wording, extended to plan-level messages |
| `feedback.py` | Builds `study-feedback-1.0` with GoalPlanner's rules checked locally |
| `service.py` | `StudyCoach`: the single API used by the backend, chat, LLM tools and CLI |
| `brain.py`, `cards.py`, `agent.py` | Commands + LLM tool loop, Chat Protocol replies, uAgent mailbox wrapper |

Key rules:
- **Cumulative counters.** A logged session stays *pending* until a synced plan lists the
  feedback id that carried it, and every update re-sends all pending time. Lost or stale
  messages can't double count or drop minutes.
- **Fresh session IDs.** GoalPlanner re-issues session ids when it replans. When "move it"
  must first flush study time, StudyCoach re-syncs between the two events (in-process) or
  omits session ids (over Agentverse).
- **Coverage.** A due session counts as done when at least half its minutes were logged
  that week. Focused minutes count as progress; focused + distracted count as actual time.

## Known limits

- No screen or webcam monitoring: an Agentverse agent can't see the student's machine.
  Distractions are self-reported in chat (`distracted by youtube`, `back`).
- A student chatting on Agentverse can't yet claim a plan GoalPlanner forwarded with a
  binding (GoalPlanner's binding is private by design). They paste the exported plan
  instead; the Ascend app links them automatically.
- State in the Ascend backend is in memory, like the rest of the backend.
