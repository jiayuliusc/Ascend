import json
from datetime import date
from pathlib import Path

import pytest

from goal_planning.decomposer import decompose
from goal_planning.scheduler import GreedyScheduler
from goal_planning.schemas import CareerTrajectory, PlanningConstraints

TODAY = date(2026, 11, 30)


@pytest.fixture
def actual_payload():
    return json.loads((Path(__file__).parent / "fixtures/pathfinder_actual.json").read_text())


@pytest.fixture
def payload(actual_payload):
    actual_payload["waypoints"] = [
        {
            "outcome": "Demonstrate applied SQL",
            "target_horizon": "0-3 months",
            "success_criteria": ["Deliver two evaluated artifacts and record reviewer feedback"],
        }
    ]
    actual_payload["skill_gaps"] = [
        {
            "skill": "SQL",
            "current_level": 1,
            "required_level": 2,
            "gap_type": "missing_evidence",
            "priority": "high",
            "source": "O*NET",
        }
    ]
    return actual_payload


@pytest.fixture
def trajectory(payload):
    return CareerTrajectory.model_validate(payload)


@pytest.fixture
def constraints():
    return PlanningConstraints(
        weekly_minutes=600,
        buffer_percent=10,
        daily_windows={d: [{"start": 540, "end": 720}] for d in range(7)},
        preferred_days=[0, 2, 4],
        daily_limit_minutes=180,
        max_session_minutes=60,
    )


@pytest.fixture
def plan(trajectory, constraints):
    return GreedyScheduler().generate(decompose(trajectory, constraints, TODAY), TODAY)
