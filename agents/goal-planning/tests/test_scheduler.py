from datetime import date, timedelta
from time import perf_counter

import pytest

from goal_planning.decomposer import decompose
from goal_planning.replanner import replan_schedule
from goal_planning.scheduler import (
    GreedyScheduler,
    canonical_skill,
    day_budget,
    monday,
    task_skill_sets,
    validate_schedule,
    week_budget,
)
from goal_planning.schemas import CareerTrajectory, PlanningConstraints

TODAY = date(2026, 11, 30)


def test_capacity_and_determinism(plan):
    assert validate_schedule(plan).valid
    other = GreedyScheduler().generate(plan, TODAY)
    assert [s.model_dump() for s in plan.sessions] == [s.model_dump() for s in other.sessions]
    for day in {s.date for s in plan.sessions}:
        assert sum(s.minutes for s in plan.sessions if s.date == day) <= day_budget(
            plan.constraints, day
        )
    for week in {monday(s.date) for s in plan.sessions}:
        assert sum(s.minutes for s in plan.sessions if monday(s.date) == week) <= week_budget(
            plan.constraints, week
        )
    assert max(s.minutes for s in plan.sessions) <= 60
    assert all(TODAY <= s.date < TODAY + timedelta(days=14) for s in plan.sessions)


def test_zero_capacity_returns_conflict(plan):
    result = replan_schedule(plan, TODAY, {"weekly_minutes": 0})
    assert result.sessions == []
    assert result.validation.valid
    assert result.validation.conflicts[0].code == "no_capacity"


def test_missing_constraints(trajectory):
    from goal_planning.schemas import PlanningConstraints

    plan = decompose(trajectory, PlanningConstraints(), TODAY)
    with pytest.raises(ValueError, match="Provide weekly"):
        GreedyScheduler().generate(plan, TODAY)


def test_task_splitting(plan):
    result = replan_schedule(plan, TODAY, {"max_session_minutes": 25})
    project = result.tasks[1]
    sessions = [s for s in result.sessions if s.task_id == project.id]
    assert len(sessions) > 1
    assert sum(s.minutes for s in sessions) == project.remaining
    assert all(s.minutes <= 25 for s in sessions)


def test_unavailable_commitments_and_exam(plan):
    result = replan_schedule(
        plan,
        TODAY,
        {
            "preferred_days": [],
            "unavailable_dates": [TODAY.isoformat()],
            "commitments": [{"date": "2026-12-01", "start": 540, "end": 600}],
            "exam_periods": [
                {
                    "label": "Midterms",
                    "start": "2026-12-01",
                    "end": "2026-12-02",
                    "capacity_percent": 50,
                }
            ],
        },
    )
    assert all(s.date != TODAY for s in result.sessions)
    assert all(s.start >= 600 for s in result.sessions if s.date == date(2026, 12, 1))
    assert sum(s.minutes for s in result.sessions if s.date == date(2026, 12, 1)) <= 60
    assert validate_schedule(result).valid


def test_insufficient_deadline_and_mandatory_priority(plan):
    result = replan_schedule(
        plan, TODAY, {"target_deadline": TODAY.isoformat(), "weekly_minutes": 60}
    )
    assert result.validation.conflicts
    assert all(s.date <= TODAY for s in result.sessions)
    plan.tasks[-1].deadline = TODAY
    result = GreedyScheduler().generate(plan, TODAY)
    assert result.validation.conflicts  # prerequisites + task require > today's capacity


def test_independent_validator_catches_corruption(plan):
    data = plan.model_copy(deep=True)
    data.sessions[0] = data.sessions[0].model_copy(
        update={"start": 100, "end": 100 + data.sessions[0].minutes}
    )
    assert not validate_schedule(data).valid
    data = plan.model_copy(deep=True)
    data.tasks[1].prerequisites = [data.tasks[-1].id]
    assert not validate_schedule(data).valid
    data = plan.model_copy(deep=True)
    data.tasks[0].parent_id = "invented"
    assert not validate_schedule(data).valid


def test_future_deadline_capacity_bound(plan):
    result = replan_schedule(plan, TODAY, {"target_deadline": "2026-12-31", "weekly_minutes": 10})
    assert any(c.code == "deadline_capacity" for c in result.validation.conflicts)


def test_representative_runtime(trajectory, constraints):
    start = perf_counter()
    for _ in range(10):
        result = GreedyScheduler().generate(decompose(trajectory, constraints, TODAY), TODAY)
    elapsed = (perf_counter() - start) / 10
    assert result.validation.valid
    assert elapsed < 1


def test_interview_deadline_inserts_traceable_preparation(plan):
    result = replan_schedule(
        plan, TODAY, {"application_deadlines": {"Internship interview": "2026-12-04"}}
    )
    task = next(t for t in result.tasks if t.category == "interview")
    assert task.deadline == date(2026, 12, 4)
    assert task.milestone_id in {m.id for m in result.milestones}
    assert all(s.date <= task.deadline for s in result.sessions if s.task_id == task.id)
    repeated = GreedyScheduler().generate(result, TODAY)
    assert len([t for t in repeated.tasks if t.category == "interview"]) == 1


def test_weekly_overrides_are_temporary(plan):
    patch = {"weekly_overrides": {"2026-11-30": 60}, "preferred_days": []}
    result = replan_schedule(plan, TODAY, patch)
    current = sum(s.minutes for s in result.sessions if monday(s.date) == TODAY)
    future = sum(s.minutes for s in result.sessions if monday(s.date) == TODAY + timedelta(days=7))
    assert current <= 54
    assert future > current
    assert result.constraints.weekly_minutes == 600


def test_no_sessions_before_current_local_time(plan):
    plan.as_of_minute = 660
    result = GreedyScheduler().generate(plan, TODAY)
    assert all(s.start >= 660 for s in result.sessions if s.date == TODAY)


def _six_skill_plan(actual_payload, start=TODAY, cap=3, deadline=None):
    data = dict(actual_payload)
    data["selected_path"] = {**data["selected_path"], "estimated_months": 6}
    data["waypoints"] = [
        {"outcome": "Build C++ Go AWS evidence", "target_horizon": "0-2 months",
         "success_criteria": ["Publish evaluated engineering artifacts"]},
        {"outcome": "Build Data Structures Distributed Systems PyTorch evidence", "target_horizon": "0-3 months",
         "success_criteria": ["Publish evaluated systems artifacts"]},
    ]
    names = ["C++", "Go", "AWS", "Data Structures", "Distributed Systems", "PyTorch"]
    data["skill_gaps"] = [
        {"skill": name, "current_level": 0, "required_level": 2, "gap_type": "missing_evidence",
         "priority": "high", "source": "synthetic benchmark"}
        for name in names
    ]
    constraints = PlanningConstraints(
        weekly_minutes=3000,
        buffer_percent=0,
        daily_windows={day: [{"start": 480, "end": 960}] for day in range(7)},
        preferred_days=[],
        daily_limit_minutes=480,
        max_session_minutes=120,
        max_active_skills_per_week=cap,
        target_deadline=deadline,
    )
    trajectory = CareerTrajectory.model_validate(data)
    return GreedyScheduler().generate(decompose(trajectory, constraints, start), start)


def test_weekly_skill_limit_spans_milestones_and_year_boundary(actual_payload):
    start = date(2026, 12, 28)
    result = _six_skill_plan(actual_payload, start=start)
    task_skills = task_skill_sets(result)
    weeks = {}
    for session in result.sessions:
        weeks.setdefault(monday(session.date), set()).update(task_skills[session.task_id])
    assert set(weeks) >= {date(2026, 12, 28), date(2027, 1, 4)}
    assert all(len(skills) <= 3 for skills in weeks.values())
    assert {task.skill for task in result.tasks if task.skill} == {
        "C++", "Go", "AWS", "Data Structures", "Distributed Systems", "PyTorch"
    }


def test_nondefault_weekly_skill_limit_and_aliases(actual_payload):
    result = _six_skill_plan(actual_payload, cap=1)
    task_skills = task_skill_sets(result)
    for week in {monday(session.date) for session in result.sessions}:
        assert len({skill for session in result.sessions if monday(session.date) == week
                    for skill in task_skills[session.task_id]}) <= 1
    assert canonical_skill("Excel") == canonical_skill("Accounting") == "financial_modeling"


def test_weekly_skill_limit_schema_default_and_validation(constraints):
    raw = constraints.model_dump(mode="json")
    raw.pop("max_active_skills_per_week")
    assert PlanningConstraints.model_validate(raw).max_active_skills_per_week == 3
    with pytest.raises(ValueError):
        PlanningConstraints.model_validate({**raw, "max_active_skills_per_week": 0})


def test_validator_rejects_external_over_cap_schedule(actual_payload):
    result = _six_skill_plan(actual_payload, cap=3)
    stricter = result.model_copy(deep=True)
    stricter.constraints.max_active_skills_per_week = 2
    validation = validate_schedule(stricter)
    assert not validation.valid
    assert any("Weekly active-skill limit exceeded" in error for error in validation.errors)


def test_deadline_conflict_does_not_break_weekly_skill_limit(actual_payload):
    result = _six_skill_plan(actual_payload, cap=3, deadline=TODAY + timedelta(days=6))
    assert any(conflict.code == "deadline_capacity" for conflict in result.validation.conflicts)
    task_skills = task_skill_sets(result)
    assert all(
        len({skill for session in result.sessions if monday(session.date) == week
             for skill in task_skills[session.task_id]}) <= 3
        for week in {monday(session.date) for session in result.sessions}
    )
