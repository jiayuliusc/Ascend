# EvolvPath — shared data contracts

Versioned interfaces between agents. **Changing any of these is a breaking change for consumers**: bump `schema_version`, and update both the producer's and consumer's README. PathFinder (`agents/career-trajectory/README.md`) is the reference implementation and has the full field-level docs.

## 1. Career evidence → Career Trajectory agent (PathFinder)

**Producer:** LinkedIn Data Integration agent (Nic) — or the user directly.

PathFinder accepts four input shapes, all tolerant of missing fields (missing data becomes warnings and lower confidence, never an error):

| Input | How it arrives | Provenance assigned |
| --- | --- | --- |
| Legacy `alumni_history` JSON (`experiences`/`roles`/`positions`, `start_date`/`end_date`, `organisation` aliases OK) | text | `linkedin` (any JSON) |
| Canonical profile JSON (`"schema_version": "2.0"`) | text | `linkedin` |
| Résumé file — PDF, DOCX, TXT or JSON, **inline contents only** (a link is never fetched) | Chat Protocol `ResourceContent` | `resume` |
| Pasted career/résumé text | any message | `user` |

Canonical v2 profile (all fields optional; dates `YYYY-MM`, `YYYY`, `Mon YYYY` or `"present"`):

```json
{
  "schema_version": "2.0",
  "name": "optional", "headline": "optional", "location": "optional",
  "skills": ["SQL", "Python"],
  "education": [{"degree": "BSc", "field": "Bioinformatics", "school": "Northeastern", "end": "2019"}],
  "experiences": [{"title": "Data Analyst", "company": "Acme Labs", "start": "2019-07", "end": "2022-03",
                   "skills": ["SQL"], "achievements": ["Built models lifting forecast accuracy 23%"]}],
  "projects": [{"name": "Forecast toolkit", "description": "...", "skills": ["Python"]}],
  "certifications": [{"name": "CompTIA Data+", "issuer": "CompTIA", "year": "2024"}],
  "target_roles": ["Data Scientist"],
  "preferences": {"timeline_months": 12, "available_hours_per_week": 10,
                  "location": null, "remote_preference": null, "industries": []}
}
```

A sample payload for Nic's integration lives at `agents/career-trajectory/scripts/mock_linkedin.example.json`.

## 2. Career Trajectory → Goal Planning agent (schema 2.0)

**Producer:** PathFinder. **Trigger:** user says "plan my goals" (or taps **Plan my goals**); auto-forwarded when `AGENT_3_ADDRESS` is set on PathFinder. Sent as Chat Protocol `TextContent`; the JSON is also shown copy-ready to the user.

Required fields — **validated before sending; an invalid payload is never sent**:
`schema_version, trajectory_id, profile_id, target_role, scores, selected_path, waypoints, confidence, created_at`

Semantics both sides must honor:

- **Ownership split:** PathFinder owns outcomes, gaps and waypoints; the Goal Planning agent owns all scheduling. Schedule-like fields (`daily`/`weekly`/`schedule`) are rejected by validation.
- **Privacy:** no name/headline/location leaves PathFinder — only the anonymous `profile_id` (`anon-xxxxxxxx`).
- `scores`: `readiness`, `transferability`, `evidence_strength` = integers 0–100; `transition_difficulty` = `low|medium|high`; `confidence` = 0–1 (evidence quality, **not** probability of any outcome).
- `skill_gaps[]`: each has `skill`, `current_level`, `required_level`, `gap_type`, `priority`, `source`. Gap types:
  - `confirmed_gap` — real evidence exists but is below the requirement
  - `missing_evidence` — nothing on file either way (**not** inability)
  - `unverified` — only list-level/inferred support
- `waypoints[]`: `{"outcome", "target_horizon", "success_criteria"}` — outcome-first horizons like `"0-3 months"`, never dated schedules.
- Proficiency scale: 0 none, 1 awareness, 2 working, 3 proficient, 4 expert.
- Every number is deterministic scoring output (no LLM in the math) and reproducible for identical inputs + `as_of` date.

## 3. Agent identity & addressing

- Addresses are derived from each agent's `AGENT_SEED`: **one seed per agent, kept forever** (a new seed = a new identity).
- Cross-agent messages are Chat Protocol `ChatMessage`s sent with `ctx.send(address, …)`; the target address comes from that agent's env (e.g. `AGENT_3_ADDRESS`).
- A mailbox agent is only reachable while its process runs locally — plan the joint demo accordingly.

## 4. Contracts the web app consumes unchanged

The web app (`backend/`) calls each core in-process. It does **not** change these schemas; it only
adds fields in its own HTTP projection (§5).

| Contract | Producer → consumer | Required fields the backend relies on |
| --- | --- | --- |
| LinkedIn alumni result `schema_version: "1.0"` (`agents/linkedin-data/schema/alumni_result.schema.json`) | `find_usc_alumni` → backend | `source`, `query`, `stats.{matched, excluded, credits_used}`, `alumni[]`, `warnings[]` |
| PathFinder handoff `schema_version: "2.0"` (§2) | `trajectories.build_payload` → GoalPlanner `ingest_trajectory` | validated with `trajectories.validate_payload` before sending |
| `study-feedback-1.0` (`goal_planning.schemas.ProgressFeedback`) | backend → GoalPlanner `process_feedback` | `feedback_id, plan_id, plan_version, observed_on, updates[]` |

Feedback semantics the backend uses (agreed meaning, no schema change):

- `feedback_id` is derived from the browser's `clientRequestId` (`ui-` + sha256(session:request)[:20]), so a retried request is the same feedback and GoalPlanner's `processed_feedback` dedupes it.
- `completed_minutes` is **credited effort**, kept below `estimated_minutes` (`estimated - 1` at most) while status is `partial`. `actual_minutes` is the real cumulative effort and may reach or exceed the estimate. So a second 30-minute log on a 60-minute task is a valid `partial` update (credited 59, actual 60), not an invalid full-effort partial.
- Only `status: "completed"` with non-empty `evidence` (after prerequisites are complete) moves `completed_minutes` to the estimate. Completion never changes `actual_minutes`.
- `session_ids` lists a scheduled session only when the user picked that slot and its date is today or earlier (GoalPlanner rejects future sessions). Free/unlinked study sends no feedback.
- "Move it" sends `status: "missed"`, `reason: "scheduling_conflict"` for the earliest **overdue** planned task, with its still-scheduled overdue session IDs.
- `PlanningConstraints.max_active_skills_per_week` is an integer from 1–50 and defaults to 3 when omitted by older payloads. It limits distinct canonical skills in scheduled work across every milestone in each local Monday–Sunday week. Actual studied/fixed history consumes the same week's allowance; legacy history above the cap is preserved but no new skill may be introduced. Skill-bearing projects and reviews inherit their prerequisite skills. Required work that cannot fit remains in the task backlog and produces a warning and, when applicable, a deadline/capacity conflict.

**Open item for the GoalPlanner owner:** a public `record_effort` / `complete_task` operation would replace the `estimated - 1` convention. Until then the backend relies only on `PlanningService.execute(...)`.

**Open item for the PathFinder owner:** the alumni benchmark/pattern policy (usable profiles, minimum support, true median) currently lives in `backend/evidence.py` as the single interim implementation. When PathFinder exposes it publicly, the backend will call that and keep only the HTTP projection.

## 5. Ascend HTTP API (`ascend-http-1.1`, owner: web app)

Served by `backend/server.py`; frozen request/response fixtures in `backend/contracts/http/`,
checked by `backend/tests/test_contract_fixtures.py` (responses may **add** fields; removing or
retyping a frozen field fails the test). All requests carry `X-Session-Id` (random, stored in
`localStorage`). State is persisted per session in SQLite.

### Errors

Every intentional failure is `{"detail": "<safe message>", "error": {"code", "message", "retryable", "details"}}`.
`detail` stays a string for older clients. Known provider failures are never 500s:

| Status | `code` | When |
| --- | --- | --- |
| 402 | `provider_budget_exhausted` | SocialFetch credit cap (`BudgetExceeded`) or 402/insufficient credits |
| 502 | `provider_auth_failed` | SocialFetch 401/403 |
| 503 | `provider_not_configured` / `provider_unavailable` / `provider_rate_limited` / `provider_not_cached` | live mode without key, network or 5xx, 429, cache-only miss |
| 409 | `insufficient_alumni`, `insufficient_evidence`, `no_profile`, `no_plan`, `stale_plan`, `plan_replaced`, `stale_profile`, `plan_replace_requires_confirmation`, `task_completed`, `task_blocked`, `task_needs_details`, `prerequisites_incomplete`, `scheduled_session_done`, `timer_active`, `timer_not_active`, `request_conflict`, `feedback_rejected`, `nothing_due`, `state_conflict` | ordering, staleness, gating |
| 422 | `invalid_request`, `missing_target`, `unsupported_school`, `invalid_timezone`, `resume_unreadable`, `invalid_correction`, `task_details_invalid` (`details.fields`), `task_details_rejected`, `evidence_required`, `end_before_start`, `end_in_future`, `too_old`, `no_work`, `invalid_duration`, `invalid_reference`, `invalid_request_id` | validation |

O*NET failures degrade to the alumni benchmark with a warning (never an error).

### Endpoints (new fields marked +)

- `GET /api/health`: `ok, linkedin_mode, onet` + `socialfetch_configured, live, persistence, demo_school, contract`. Flags only; no provider is called.
- `GET /api/state` +: `revision, timezone, availability, demoSchool, form, profile, search, plan, timer, gates{review, alumni, path, plan, study}, archivedPlans`. The UI gates every navigation path, header links included, on `gates`.
- `POST /api/start` (multipart: `major, graduationYear, targetRole*, company*`, + `timezone` (IANA), `school` (must be USC or empty), `resume`; `linkedin` accepted and ignored): `alumni[], source, warnings[]` + `status, errors[], stats{matched, usableProfiles, excluded, creditsUsed}, query, canAnalyze, analysisReason, profile (review), profileWarnings`. `warnings` are retrieval diagnostics; `profileWarnings` are derived from the current profile version and refresh after corrections.
  - `status`: `ready` (≥2 usable histories, no fetch problems) · `partial` (records shown, some profiles unchecked or not usable) · `insufficient_data` (<2 usable histories) · `empty` (no records; warnings kept). Fatal provider errors are HTTP errors and change no state.
  - `alumni[]` keeps `id, firstName, graduationYear, school, roles, yearsToTarget` + `timeline[] {title, company, start, end, year, current, category, period, isTarget}, activities[], target, usable, missingSections`. No full names, URLs or headlines are returned or stored.
- `GET /api/alumni`: same shape as start (without `profile`), from retained session state.
- `GET /api/profile` +: `version, skills[] {name, level, tier, sources}, roles[] {index, title, company, start, end, achievements, provenance}, education[], warnings, corrections[], targetRole, company, school`.
- `POST /api/profile/corrections` +: `{profileVersion, addSkills?[{name, detail?}], removeSkills?[], roles?[{index?, title, company, start, end}], education?[]}`. Extra fields are rejected (no levels, scores or mastery). Added skills carry `mentioned` evidence from source `user`; edited roles get provenance `user_correction`. Invalidates analysis, route selection and any plan **without** logged work; a plan with work is kept and flagged `stale`.
- `GET /api/trajectories`: `trajectories[], benchmark, disclaimer` + `status, confirmable, blockReason, evidence, warnings, clarifyingQuestions, profileVersion, currentPlan{planId,pathId,hasWork,matchesContext}`. Empty alumni alone is not a blocker: a usable independent occupational benchmark yields explicitly labeled role-based routes; otherwise `status: insufficient_data`, an empty route list and an honest `blockReason` are returned.
  - Each trajectory: existing fields + `usableProfiles, skills.unknown, skillAssessments[] {skill, status: have|almost|missing|unknown, currentLevel, requiredLevel, gapType, evidence[], alumniSupport, source}, confidence, confirmable, evidenceBasis, isCurrentPlan`. Each skill appears in exactly one group. `isCurrentPlan` is computed from profile version, target role/company and chosen route; a reused `pathId` alone never matches, and legacy metadata missing the context fails closed.
  - `evidence`: `totalProfiles, usableProfiles, timing{median, n, min, max, excluded, uncertainty}, commonPriorRoles[], benchmarkProvider, benchmarkSource, benchmarkSkills, confidence, confidenceNote, linkedinSource`. The median is a true median of ≥2 finite non-negative values from usable histories, otherwise `null` with the reason.
- `POST /api/plan` `{pathId, timezone?, replace?}`: plan + `outcome: created|unchanged`. Same route + same profile version returns the existing plan unchanged (progress kept). Replacing a plan that has work requires `replace: true`; the old plan is archived and its logs keep their `planId`.
- `GET /api/plan`: existing fields (`planId, version, status, trajectory, readiness, gaps, milestones, weeklyGoals, dailyGoals, dailyLabel, notes`) + `tasks[], sessions[], questions[], changes[], confirmable, needsRefresh, timezone, today, asOf, pathId, stale, staleReason, availability`. `dailyGoals[]` add `scheduledSessionId, date, isToday, due, instructions, deliverable, checks, activeSkills`; `sessions[]` and `tasks[]` also expose `activeSkills`. `tasks[].state` ∈ `ready|in_progress|effort_logged|blocked|needs_details|completed`. Milestone `progress` counts **verified** completions only.
- `POST /api/plan/confirm`, `POST /api/plan/refresh` + `{planId, planVersion}`.
- `POST /api/plan/tasks/{taskId}/details` + `{planId, planVersion, deliverable, tools, checks[1-5]}`: user-provided task scope through GoalPlanner `decompose_goals(source="user")`. Field-level errors in `details.fields`.
- `POST /api/plan/tasks/{taskId}/complete` + `{clientRequestId, planId, planVersion, evidence (≥20 chars)}` → `{plan, unlocked[], replayed, feedbackId}`.
- `POST /api/timer` + `{kind: planned|free, planId?, planVersion?, taskId?, scheduledSessionId?, targetMinutes?}`; `GET /api/timer`; `POST /api/timer/pause|resume|discard {timerId}`. Elapsed time is computed on the server from timestamps minus paused time and stops at the target. The task is bound at start.
- `POST /api/sessions`: **`clientRequestId` is now required** (8–64 chars). Either `{timerId}` (duration from the server timer) or `{kind, startedAt, endedAt, planId?, planVersion?, taskId?, scheduledSessionId?, activeMinutes?}` (ISO timestamps with offset). Planned sessions validate every reference and commit the log and GoalPlanner feedback atomically. Response: `session, plan, warnings` + `replayed, feedbackId`. A retry with the same id returns the original result; the same id with a different body is 409 `request_conflict`.
- `POST /api/plan/defer` + optional `{planId, planVersion, clientRequestId}`.
- `GET /api/progress`: `weeklyHours, streak, dailyHours, sessions[], nudge` + `timezone, today, weekStart, adherence{dueSessions, dueMinutes, coveredMinutes, overdueSessions, overdue[], percent, dispositions, note}, freeMinutesThisWeek, linkedMinutesThisWeek, timer`. Days, weeks and streaks use the stored IANA timezone. `sessions[]` add `kind, localDate, planId, planVersion, taskId, scheduledSessionId, startedAt, endedAt, planLabel`. `dueMinutes` counts elapsed obligations of the current plan, capped per task at that task's estimate so a future replacement does not duplicate the original obligation. `coveredMinutes` allocates actual current-plan/task effort once, oldest due slot first, and is bounded by `dueMinutes`; free study, another plan, evidence-only completion and elapsed/missed/deferred/cancelled/superseded dispositions add no coverage. Deferral does not change coverage. `percent` is `null` with no due work and otherwise zero when no qualifying effort exists.

**Breaking change (HTTP only, both sides owned here):** `POST /api/sessions` no longer accepts the old `{goal, duration, taskId}` body. It needs `clientRequestId` plus timestamps or a timer, so retries are safe and end-before-start is impossible.
