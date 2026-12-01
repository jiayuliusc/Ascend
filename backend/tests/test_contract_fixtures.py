"""Frozen HTTP fixtures (CONTRACTS.md §5). Responses may add fields, never drop or retype frozen ones.

Regenerate after an intentional, coordinated change:
    ASCEND_WRITE_FIXTURES=1 uv run pytest tests/test_contract_fixtures.py
"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server
from bridge import Bridge

FIXTURES = Path(__file__).resolve().parent.parent / "contracts" / "http"
H = {"X-Session-Id": "fixture-session"}
FIN = {"major": "Business Administration", "graduationYear": "2026", "targetRole": "Investment Banking Analyst",
       "company": "Goldman Sachs", "timezone": "America/New_York"}
RESUME = b"EXPERIENCE\nFinance Intern, Acme Bank, Jun 2025 - Aug 2025\n- Built a DCF model in Excel for 3 deals\n\nSKILLS\nExcel, Accounting\n"


def shape(value):
    """Type skeleton: dict keys -> shapes, lists -> shape of first item, scalars -> type name."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    if value is None:
        return "null"
    return type(value).__name__


def covers(actual, frozen, path="$"):
    """Every frozen key/type must still exist in actual (null may become a value and vice versa)."""
    if isinstance(frozen, dict):
        assert isinstance(actual, dict), f"{path}: expected object"
        for k, v in frozen.items():
            assert k in actual, f"{path}.{k} was removed"
            covers(actual[k], v, f"{path}.{k}")
    elif isinstance(frozen, list):
        assert isinstance(actual, list), f"{path}: expected array"
        if frozen and actual:
            covers(actual[0], frozen[0], f"{path}[0]")
    elif frozen != "null" and actual != "null" and not ({frozen, actual} <= {"int", "float"}):
        assert actual == frozen, f"{path}: type changed {frozen} -> {actual}"


def flow(tmp_path):
    at = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    b = Bridge(store_path=tmp_path / "f.sqlite3", now=lambda: at)
    server.bridge = b
    c = TestClient(server.app)
    out = {"health": c.get("/api/health").json()}
    out["start.response"] = c.post("/api/start", data=FIN, files={"resume": ("r.txt", RESUME, "text/plain")}, headers=H).json()
    out["alumni.response"] = c.get("/api/alumni", headers=H).json()
    out["profile.response"] = c.get("/api/profile", headers=H).json()
    out["trajectories.response"] = c.get("/api/trajectories", headers=H).json()
    path = out["trajectories.response"]["trajectories"][0]["id"]
    out["plan.request"] = {"pathId": path, "replace": False}
    plan = c.post("/api/plan", json=out["plan.request"], headers=H).json()
    out["plan.response"] = plan
    task = next(t for t in plan["tasks"] if t["canStart"] and t["unblocks"])
    out["sessions.request"] = {
        "clientRequestId": "fixture-req-0001", "kind": "planned", "planId": plan["planId"], "planVersion": plan["version"],
        "taskId": task["id"], "startedAt": (at - timedelta(minutes=40)).isoformat(), "endedAt": (at - timedelta(minutes=10)).isoformat(),
        "notes": "first half"}
    out["sessions.response"] = c.post("/api/sessions", json=out["sessions.request"], headers=H).json()
    plan = out["sessions.response"]["plan"]
    out["complete.request"] = {"clientRequestId": "fixture-req-0002", "planId": plan["planId"], "planVersion": plan["version"],
                               "evidence": "Query file revenue_by_region.sql with three passing checks; screenshot in notes."}
    out["complete.response"] = c.post(f"/api/plan/tasks/{task['id']}/complete", json=out["complete.request"], headers=H).json()
    out["progress.response"] = c.get("/api/progress", headers=H).json()
    out["timer.response"] = c.post("/api/timer", json={"kind": "free", "targetMinutes": 25}, headers=H).json()
    out["state.response"] = c.get("/api/state", headers=H).json()
    out["error.response"] = c.get("/api/trajectories", headers={"X-Session-Id": "nobody"}).json()
    b.close()
    return out


def test_responses_cover_frozen_fixtures(tmp_path):
    out = flow(tmp_path)
    if os.environ.get("ASCEND_WRITE_FIXTURES") == "1":
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name, value in out.items():
            (FIXTURES / f"{name}.json").write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n")
        pytest.skip("fixtures written")
    assert FIXTURES.exists(), "run with ASCEND_WRITE_FIXTURES=1 once to create fixtures"
    for name, value in out.items():
        frozen = json.loads((FIXTURES / f"{name}.json").read_text())
        covers(shape(value), shape(frozen), name)
