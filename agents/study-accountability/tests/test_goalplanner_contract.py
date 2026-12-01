"""Contract tests: every feedback event StudyCoach builds must be accepted by GoalPlanner.

Uses GoalPlanner's real Pydantic models and ``process_feedback`` on the real demo
handoff. StudyCoach itself never imports goal_planning.
"""

from datetime import date

import pytest
from conftest import ML_SPLIT

gp = pytest.importorskip("goal_planning.schemas")
from goal_planning.replanner import process_feedback  # noqa: E402

MON, TUE, WED = date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)


def _apply(plan, events, today):
    for event in events:
        feedback = gp.ProgressFeedback.model_validate(event)
        plan = process_feedback(plan, feedback, today)
    return plan


def _confirm(plan):
    """What GoalPlanner's confirm_plan does to the parts StudyCoach reads."""
    return plan.model_copy(update={"status": "confirmed", "version": plan.version + 1})


@pytest.fixture()
def gp_plan(handoff):
    return gp.PlanHandoff.model_validate(handoff).plan


def test_progress_is_accepted_and_reflected(coach, gp_plan):
    coach.log_session(goal="split", minutes=50, today=MON, task_id=ML_SPLIT)
    events = coach.progress_feedback(MON)
    assert len(events) == 1
    update = events[0]["updates"][0]
    assert update["status"] == "partial" and update["completed_minutes"] == 50
    assert update["session_ids"] == ["gp_42aa28a1894b3d77"]  # the 45-min Monday session
    new = _apply(gp_plan, events, MON)
    task = next(t for t in new.tasks if t.id == ML_SPLIT)
    assert task.completed_minutes == 50 and task.actual_minutes == 50
    coach.sync_plan(_confirm(new).model_dump(mode="json"))
    assert not any(r.pending for r in coach.state.records)
    assert coach.progress_feedback(MON) == []  # nothing new to send


def test_cumulative_counters_survive_a_lost_message(coach, gp_plan):
    coach.log_session(goal="a", minutes=20, today=MON, task_id=ML_SPLIT)
    coach.progress_feedback(MON)  # pretend this one was lost in transit
    coach.log_session(goal="b", minutes=25, today=MON, task_id=ML_SPLIT)
    events = coach.progress_feedback(MON)
    assert events[0]["updates"][0]["completed_minutes"] == 45
    new = _apply(gp_plan, events, MON)
    assert next(t for t in new.tasks if t.id == ML_SPLIT).completed_minutes == 45


def test_partial_never_reaches_estimate(coach, gp_plan):
    coach.log_session(goal="a", minutes=300, today=MON, task_id=ML_SPLIT)
    events = coach.progress_feedback(MON)
    assert events[0]["updates"][0]["completed_minutes"] == 209
    _apply(gp_plan, events, MON)


def test_completion_with_evidence(coach, gp_plan):
    coach.log_session(goal="a", minutes=200, today=MON, task_id=ML_SPLIT)
    events = coach.complete_task(ML_SPLIT, "Saved split.json, data_audit.txt and the baseline RMSE report", MON)
    new = _apply(gp_plan, events, MON)
    task = next(t for t in new.tasks if t.id == ML_SPLIT)
    assert task.status == "completed" and task.actual_minutes == 200


def test_mastery_skips_task(coach, gp_plan):
    events = coach.complete_task(ML_SPLIT, "Passed the split/baseline rubric on first attempt", MON, score=0.9)
    assert events[0]["updates"][0]["status"] == "mastered"
    new = _apply(gp_plan, events, MON)
    assert next(t for t in new.tasks if t.id == ML_SPLIT).status == "skipped"


def test_defer_reports_missed_sessions_and_goalplanner_reschedules(coach, gp_plan):
    events = coach.defer(WED, 22 * 60)
    update = events[-1]["updates"][0]
    assert update["task_id"] == ML_SPLIT and update["status"] == "missed"
    assert len(update["session_ids"]) == 5 and update["reason"] == "scheduling_conflict"
    new = _apply(gp_plan, events, WED)
    assert new.missed_count == gp_plan.missed_count + 5
    assert any(h.status == "missed" for h in new.history)


def test_defer_flushes_pending_progress_first(coach, gp_plan):
    """In-process: the coach applies each step and re-syncs, so fresh session ids are used."""
    coach.log_session(goal="a", minutes=30, today=TUE, task_id=ML_SPLIT)
    state = {"plan": gp_plan}

    def apply(event):
        state["plan"] = _apply(state["plan"], [event], WED)
        return state["plan"].model_dump(mode="json")

    events = coach.defer(WED, 22 * 60, apply=apply)
    assert [e["updates"][0]["status"] for e in events] == ["partial", "missed"]
    task = next(t for t in state["plan"].tasks if t.id == ML_SPLIT)
    assert task.completed_minutes == 30
    assert not any(r.pending for r in coach.state.records)


def test_defer_without_resync_omits_session_ids(coach, gp_plan):
    """Over Agentverse the coach can't re-read the plan between the two events."""
    coach.log_session(goal="a", minutes=30, today=TUE, task_id=ML_SPLIT)
    events = coach.defer(WED, 22 * 60)
    assert events[-1]["updates"][0]["session_ids"] == []
    new = _apply(gp_plan, events, WED)
    assert next(t for t in new.tasks if t.id == ML_SPLIT).completed_minutes == 30


def test_envelope_requires_binding(coach, handoff):
    from study_coach import CoachError

    coach.log_session(goal="a", minutes=20, today=MON, task_id=ML_SPLIT)
    event = coach.progress_feedback(MON)[0]
    with pytest.raises(CoachError):
        coach.envelope(event)
    coach.state.binding_id = "b" * 32
    env = gp.FeedbackEnvelope.model_validate(coach.envelope(event))
    assert env.feedback.feedback_id == event["feedback_id"]


def test_rejection_handling(coach):
    coach.log_session(goal="a", minutes=20, today=MON, task_id=ML_SPLIT)
    fid = coach.progress_feedback(MON)[0]["feedback_id"]
    coach.acknowledge(fid, False, "Feedback version is stale; request the current confirmed plan")
    assert coach.state.records[0].pending  # retried with the next plan
    coach.acknowledge(fid, False, "Completed work is immutable")
    assert not coach.state.records[0].pending


def test_back_to_back_updates_without_resync_are_all_accepted(coach, gp_plan):
    """Over Agentverse the plan isn't re-synced between updates: no session may be reported twice."""
    coach.log_session(goal="a", minutes=50, today=MON, task_id=ML_SPLIT)
    first = coach.progress_feedback(MON)
    coach.log_session(goal="b", minutes=20, today=MON, task_id=ML_SPLIT)
    second = coach.progress_feedback(MON)
    moved = coach.defer(WED, 22 * 60)
    events = [*first, *second, *moved]
    ids = [x for e in events for u in e["updates"] for x in u["session_ids"]]
    assert len(ids) == len(set(ids))
    new = _apply(gp_plan, events, WED)
    assert next(t for t in new.tasks if t.id == ML_SPLIT).completed_minutes == 70


def test_compacted_outbox_is_accepted(coach, gp_plan):
    from study_coach.feedback import compact

    coach.log_session(goal="a", minutes=50, today=MON, task_id=ML_SPLIT)
    events = coach.progress_feedback(MON)
    coach.log_session(goal="b", minutes=20, today=MON, task_id=ML_SPLIT)
    events += coach.progress_feedback(MON)
    events += coach.defer(WED, 22 * 60)
    box = compact(events)
    assert [e["updates"][0]["status"] for e in box] == ["partial", "missed"]
    assert box[0]["updates"][0]["completed_minutes"] == 70
    assert box[0]["updates"][0]["session_ids"] == ["gp_42aa28a1894b3d77"]
    new = _apply(gp_plan, box, WED)
    assert next(t for t in new.tasks if t.id == ML_SPLIT).completed_minutes == 70
