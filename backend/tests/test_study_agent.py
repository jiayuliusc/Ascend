"""End-to-end: GoalPlanner -> StudyCoach -> study-feedback-1.0 -> GoalPlanner replanning -> UI JSON.

Same offline setup as test_flow.py (mock LinkedIn, no O*NET, no LLM keys), with a
movable clock so a week can pass between requests.
"""

import os
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("PATHWISE_LINKEDIN_MODE", "mock")
os.environ.pop("ONET_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

import server  # noqa: E402
from bridge import Bridge  # noqa: E402

H = {"X-Session-Id": "study-agent-test"}
FORM = {"school": "USC", "major": "Computer Science", "graduationYear": "2026", "targetRole": "Software Engineer", "company": "Google"}
PROGRESS_KEYS = {"weeklyHours", "streak", "dailyHours", "sessions", "nudge"}  # UI `Progress` type
SESSION_KEYS = {"id", "date", "goal", "duration", "notes"}  # UI `SessionLog` type


@pytest.fixture()
def clock():
    return {"now": datetime(2026, 11, 30, 9, 0)}  # Monday morning


@pytest.fixture()
def bridge(monkeypatch, clock):
    monkeypatch.delenv("ASCEND_STUDY_ENGINE", raising=False)
    b = Bridge(today=lambda: clock["now"].date(), now=lambda: clock["now"])
    monkeypatch.setattr(server, "bridge", b)
    return b


@pytest.fixture()
def client(bridge):
    c = TestClient(server.app)
    c.post("/api/start", data=FORM, headers=H)
    path = c.get("/api/trajectories", headers=H).json()["trajectories"][0]["id"]
    assert c.post("/api/plan", json={"pathId": path, "timezone": "America/Los_Angeles"}, headers=H).status_code == 200
    return c


def _gp_plan(bridge):
    return bridge.session(H["X-Session-Id"]).planner.plan


def _gp_task(bridge, task_id):
    return next(t for t in _gp_plan(bridge).tasks if t.id == task_id)


def test_health_reports_study_agent(client):
    assert client.get("/api/health").json()["study_engine"] == "agent"


def test_logged_session_reaches_goalplanner(client, bridge):
    plan = client.get("/api/plan", headers=H).json()
    goal = plan["dailyGoals"][0]
    before = _gp_task(bridge, goal["taskId"]).completed_minutes

    r = client.post("/api/sessions", json={"goal": goal["text"], "duration": 25, "notes": "split saved", "taskId": goal["taskId"]}, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["warnings"] == [] and set(body["session"]) == SESSION_KEYS
    assert body["plan"]["planId"] == plan["planId"]

    # GoalPlanner applied StudyCoach's cumulative counters and retired the covered session.
    task = _gp_task(bridge, goal["taskId"])
    assert task.completed_minutes == before + 25 and task.actual_minutes >= 25
    gp = _gp_plan(bridge)
    assert len(gp.processed_feedback) == 1 and gp.processed_feedback[0].startswith("sc-")
    assert any(h.task_id == goal["taskId"] and h.status in ("partial", "completed") for h in gp.history)

    p = client.get("/api/progress", headers=H).json()
    assert PROGRESS_KEYS <= set(p) and p["weeklyHours"] == round(25 / 60, 1) and p["streak"] == 1
    assert p["insights"]["engine"] == "study-coach"
    assert not any(r.pending for r in bridge.session(H["X-Session-Id"]).coach.state.records)


def test_placeholder_goal_counts_as_study_time(client):
    r = client.post("/api/sessions", json={"goal": "focused study", "duration": 20, "notes": "", "taskId": "default"}, headers=H)
    assert r.status_code == 200 and r.json()["warnings"] == []
    assert client.get("/api/progress", headers=H).json()["dailyHours"][0] == round(20 / 60, 2)


def test_falling_behind_then_move_it_replans(client, bridge, clock):
    clock["now"] = datetime(2026, 12, 2, 22, 0)  # Wednesday night, nothing logged
    p = client.get("/api/progress", headers=H).json()
    assert p["insights"]["behind"] > 0 and p["nudge"]["canDefer"]
    slipping = p["insights"]["slipping"][0]["taskId"]
    missed_before = _gp_plan(bridge).missed_count

    r = client.post("/api/plan/defer", headers=H)
    assert r.status_code == 200, r.text
    gp = _gp_plan(bridge)
    assert gp.missed_count > missed_before
    assert any(h.task_id == slipping and h.status == "missed" for h in gp.history)
    # The moved task's due sessions are no longer counted against the student.
    after = client.get("/api/progress", headers=H).json()
    assert all(s["taskId"] != slipping for s in after["insights"]["slipping"])
    assert after["insights"]["behind"] < p["insights"]["behind"]


def test_move_it_after_partial_study_keeps_the_minutes(client, bridge, clock):
    plan = client.get("/api/plan", headers=H).json()
    goal = plan["dailyGoals"][0]
    client.post("/api/sessions", json={"goal": goal["text"], "duration": 5, "notes": "", "taskId": goal["taskId"]}, headers=H)
    clock["now"] = datetime(2026, 12, 2, 22, 0)
    assert client.post("/api/plan/defer", headers=H).status_code == 200
    assert _gp_task(bridge, goal["taskId"]).completed_minutes >= 5


def test_complete_task_with_evidence(client, bridge):
    plan = client.get("/api/plan", headers=H).json()
    task_id = plan["dailyGoals"][0]["taskId"]
    bad = client.post(f"/api/tasks/{task_id}/complete", json={"evidence": "done"}, headers=H)
    assert bad.status_code == 422 and "evidence" in bad.json()["detail"]
    r = client.post(
        f"/api/tasks/{task_id}/complete",
        json={"evidence": "Wrote work_sample_brief.txt naming the artifact, audience, tools and three checks"},
        headers=H,
    )
    assert r.status_code == 200, r.text
    assert _gp_task(bridge, task_id).status == "completed"
    assert r.json()["plan"]["planId"] == plan["planId"]


def test_standin_fallback_still_works(client, monkeypatch):
    monkeypatch.setenv("ASCEND_STUDY_ENGINE", "standin")
    assert client.get("/api/health").json()["study_engine"] == "standin"
    goal = client.get("/api/plan", headers=H).json()["dailyGoals"][0]
    r = client.post("/api/sessions", json={"goal": goal["text"], "duration": 30, "notes": "x", "taskId": goal["taskId"]}, headers=H)
    assert r.status_code == 200 and r.json()["warnings"] == []
    p = client.get("/api/progress", headers=H).json()
    assert PROGRESS_KEYS <= set(p) and "insights" not in p and p["weeklyHours"] == 0.5
    assert client.post("/api/tasks/x/complete", json={"evidence": "long enough evidence"}, headers=H).status_code == 422
