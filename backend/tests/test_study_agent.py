"""StudyCoach projection over the backend's persisted plan and study log."""

import json
from datetime import UTC, datetime
from pathlib import Path

from bridge import Bridge, UserSession
from goal_planning.schemas import SessionState

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "agents"
    / "study-accountability"
    / "tests"
    / "fixtures"
    / "handoff.json"
)


def session_with_plan() -> UserSession:
    handoff = json.loads(FIXTURE.read_text())
    return UserSession(
        planner=SessionState.model_validate({"plan": handoff["plan"]}),
        timezone="America/Los_Angeles",
    )


def test_health_reports_study_coach():
    bridge = Bridge(store_path=None)
    assert bridge.health()["study_engine"] == "study-coach"


def test_progress_includes_study_coach_accountability():
    now = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)  # Wed 22:00 in Los Angeles
    bridge = Bridge(store_path=None, now=lambda: now)
    state = session_with_plan()
    bridge._cache["student"] = state

    progress = bridge.progress("student")

    assert progress["insights"]["engine"] == "study-coach"
    assert progress["insights"]["due"] > 0
    assert progress["insights"]["behind"] > 0
    assert progress["insights"]["slipping"]


def test_persisted_logs_feed_study_coach_without_double_writing():
    now = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)  # Tue 09:00 in Los Angeles
    bridge = Bridge(store_path=None, now=lambda: now)
    state = session_with_plan()
    task = state.plan.tasks[0]
    state.logs = [
        {
            "id": "session-fixture",
            "kind": "planned",
            "planId": state.plan.id,
            "taskId": task.id,
            "localDate": "2026-11-30",
            "startedAt": "2026-11-30T18:00:00-08:00",
            "endedAt": "2026-11-30T18:30:00-08:00",
            "duration": 30,
            "notes": "saved the draft",
            "goal": task.title,
            "timezone": "America/Los_Angeles",
        }
    ]
    bridge._cache["student"] = state

    before = state.to_json()
    progress = bridge.progress("student")

    assert progress["weeklyHours"] == 0.5
    assert progress["insights"]["engine"] == "study-coach"
    assert state.to_json() == before
