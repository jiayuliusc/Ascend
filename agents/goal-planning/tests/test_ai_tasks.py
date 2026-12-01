"""AI-written tasks are used only when they pass the same checks as curated ones (faked replies, offline)."""

from conftest import TODAY

from goal_planning import ai_tasks, openrouter
from goal_planning.decomposer import decompose
from goal_planning.schemas import CareerTrajectory

GOOD = {"title": "Sketch a calibration log", "steps": [
    {"key": "log", "action": "Write a one-page calibration log for a lab instrument", "minutes": 40,
     "instructions": ["Pick an instrument from a class lab — any works.", "Note each reading and the fix"],
     "deliverable": "calibration_log.txt", "checks": ["Each reading has a date and value", "Every fix has a reason"]},
    {"key": "share", "action": "Send the log to a TA for a quick look", "minutes": 20,
     "instructions": ["Ask one specific question", "Write down what they say"],
     "deliverable": "ta_feedback.txt", "checks": ["The TA's reply is copied in", "One change is planned from it"]}]}


def _plan(actual_payload, constraints):
    payload = dict(actual_payload)
    payload["waypoints"] = [{"outcome": "Make one small project that uses Spectroscopic Calibration",
                             "target_horizon": "0-3 months", "success_criteria": ["A finished file"]}]
    payload["skill_gaps"] = [{"skill": "Spectroscopic Calibration", "current_level": 0, "required_level": 2,
                              "gap_type": "confirmed_gap", "priority": "high", "source": "alumni"}]
    return decompose(CareerTrajectory.model_validate(payload), constraints, TODAY)


def test_ai_steps_used_when_valid(monkeypatch, actual_payload, constraints):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    ai_tasks._CACHE.clear()
    monkeypatch.setattr(openrouter, "chat_json", lambda *a, **k: GOOD)
    task = next(t for t in _plan(actual_payload, constraints).tasks if t.skill == "Spectroscopic Calibration")
    assert task.guidance_source == "llm" and [s.key for s in task.steps] == ["log", "share"]
    assert all("—" not in i and i.endswith(".") for s in task.steps for i in s.instructions)
    assert all(not s.action.endswith(".") for s in task.steps)


def test_invalid_ai_steps_fall_back(monkeypatch, actual_payload, constraints):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    ai_tasks._CACHE.clear()
    bad = {"title": "x", "steps": [dict(GOOD["steps"][0], action="Learn about calibration")]}
    monkeypatch.setattr(openrouter, "chat_json", lambda *a, **k: bad)
    task = next(t for t in _plan(actual_payload, constraints).tasks if t.skill == "Spectroscopic Calibration")
    assert [s.key for s in task.steps] == ["postings", "build", "feedback"]


def test_no_key_no_call(monkeypatch, actual_payload, constraints):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(openrouter, "chat_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    _plan(actual_payload, constraints)
