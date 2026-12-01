"""End-to-end: start -> alumni -> trajectories -> plan -> study, offline (mock LinkedIn, no O*NET)."""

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

TODAY = date(2026, 11, 30)  # a Monday
H = {"X-Session-Id": "test-session"}
FORM = {"school": "USC", "major": "Computer Science", "graduationYear": "2026", "targetRole": "Software Engineer", "company": "Google"}
RESUME = (
    "EXPERIENCE\nSoftware Engineer Intern, Snap Inc., Jun 2025 - Sep 2025\n"
    "- Built Java services handling 2M requests/day\n\nSKILLS\nPython, Java, SQL\n"
).encode()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(server, "bridge", Bridge(today=lambda: TODAY, now=lambda: datetime(2026, 11, 30, 9, 0)))
    return TestClient(server.app)


def test_full_flow(client):
    r = client.post("/api/start", data=FORM, files={"resume": ("resume.txt", RESUME, "text/plain")}, headers=H)
    assert r.status_code == 200, r.text
    alumni = r.json()["alumni"]
    assert alumni and all(a["school"] == "USC" and a["roles"] for a in alumni)
    assert all(" " not in a["firstName"] for a in alumni)  # first names only

    r = client.get("/api/trajectories", headers=H)
    assert r.status_code == 200, r.text
    options = r.json()["trajectories"]
    assert 2 <= len(options) <= 3 and options[0]["recommended"]
    assert options[0]["alumniCount"] == len(alumni)
    assert options[0]["skills"]["missing"] or options[0]["skills"]["almost"]  # alumni-derived benchmark

    r = client.post("/api/plan", json={"pathId": options[0]["id"], "timezone": "America/Los_Angeles"}, headers=H)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["milestones"] and plan["dailyGoals"] and plan["weeklyGoals"]
    assert client.get("/api/plan", headers=H).json()["planId"] == plan["planId"]

    goal = plan["dailyGoals"][0]
    r = client.post("/api/sessions", json={"goal": goal["text"], "duration": 30, "notes": "x", "taskId": goal["taskId"]}, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["warnings"] == [], body["warnings"]
    assert body["plan"]["planId"] == plan["planId"]

    progress = client.get("/api/progress", headers=H).json()
    assert progress["weeklyHours"] == 0.5 and progress["streak"] == 1
    assert progress["dailyHours"][0] == 0.5 and len(progress["sessions"]) == 1
    assert progress["nudge"]["text"]


def test_defer_replans(client):
    client.post("/api/start", data=FORM, headers=H)
    path = client.get("/api/trajectories", headers=H).json()["trajectories"][0]["id"]
    client.post("/api/plan", json={"pathId": path}, headers=H)
    r = client.post("/api/plan/defer", headers=H)
    assert r.status_code == 200, r.text


def test_errors_are_user_facing(client):
    r = client.post("/api/start", data={**FORM, "company": ""}, headers=H)
    assert r.status_code == 422 and "company" in r.json()["detail"]
    assert client.get("/api/trajectories", headers={"X-Session-Id": "fresh"}).status_code == 422
    assert client.get("/api/plan", headers={"X-Session-Id": "fresh"}).status_code == 404
    assert client.get("/api/progress").status_code == 400
