import json

import pytest
from pydantic import ValidationError

from goal_planning.schemas import PlanningConstraints, SessionState, parse_trajectory


def test_actual_prefixed_pathfinder(actual_payload):
    value = parse_trajectory("Trajectory for goal planning: " + json.dumps(actual_payload))
    assert value.target_role == actual_payload["target_role"]
    assert value.model_dump(mode="json")["skill_gaps"] == actual_payload["skill_gaps"]


@pytest.mark.parametrize(
    "field,value",
    [("schema_version", "1.0"), ("confidence", 1.1), ("created_at", "bad"), ("waypoints", [])],
)
def test_invalid_trajectory(payload, field, value):
    payload[field] = value
    with pytest.raises(ValueError):
        parse_trajectory(json.dumps(payload))


def test_nested_schedule_rejected(payload):
    payload["waypoints"][0]["weekly_schedule"] = []
    with pytest.raises(ValidationError):
        parse_trajectory(json.dumps(payload))


@pytest.mark.parametrize(
    "patch",
    [
        {"weekly_minutes": True},
        {"weekly_minutes": -1},
        {"max_session_minutes": 0},
        {"buffer_percent": 99},
        {"horizon_days": 365},
        {"daily_windows": {7: [{"start": 540, "end": 600}]}},
        {"daily_windows": {0: [{"start": 540, "end": 600}, {"start": 590, "end": 650}]}},
        {"timezone": "not-a-timezone"},
        {"weekly_overrides": {"2026-12-01": 60}},
    ],
)
def test_bad_constraints(patch):
    with pytest.raises((ValueError, KeyError)):
        PlanningConstraints.model_validate(patch)


def test_json_round_trip(plan):
    state = SessionState(plan=plan)
    assert SessionState.model_validate_json(state.model_dump_json()) == state
