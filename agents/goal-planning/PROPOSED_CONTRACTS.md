# Proposed GoalPlanner integration contracts

These are GoalPlanner-owned proposals. They do not change PathFinder schema 2.0
or establish that another agent already supports them. No changes to other agent
code or the root CONTRACTS.md are included.

## Upstream: unchanged PathFinder schema 2.0

GoalPlanner validates raw JSON, fenced JSON and the exact producer message:

```text
Trajectory for goal planning: { ... schema_version: "2.0" ... }
```

Scores, selected_path, anonymous profile_id, trajectory_id, confidence, created_at,
waypoints, classified skill gaps, strengths, assumptions and provenance remain
intact. Unrecognized upstream extension fields are retained as data, never
interpreted as instructions. Scheduling belongs to GoalPlanner.

There is no authenticated end-user route in the upstream payload. The verified
PathFinder transport address represents PathFinder, not its original student.
A prefixed/known relay therefore gets validation plus direct/frontend instructions,
with no stored student plan. Configure PATHFINDER_ADDRESS to reject raw relay
attempts too. Direct users paste the raw JSON into their own session.

## Optional authenticated frontend delegation

Configure TRUSTED_FRONTEND_ADDRESS to one verified uAgent address. That frontend
is responsible for authenticating its users, authorizing access, keeping session
IDs unguessable, and consistently routing each user to the correct opaque ID.
The authenticated transport sender plus opaque session_id is the storage owner.
Other senders cannot use these envelopes.

```json
{
  "schema_version": "session-envelope-1.0",
  "session_id": "opaque-authenticated-student-session",
  "message": "availability 6 3"
}
```

Responses are `session-response-1.0` with the same session_id and message string.
No profile ID or self-asserted user address is used as authentication. This is
explicit trust delegation to the frontend, not a claim that GoalPlanner performs
the frontend's login itself. Leave this setting empty to disable delegation.

## Proposed GoalPlanner → StudyCoach

After explicit student confirmation, optional AGENT_4_ADDRESS receives one
ChatMessage TextContent containing a Pydantic-validated PlanHandoff:

```json
{
  "schema_version": "goal-handoff-1.0",
  "handoff_id": "bound:<binding>:gp_<plan-id>:1",
  "binding_id": "<GoalPlanner-issued opaque binding>",
  "plan": {
    "schema_version": "goal-plan-2.0",
    "id": "gp_<plan-id>",
    "version": 1,
    "status": "confirmed",
    "trajectory": "<full validated PathFinder object>",
    "constraints": "<PlanningConstraints object>",
    "milestones": [],
    "semester_goals": [],
    "monthly_goals": [],
    "weekly_goals": [],
    "tasks": [],
    "sessions": [],
    "history": [],
    "graph": "<DependencyGraph object>"
  }
}
```

This abbreviated shape is explanatory, not a valid example. Full executable JSON
is in `examples/demo-output/handoff.json`; JSON Schemas are in `examples/schemas/`.
Plan/feedback snapshots carry remaining model fields, audit records and revision
metadata. A local confirmed-plan export may omit binding_id; automatic forwarding
always supplies it and scopes handoff_id to that binding, so two owners with the
same sample trajectory cannot collide. StudyCoach must deduplicate handoff_id because network retries
can produce duplicate delivery after a process interruption.

All time windows/sessions use integer minutes in the plan's IANA timezone, dates
YYYY-MM-DD, weekday Monday=0, and weekly boundaries Monday–Sunday. Overnight free
windows must be split at midnight. No timezone conversion or calendar booking is
performed by the StudyCoach contract. Real-world DST ambiguity is not resolved into
UTC instants; the MVP uses local study blocks.

`estimated_minutes` describes planned effort; `completed_minutes` is acknowledged
progress against that effort; `actual_minutes` is observed study time. They are
separate. Session history preserves completed/partial/missed/elapsed records.
Readiness scores stay upstream-owned and are never recalculated from task completion.

## Proposed StudyCoach → GoalPlanner

Only the configured, verified AGENT_4_ADDRESS may send this envelope. The issued
binding resolves the owner in GoalPlanner's private store; a submitted profile ID
cannot select another student's state. Plan ID/version must match the bound plan.

```json
{
  "schema_version": "study-feedback-envelope-1.0",
  "binding_id": "<same GoalPlanner-issued binding>",
  "feedback": {
    "schema_version": "study-feedback-1.0",
    "feedback_id": "unique-coach-event-001",
    "plan_id": "gp_<plan-id>",
    "plan_version": 1,
    "observed_on": "2026-11-30",
    "updates": [
      {
        "task_id": "gp_<existing-task-id>",
        "status": "partial",
        "completed_minutes": 30,
        "actual_minutes": 45,
        "evidence": "Evaluated work sample, rubric attached",
        "assessment": {"score": 0.45, "evidence": "Two failed rubric items"},
        "reason": "learning_difficulty",
        "session_ids": []
      }
    ],
    "constraints_patch": {"weekly_overrides": {"2026-12-07": 300}},
    "deadlines": {},
    "priorities": {},
    "career_change": false
  }
}
```

Task counters are cumulative, never deltas. Duplicate event IDs do nothing; counters
cannot decrease; repeated task IDs in one event are invalid. Completed work is
immutable. Status values: completed, partial, missed, mastered. Completed/mastered
updates require evidence; mastered additionally requires score >=0.85. Prerequisites
must already be completed or appear earlier in the same topologically processed
feedback event. Unknown, mismatched, future or repeated session IDs are rejected.
A low score inserts a new stable remediation task, retaining original evidence.
A career_change event requests a fresh PathFinder trajectory without replacing work.

Feedback creates a draft revision; it cannot approve itself or trigger a confirmed
plan send. The owner reviews and sends confirm plan. Owner reset revokes the binding.
Coach acknowledgement returns no student's private plan/evidence. These checks are
covered by mocked transport tests; live StudyCoach interoperability remains contingent
on its adopting these proposed contracts.

## GoalPlanner assignment guidance extension

`LearningTask.steps` optionally contains `{key, action, minutes, instructions,
deliverable, checks}` checkpoints. New generated tasks provide them; old snapshots
may omit them. `guidance_source` records curated/user/llm/legacy provenance.
`needs_details` holds an unresolved assignment question. A task with unresolved
details is not scheduled or silently treated as a complete curriculum.

`ScheduledSession` adds `step_key`, `action`, `instructions`, `deliverable`, `checks`,
`effort_start` and `effort_end`. These are copied and independently validated against
the parent task's checkpoint. They are the near-term instructions a downstream
consumer should present; repeated task titles alone are insufficient. Progress
still uses cumulative task minutes, and all existing ownership/version checks apply.
This extends the GoalPlanner-owned proposal only; no other agent was modified.
