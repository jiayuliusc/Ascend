from datetime import date, timedelta

import pytest

from goal_planning.replanner import process_feedback, replan_schedule
from goal_planning.schemas import ProgressFeedback

TODAY = date(2026, 11, 30)


def feedback(plan, **patch):
    data = {
        "feedback_id": "event-1",
        "plan_id": plan.id,
        "plan_version": plan.version,
        "observed_on": TODAY.isoformat(),
        "updates": [],
    }
    data.update(patch)
    return ProgressFeedback.model_validate(data)


def test_completed_preservation_and_partial_effort(plan):
    task = plan.tasks[0]
    update = {
        "task_id": task.id,
        "status": "partial",
        "completed_minutes": 30,
        "actual_minutes": 40,
    }
    partial = process_feedback(plan, feedback(plan, updates=[update]), TODAY)
    assert partial.tasks[0].remaining == 30
    update.update(
        status="completed",
        completed_minutes=task.estimated_minutes,
        actual_minutes=80,
        evidence="Evaluated diagnostic artifact",
    )
    done = process_feedback(
        partial, feedback(partial, feedback_id="event-2", updates=[update]), TODAY
    )
    future = replan_schedule(done, TODAY + timedelta(days=7), {"weekly_minutes": 120})
    assert future.tasks[0].evidence == "Evaluated diagnostic artifact"
    assert future.tasks[0].actual_minutes == 80
    assert all(s.task_id != task.id for s in future.sessions)
    assert done.version == future.version  # revisions increment only on confirmation


def test_duplicate_feedback_idempotent(plan):
    event = feedback(
        plan,
        updates=[
            {"task_id": plan.tasks[0].id, "status": "missed", "reason": "scheduling_conflict"}
        ],
    )
    result = process_feedback(plan, event, TODAY)
    assert process_feedback(result, event, TODAY) == result
    assert result.performance == 0.7
    assert result.missed_count == 1
    assert "scheduling_conflict" in " ".join(result.changes)
    assert plan.missed_count == 0


def test_remediation_inserted_without_cycles(plan):
    update = {
        "task_id": plan.tasks[0].id,
        "status": "partial",
        "completed_minutes": 10,
        "actual_minutes": 20,
        "assessment": {"score": 0.4, "evidence": "Rubric: failed two of three criteria"},
    }
    result = process_feedback(plan, feedback(plan, updates=[update]), TODAY)
    rem = next(t for t in result.tasks if t.category == "remediation")
    assert rem.id in result.tasks[0].prerequisites
    assert rem.id in result.graph.eligible
    assert len(plan.tasks) + 1 == len(result.tasks)


def test_mastery_requires_evidence(plan):
    update = {"task_id": plan.tasks[0].id, "status": "mastered", "evidence": "Demonstrated skill"}
    with pytest.raises(ValueError, match="Mastery"):
        process_feedback(plan, feedback(plan, updates=[update]), TODAY)
    update["assessment"] = {"score": 0.95, "evidence": "Passed evaluated work sample rubric"}
    result = process_feedback(plan, feedback(plan, updates=[update]), TODAY)
    assert result.tasks[0].status == "skipped"


def test_updated_deadline_availability_and_stale_event(plan):
    event = feedback(
        plan, constraints_patch={"weekly_minutes": 120}, deadlines={plan.tasks[0].id: "2026-12-02"}
    )
    result = process_feedback(plan, event, TODAY)
    assert result.constraints.weekly_minutes == 120
    assert result.tasks[0].deadline == date(2026, 12, 2)
    with pytest.raises(ValueError, match="stale"):
        process_feedback(plan, feedback(plan, plan_version=999), TODAY)
    with pytest.raises(ValueError, match="PathFinder"):
        process_feedback(plan, feedback(plan, career_change=True), TODAY)


def test_missed_session_retains_history_and_moves_work(plan):
    session = plan.sessions[0]
    event = feedback(
        plan,
        observed_on=session.date.isoformat(),
        updates=[
            {
                "task_id": session.task_id,
                "status": "missed",
                "session_ids": [session.id],
                "reason": "duration_estimate",
            }
        ],
    )
    result = process_feedback(plan, event, session.date)
    assert any(s.id == session.id and s.status == "missed" for s in result.history)
    assert result.tasks[0].estimated_minutes > plan.tasks[0].estimated_minutes
    assert result.tasks[0].remaining > 0


def test_no_feedback_task_injection(plan):
    with pytest.raises(ValueError, match="unknown"):
        process_feedback(
            plan,
            feedback(plan, updates=[{"task_id": "other-user-task", "status": "missed"}]),
            TODAY,
        )


def test_repeated_misses_reduce_future_allocation_without_motivation_assumption(plan):
    result = plan
    for i in range(3):
        event = feedback(
            result,
            feedback_id=f"miss-{i}",
            updates=[
                {"task_id": result.tasks[0].id, "status": "missed", "reason": "scheduling_conflict"}
            ],
        )
        result = process_feedback(result, event, TODAY)
    assert result.performance == pytest.approx(0.343)
    assert result.sustainable_percent == 34
    assert any("34%" in change for change in result.changes)
    assert result.constraints.weekly_minutes == plan.constraints.weekly_minutes


def test_completed_task_cannot_be_revoked_by_feedback(plan):
    event = feedback(
        plan,
        updates=[
            {
                "task_id": plan.tasks[0].id,
                "status": "completed",
                "evidence": "Diagnostic rubric and reviewed artifact",
                "actual_minutes": 60,
            }
        ],
    )
    done = process_feedback(plan, event, TODAY)
    with pytest.raises(ValueError, match="immutable"):
        process_feedback(
            done,
            feedback(
                done,
                feedback_id="revoke",
                updates=[{"task_id": done.tasks[0].id, "status": "missed"}],
            ),
            TODAY,
        )
