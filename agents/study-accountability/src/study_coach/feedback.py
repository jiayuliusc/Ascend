"""Build GoalPlanner's ``study-feedback-1.0`` events from StudyCoach's records.

Contract (agents/goal-planning/PROPOSED_CONTRACTS.md, "StudyCoach -> GoalPlanner"):

* Counters are cumulative per task, never deltas. Cumulative = GoalPlanner's last known
  counters + everything StudyCoach logged that GoalPlanner has not reflected yet. Because
  of that, re-sending after a lost or stale message can never double count.
* ``partial`` may not reach the estimate; ``completed``/``mastered`` need evidence;
  ``mastered`` needs an assessment score >= 0.85; ``missed`` may not add progress.
* ``session_ids`` retire scheduled sessions on or before ``observed_on`` that belong to
  that task and are still open. Each id is used at most once.

These builders validate the same rules locally so a bad event is caught here with a
clear message instead of being rejected by GoalPlanner.
"""

from __future__ import annotations

import json
import uuid
from datetime import date

from .accountability import coverage, pending_minutes
from .schemas import CoachState, PlanView

SCHEMA = "study-feedback-1.0"
ENVELOPE = "study-feedback-envelope-1.0"
REASONS = ("scheduling_conflict", "duration_estimate", "learning_difficulty", "health_or_personal", "unspecified")


class FeedbackError(ValueError):
    """Feedback that GoalPlanner would refuse. Message is user-safe."""


def new_id() -> str:
    return f"sc-{uuid.uuid4().hex[:16]}"


def _event(plan: PlanView, today: date, updates: list[dict]) -> dict:
    return {
        "schema_version": SCHEMA,
        "feedback_id": new_id(),
        "plan_id": plan.plan_id,
        "plan_version": plan.version,
        "observed_on": today.isoformat(),
        "updates": updates,
    }


def _attach(plan: PlanView, task_id: str, today: date, budget: float, used: set[str]) -> list[str]:
    """Open sessions of this task up to today that the logged minutes cover (>= half each)."""
    ids = []
    for s in plan.sessions:
        if s.task_id != task_id or not s.open or s.date > today or s.id in used:
            continue
        if budget < s.minutes / 2:
            break
        budget -= s.minutes
        ids.append(s.id)
        used.add(s.id)
    return ids


def progress_update(state: CoachState, task_id: str, today: date, used: set[str]) -> dict | None:
    plan = state.plan
    task = plan.task(task_id)
    focused, actual = pending_minutes(state, task_id)
    if task is None or task.done or (focused == 0 and actual == 0):
        return None
    completed = min(task.completed_minutes + focused, task.estimated_minutes - 1)
    return {
        "task_id": task.id,
        "status": "partial",
        "completed_minutes": max(completed, task.completed_minutes),
        "actual_minutes": task.actual_minutes + actual,
        "session_ids": [] if state.awaiting_sync else _attach(plan, task.id, today, focused, used),
    }


def progress_event(state: CoachState, today: date) -> dict | None:
    """One event carrying every task with unreflected study time."""
    if state.plan is None:
        return None
    used: set[str] = set()
    task_ids = sorted({r.task_id for r in state.records if r.pending})
    updates = [u for tid in task_ids if (u := progress_update(state, tid, today, used))]
    return _event(state.plan, today, updates) if updates else None


def completion_event(state: CoachState, task_id: str, evidence: str, today: date, score: float | None = None) -> dict:
    plan = state.plan
    task = plan.task(task_id) if plan else None
    if task is None:
        raise FeedbackError("That task isn't in your current plan.")
    if task.done:
        raise FeedbackError("That task is already complete.")
    evidence = (evidence or "").strip()
    if len(evidence) < 10:
        raise FeedbackError("Say what you produced (at least a sentence), e.g. the file or result, so it counts as evidence.")
    blocked = [plan.task(p).label for p in task.prerequisites if plan.task(p) and not plan.task(p).done]
    if blocked:
        raise FeedbackError("Finish the prerequisite first: " + ", ".join(blocked))
    if score is not None and not 0 <= score <= 1:
        raise FeedbackError("Score must be between 0 and 1.")
    mastered = score is not None and score >= 0.85
    focused, actual = pending_minutes(state, task_id)
    update = {
        "task_id": task.id,
        "status": "mastered" if mastered else "completed",
        "completed_minutes": task.estimated_minutes,
        "actual_minutes": task.actual_minutes + actual,
        "evidence": evidence[:4000],
        "session_ids": [] if state.awaiting_sync else _attach(plan, task.id, today, focused, set()),
    }
    if score is not None:
        update["assessment"] = {"score": score, "evidence": evidence[:2000]}
    return _event(plan, today, [update])


def missed_event(state: CoachState, task_id: str, today: date, now_minute: int, reason: str, attach: bool = True) -> dict:
    """Report a task as missed so GoalPlanner reschedules it.

    Counters stay unchanged (a miss adds no progress). Any unreflected study time on the
    task must be sent first in its own event: see ``StudyCoach.defer``. ``attach=False``
    omits session ids, for when the plan view may be outdated (GoalPlanner re-issues
    session ids whenever it replans).
    """
    if reason not in REASONS:
        reason = "unspecified"
    plan = state.plan
    task = plan.task(task_id) if plan else None
    if task is None or task.done:
        raise FeedbackError("Nothing pending to move.")
    focused, actual = pending_minutes(state, task_id)
    session_ids: list[str] = []
    if attach and not state.awaiting_sync:
        cov = coverage(plan, state.records, today, now_minute)
        session_ids = [s.id for s in cov["uncovered"] if s.task_id == task_id]
    return _event(
        plan,
        today,
        [
            {
                "task_id": task.id,
                "status": "missed",
                "completed_minutes": min(task.completed_minutes + focused, task.estimated_minutes - 1)
                if focused
                else task.completed_minutes,
                "actual_minutes": task.actual_minutes + actual,
                "reason": reason,
                "session_ids": session_ids,
            }
        ],
    )


def compact(events: list[dict]) -> list[dict]:
    """Merge queued events before a manual hand-over to GoalPlanner.

    Counters are cumulative, so a later ``partial`` update for a task supersedes an earlier
    one; the earlier update's session ids move to the later one. Order is preserved and
    every other status (completed, mastered, missed) is kept as is.
    """
    out = [json.loads(json.dumps(e)) for e in events]
    for i, event in enumerate(out):
        keep = []
        for u in event["updates"]:
            later = next(
                (v for e in out[i + 1 :] for v in e["updates"] if v["task_id"] == u["task_id"] and v["status"] == "partial"),
                None,
            )
            if u["status"] == "partial" and later is not None:
                later["session_ids"] = [*u.get("session_ids", []), *[x for x in later.get("session_ids", []) if x not in u.get("session_ids", [])]]
            else:
                keep.append(u)
        event["updates"] = keep
    return [e for e in out if e["updates"]]


def envelope(binding_id: str, event: dict) -> dict:
    return {"schema_version": ENVELOPE, "binding_id": binding_id, "feedback": event}
