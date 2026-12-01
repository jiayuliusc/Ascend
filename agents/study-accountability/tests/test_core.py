"""Plan ingestion, Tunnl-derived tracker/stats, and accountability rules."""

import json
from datetime import date

import pytest
from conftest import COMPARE, ML_SPLIT, STATS_DONE

from study_coach import CoachError, StudyCoach, parse_plan
from study_coach.personas import message
from study_coach.plan import PlanError
from study_coach.schemas import StudyEvent
from study_coach.stats import durations, longest_focus, productivity, streak, summarize
from study_coach.tracker import FocusTracker, pomodoro_phase

MON, TUE, WED = date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)


# ------------------------------------------------------------------ plan ingestion


def test_parse_handoff(handoff):
    view, meta = parse_plan(handoff)
    assert view.plan_id == handoff["plan"]["id"] and view.version == 2
    assert meta["handoff_id"] == handoff["handoff_id"]
    assert len(view.tasks) == 6 and len(view.sessions) == 15
    assert view.timezone == "America/Los_Angeles"


def test_parse_fenced_json_string(handoff):
    view, _ = parse_plan("here you go\n```json\n" + json.dumps(handoff) + "\n```")
    assert view.version == 2


def test_rejects_unconfirmed_handoff(handoff):
    handoff["plan"]["status"] = "draft"
    with pytest.raises(PlanError):
        parse_plan(handoff)


def test_backend_may_track_draft_plan(handoff):
    plan = dict(handoff["plan"], status="draft")
    view, _ = parse_plan(plan, require_confirmed=False)
    assert view.status == "draft"


def test_duplicate_handoff_is_idempotent(coach, handoff):
    assert coach.sync_plan(handoff) == ["This plan revision was already received."]


# ------------------------------------------------------------------ Tunnl logic


def test_focus_tracker_grace_and_repeat():
    t = FocusTracker(grace_seconds=10, repeat_seconds=30)
    assert t.update("Code", "allowed", 0) is None
    assert t.update("reddit", "distracting", 1) == "drifting"
    assert t.update("reddit", "distracting", 5) is None
    assert t.update("reddit", "distracting", 11) == "distracted"
    assert t.update("reddit", "distracting", 30) is None
    assert t.update("reddit", "distracting", 41) == "still_distracted"
    assert t.update("Code", "allowed", 42) == "refocused"
    assert t.update("x", "neutral", 43) is None


def test_pomodoro_phase():
    assert pomodoro_phase(0, 25, 5, 4) == ("work", 1, 1500)
    assert pomodoro_phase(25 * 60, 25, 5, 4)[0] == "break"
    assert pomodoro_phase(30 * 60, 25, 5, 4)[:2] == ("work", 2)
    assert pomodoro_phase(4 * 30 * 60, 25, 5, 4)[0] == "done"


def _ev(ts, kind, status, label=None):
    return StudyEvent(ts=ts, kind=kind, status=status, label=label)


def test_interval_stats():
    events = [
        _ev(0, "lifecycle", "started"),
        _ev(0, "activity", "allowed", "ML"),
        _ev(600, "activity", "distracting", "youtube"),
        _ev(900, "activity", "allowed", "ML"),
        _ev(1200, "lifecycle", "paused"),
        _ev(1500, "lifecycle", "resumed"),
        _ev(1500, "activity", "allowed", "ML"),
        _ev(2400, "lifecycle", "stopped"),
    ]
    d = durations(events)
    assert d["allowed"] == 600 + 300 + 900 and d["distracting"] == 300 and d["paused"] == 300
    assert longest_focus(events) == 900
    s = summarize(events)
    assert s["productivity"] == productivity(1800, 300) == 85.7
    assert s["distractions"] == {"youtube": 300}


def test_long_gaps_are_not_counted():
    events = [_ev(0, "activity", "allowed"), _ev(5 * 3600, "lifecycle", "stopped")]
    assert durations(events) == {}


def test_timer_session_records_focus(coach):
    coach.start_timer(0, task_id=ML_SPLIT)
    coach.report_activity(600, distracted=True, label="instagram")
    msg = coach.report_activity(700, distracted=True, label="instagram")  # past 60s grace
    assert msg and "instagram" in msg
    coach.report_activity(900, distracted=False)
    coach.pause_timer(1200)
    coach.resume_timer(1500)
    record = coach.stop_timer(2400, MON)
    assert record.task_id == ML_SPLIT and record.source == "timer"
    assert record.minutes == 30 and record.distracted_minutes == 5 and record.actual_minutes == 35
    assert record.distractions == {"instagram": 300}
    assert coach.state.active is None


def test_timer_errors(coach):
    with pytest.raises(CoachError):
        coach.stop_timer(0, MON)
    coach.start_timer(0)
    with pytest.raises(CoachError):
        coach.start_timer(1)
    coach.pause_timer(10)
    with pytest.raises(CoachError):
        coach.report_activity(11, distracted=True)


def test_streak():
    c = StudyCoach()
    for d in (date(2026, 11, 28), date(2026, 11, 29), MON):
        c.log_session(goal="x", minutes=20, today=d)
    assert streak(c.state.records, MON) == 3
    assert streak(c.state.records, TUE) == 3  # still alive until tonight
    assert streak(c.state.records, WED) == 0


# ------------------------------------------------------------------ accountability


def test_behind_and_slipping(coach):
    # Wednesday night: Mon (45+15) and Wed (30+60+60 ML, 30 evaluate) sessions are due.
    info = coach.insights(WED, 22 * 60)
    assert info["due"] == 6 and info["behind"] == 6 and info["adherence"] == 0
    assert info["slipping"][0]["taskId"] == ML_SPLIT and info["slipping"][0]["sessions"] == 5
    nudge = coach.progress(WED, 22 * 60)["nudge"]
    assert nudge["canDefer"] and "slipped 5 sessions" in nudge["text"]


def test_logged_time_covers_sessions(coach):
    coach.log_session(goal="split", minutes=60, today=TUE, task_id=ML_SPLIT)
    info = coach.insights(WED, 22 * 60)
    # 60 min covers Mon 45 (needs 22.5) + Mon 15 (7.5) + Wed 30 (15); not Wed 60.
    assert info["behind"] == 3 and info["adherence"] == 50


def test_on_pace_and_first_session_messages(coach):
    p = coach.progress(MON, 9 * 60)
    assert p["insights"]["due"] == 0 and not p["nudge"]["canDefer"]
    assert "today at 18:00" in p["nudge"]["text"]


def test_personas_change_tone(coach):
    coach.state.settings.persona = "stern"
    stern = coach.progress(WED, 22 * 60)["nudge"]["text"]
    assert "overdue" in stern
    assert message("kind", "idle") == message("base", "idle")  # falls back to base


def test_ready_to_complete(coach):
    coach.log_session(goal="split", minutes=209, today=TUE, task_id=ML_SPLIT)
    info = coach.insights(TUE, 9 * 60)
    assert info["readyToComplete"][0]["taskId"] == ML_SPLIT


def test_log_validation(coach):
    with pytest.raises(CoachError):
        coach.log_session(goal="x", minutes=0, today=MON)
    with pytest.raises(CoachError):
        coach.log_session(goal="x", minutes=30, today=MON, task_id="gp_nope")
    r = coach.log_session(goal="review", minutes=30, today=MON, task_id=STATS_DONE)
    assert r.rejected == "task already complete" and not r.pending


def test_completion_rules(coach):
    with pytest.raises(CoachError, match="prerequisite"):
        coach.complete_task(COMPARE, "Saved model comparison report", MON)
    with pytest.raises(CoachError, match="evidence"):
        coach.complete_task(ML_SPLIT, "done", MON)


def test_progress_ui_shape(coach):
    coach.log_session(goal="split", minutes=30, today=MON, task_id=ML_SPLIT, notes="ok")
    p = coach.progress(MON, 9 * 60)
    assert set(p) >= {"weeklyHours", "streak", "dailyHours", "sessions", "nudge"}
    assert p["weeklyHours"] == 0.5 and p["dailyHours"][0] == 0.5 and p["streak"] == 1
    assert p["sessions"][0] == {"id": p["sessions"][0]["id"], "date": "nov 30", "goal": "split", "duration": 30, "notes": "ok"}
    assert "Next:" in coach.review(MON, 9 * 60)


def test_state_round_trips_as_json(coach):
    coach.log_session(goal="split", minutes=30, today=MON, task_id=ML_SPLIT)
    coach.start_timer(0)
    again = StudyCoach(json.loads(coach.state.model_dump_json()))
    assert again.state == coach.state
