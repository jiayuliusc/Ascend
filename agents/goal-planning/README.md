# GoalPlanner — Ascend Goal Planning Agent

GoalPlanner turns a selected PathFinder career trajectory into hierarchical,
constraint-aware learning goals and an adaptive study schedule. All implementation
is self-contained in `agents/goal-planning/`; no other agent or root contract changes
are required.

## Quick start

Python 3.12+, uv, and the repository checkout are required.

```bash
cd agents/goal-planning
uv sync
uv run python -m goal_planning --trajectory examples/trajectory.json --constraints examples/constraints.json
```

This opens an offline local chat. The example trajectory was generated with the
actual PathFinder normalization, scoring, trajectory selection, and `build_payload`
pipeline; creation time is fixed for reproducible tests. No real APIs are used.

```text
show plan
explain <task_id printed in your plan>
replan 4 2
confirm plan
export plan
quit
```

`availability 6 3` is a convenience command for six hours/week over three evenly
spaced weekdays. It explicitly uses demonstration windows starting at 09:00.
Use `constraints {JSON}` for your actual free time instead. Minutes are integer
local-clock minutes since midnight: 1080 = 18:00. Weekdays are Monday=0…Sunday=6.
The CLI is session-local: export JSON before exiting if you need a saved artifact.
The mailbox agent persists per-owner state through `ctx.storage`.

```bash
uv run python -m goal_planning --trajectory examples/trajectory.json --constraints examples/constraints.json --export draft-plan.json
uv run python examples/demo.py
```

The reproducible demo writes `examples/demo-output/`: initial plan, progress
feedback, revised plan, validated handoff, and a readable demonstration report.
It shows confirmation versions 1→2, a missed task, a temporary reduction to five
hours next week, and stable task identifiers.

## Planning behavior

The hierarchy is career objective → long-term milestone → semester goal → monthly
objective → weekly deliverable → daily session. Stable task identifiers survive
replanning. Every task has a source waypoint, milestone, parent goal, measurable
success criteria, estimated effort, and separate actual effort/progress fields.
Every daily session links to its task and its actual calendar-week goal.
Long-term, semester and monthly goals remain coarse. Only the next 7–14 days have
scheduled sessions; no year-long daily task list is generated.

Input uses the unchanged PathFinder schema 2.0, including its exact
`Trajectory for goal planning: {JSON}` prefix. Confirmed gaps generate practice,
missing evidence generates diagnostics, and unverified skills generate portfolio
demonstrations. Existing strengths inform the project/assessment route without
repeating introductory tasks. Claimed proficiency can refine initial difficulty;
skipping work after planning requires assessment evidence, not a bare claim.

Offline decomposition uses a bounded set of skill-specific exercises. With OpenRouter,
the model refines pending task titles, descriptions, success criteria, effort,
resources and prerequisites into domain-specific work. IDs, source links and
completed evidence cannot be rewritten. Model output is Pydantic-validated;
missing prerequisites or cycles reject the entire proposed edit.

The graph uses Python `graphlib`: topological sorting, cycle/missing-ID rejection,
eligible/blocked tasks, independent parallel groups, and descendant importance.
The scheduler is single-student and schedules one session at a time; independent
tasks can be chosen in any valid order rather than executed simultaneously.

## Scheduling and priority assumptions

Initial priority is `(0.35R + 0.25G + 0.25U + 0.15D) / sqrt(H+1)`, where R/G/U/D
are normalized to 0–1 and H is remaining hours. Deadline urgency propagates to
prerequisites. Configurable preference, aging and user-priority bonuses are added.
Mandatory deadlines override heuristic order. These weights and initial effort
estimates are engineering assumptions, not empirically validated career models.

A deterministic greedy scheduler splits large tasks into sessions, obeys real
free windows, daily and Monday–Sunday weekly caps, unavailable dates, commitments,
maximum session duration, prerequisite finish order, explicit deadlines, exam
reductions, and a configurable buffer (default 15%). No session is placed before
the current local planning minute. Preference for study days, continuity and valid
old slots affects allocation after hard constraints. Integer minutes are used.

`Scheduler.generate(plan, today)` is the replacement boundary for a future
OR-Tools implementation. The independent validator checks model shape, hierarchy,
graph consistency, overlap, capacity, source links, session links and prerequisites.
A greedy shortfall is reported as a structured conflict with alternatives; it is
not a proof that every possible allocation is infeasible. Distant deadlines get an
optimistic capacity-bound check. Only a conflict-free draft can be confirmed.
No model-generated validation flag is trusted at confirmation.

## Constraints and adaptive feedback

Constraints support weekly capacity, weekday/date-specific free windows, daily
limits, preferred study days, maximum session length, timezone, career deadline,
academic semesters, exam periods, application/interview deadlines, commitments,
learning methods, claimed proficiency and temporary unavailable dates.
`weekly_overrides` keys must be Monday dates; a temporary reduction does not
silently replace baseline availability. Exam periods reduce each affected day's
capacity by an explicit percentage. Supplied academic periods must cover the
milestones/study dates; otherwise the agent asks for extended periods. If semester
dates are omitted, 16-week planning blocks are explicitly assumed.

Study feedback uses cumulative per-task effort counters and unique event IDs.
Duplicate feedback is idempotent, stale versions and unknown task/session IDs are
rejected, and completed work is immutable. Missed work is rescheduled with its
reported cause preserved. A duration-estimate issue increases the remaining
estimate; assessment <0.60 inserts targeted remediation. Evidenced mastery >=0.85
can skip redundant work after prerequisites are satisfied. Early completion
unlocks eligible future work. Career changes request a new PathFinder trajectory.

Effort-weighted completion updates `r = alpha*c + (1-alpha)*r_previous`, default
alpha 0.3. After three reported misses, future allocation is conservatively capped
at the estimated sustainable percentage (minimum 25%), with an explanation; the
student's declared availability remains unchanged. Conflicts, underestimated
durations, learning difficulty and personal reasons are distinguished. This is
capacity estimation, not a judgment about motivation.

Actual effort is recorded separately from planned effort. Reported sessions are
kept in history. Unscheduled actual effort consumes that day's/week's capacity
through an audit record; its unknown clock time is not invented. Old unreported
sessions become `elapsed`, never automatically `completed`. Partial progress
reduces remaining effort. Replanning changes drafts; `confirm plan` alone increments
the confirmed version and records meaningful changes. If time has elapsed beyond
reviewed sessions, a fresh draft must be reviewed before confirmation.

## OpenRouter / Agentverse

```bash
cp .env.example .env
# Add OPENROUTER_API_KEY and a unique persistent AGENT_SEED. Never share PathFinder's seed.
uv run python agent.py
# Equivalent: uv run goal-planning
```

Keep the same seed forever. Use port 8001 by default; PathFinder uses 8000.
OPENROUTER_MODEL defaults to `openai/gpt-5.2`. OpenRouter uses LangChain `create_agent` with
ChatOpenAI at `https://openrouter.ai/api/v1`, async HTTPX, a 10-second request timeout,
no automatic HTTP retries, a bounded tool loop, and a 45-second total turn timeout.
Imports and offline commands never require credentials. Missing keys produce an
explanation; timeouts/failures roll back that model run's changes. No secrets or
career payloads are logged.

The 13 tools are `ingest_trajectory`, `collect_constraints`, `generate_milestones`,
`decompose_goals`, `build_dependencies`, `rank_tasks`, `generate_schedule`,
`validate_schedule`, `process_feedback`, `replan_schedule`, `compare_scenarios`,
`explain_task`, and `confirm_plan`. Tools return JSON/errors. Model tools cannot
choose a user, send external messages, or approve their own plan. Chat acknowledgements
are sent first; manifests are published, and the model receives text plus detail cards.

Set AGENTVERSE_API_KEY for mailbox connection. After startup, use the printed
Agent Inspector link → Connect → Mailbox and sign in to Agentverse, or use the
local `/connect` endpoint with the token loaded privately from `.env`. Keep the
local process running. Verify the profile and Chat Protocol on the agent's
Agentverse page and try a natural-language prompt. Live registration
and live reasoning require credentials and are separate from the mocked tests.

Example prompts after ingesting a trajectory:

- “I have midterms next week and can only study five hours instead of ten.”
- “Why is this task important for my target career?”
- “Compare a six-month and twelve-month deadline.”
- “Make my schedule more project-oriented.”

## Scope, isolation and integration

Only GoalPlanner is implemented here. PathFinder and StudyCoach are unchanged.
See [PROPOSED_CONTRACTS.md](PROPOSED_CONTRACTS.md) for versioned proposals and
message examples; these do not amend the repository's upstream CONTRACTS.md.

Verified transport sender addresses own direct-user state. A PathFinder schema
2.0 handoff does not authenticate its original student: configured upstream
senders and prefixed relay messages are validated without creating a planning
session under that shared agent. Students paste raw JSON directly, or an
explicitly trusted frontend authenticates them and sends opaque session envelopes.
A self-declared profile_id never proves ownership.

Optional AGENT_4_ADDRESS forwards only validated confirmed plans. GoalPlanner
issues a binding to that owner and accepts feedback only from the configured
StudyCoach sender with that binding, plan ID and version. Reset revokes bindings.
The adapter deduplicates ChatMessage IDs and serializes each owner's updates.
A failed forward keeps progress and is retried on show plan. Cross-process exact-once
delivery is not guaranteed: downstream consumers must deduplicate handoff IDs.
This defines GoalPlanner's adapter only; StudyCoach must adopt the proposed schema
before live inter-agent feedback can be claimed to work.

## Verification and modules

```bash
uv run ruff check .
uv run pytest -q
```

Tests use actual upstream JSON, mocked LLM tool calls and in-memory transport.
No tests call OpenRouter or Agentverse. Domain code is under `src/goal_planning/`;
root module shims preserve `uv run python agent.py` and the requested module names.
`schemas/upstream` validate data; `decomposer/dependencies/prioritization/scheduler`
plan work; `replanner/service` process transactional updates; `brain/agent/cards`
provide reasoning, transport and presentation. No database, web server or shared
agent runtime is introduced.

Design references: [LangChain planning agents](https://www.langchain.com/blog/planning-agents),
[OR-Tools scheduling](https://developers.google.com/optimization/scheduling),
[HTN goal decomposition](https://ijcai.org/proceedings/2016/429),
[Motion](https://www.usemotion.com/features/ai-task-manager),
[Reclaim](https://reclaim.ai/), and [Roadmap.sh](https://roadmap.sh/roadmaps).
These inform separation of reasoning, decomposition and deterministic scheduling;
no proprietary implementation or extra scheduling infrastructure is copied.

## Concrete assignments and guided work

The local planner now supplies skill-specific exercise briefs for machine learning,
statistics, SQL, Python, stakeholder/user research and writing. Recipes are keyed
to the incoming skill/waypoint, not hardcoded career titles. Existing skill levels
select introductory versus applied work; demonstrated strengths do not generate
redundant introductory courses. Recipes are starter exercises, not evidence that
a student has reached expert proficiency or finished the full career transition.

Each task has validated `steps`: an action, integer effort, numbered instructions,
a named output, and observable completion checks. Checkpoint minutes sum to the
task estimate. The scheduler splits at checkpoint boundaries, records effort
positions, and puts the appropriate action/output/checks on each session. Partial
progress resumes the remaining checkpoint; finished checkpoints are not restarted.
Examples include saving train/test IDs, computing held-out baseline RMSE, recording
a bootstrap interval, writing a checked join query, or revising an interview guide.

At the local `>` prompt:

```text
next
task <assignment_id>
progress <assignment_id> 40 45: Saved the work sample; rubric still pending
complete <assignment_id>: Saved the artifact and checked every assignment criterion
```

`next` shows instructions, purpose, output and completion checks for the next work
block. `task` shows the entire assignment. Progress counters are cumulative:
completed_minutes means acknowledged progress against the estimate, while
actual_minutes means observed study time. `complete` refers to the entire
assignment, not just one 15-minute session; it records self-reported evidence and
does not fabricate study time or update PathFinder readiness scores. These are
GoalPlanner progress controls, not an implementation of StudyCoach's grading.

Edit a pending assignment with `task details [JSON proposals]`, using the existing
ID, estimated_minutes and explicit steps. LLM edits use the same validated structure;
changing a vague title alone is rejected. Task IDs and career source links stay
fixed. The full OpenRouter refinement path still requires a key; offline recipes and
structured editing work without one. Validation checks structure and consistency,
not the truth of every model-generated statement.

Synthetic CSV/SQL/scenario fixtures are bundled in `examples/materials/` so the
sample assignments have actual inputs. They are original practice materials,
not LinkedIn data, real participant findings, validated proficiency benchmarks,
or guarantees of real-world portfolio value. The fixture notes include SQL totals.
Official technique references appear on supported assignments. No network fetches
or learner-library installation are needed to generate the plan.

For an unsupported skill, GoalPlanner offers a work-sample scoping brief, asks for
a concrete artifact/tools, and leaves specialist project work unscheduled until
valid task details are provided. It does not invent a specialist curriculum from
the job title. This is the main remaining coverage limit of the offline planner.
