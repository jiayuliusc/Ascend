from datetime import date

import pytest

from goal_planning.decomposer import decompose, refine_tasks
from goal_planning.scheduler import validate_schedule


def test_hierarchy_stable_traceability(plan, trajectory, constraints):
    other = decompose(trajectory, constraints, plan.start)
    assert {t.id for t in plan.tasks} == {t.id for t in other.tasks}
    assert all(t.success_criteria for t in plan.tasks)
    assert all(t.milestone_id in {m.id for m in plan.milestones} for t in plan.tasks)
    assert plan.semester_goals and plan.monthly_goals and plan.weekly_goals
    assert validate_schedule(plan).valid


@pytest.mark.parametrize(
    "kind,category",
    [
        ("confirmed_gap", "practice"),
        ("missing_evidence", "diagnostic"),
        ("unverified", "demonstration"),
    ],
)
def test_gap_classification(trajectory, constraints, kind, category):
    trajectory.skill_gaps[0].gap_type = kind
    plan = decompose(trajectory, constraints, date(2026, 11, 30))
    assert plan.tasks[0].category == category
    assert plan.tasks[0].gap_type == kind


def test_partial_skill_uses_advanced_level(trajectory, constraints):
    trajectory.skill_gaps[0].gap_type = "confirmed_gap"
    trajectory.skill_gaps[0].current_level = 2
    trajectory.skill_gaps[0].required_level = 3
    plan = decompose(trajectory, constraints, date(2026, 11, 30))
    assert plan.tasks[0].difficulty == 3
    assert plan.tasks[0].estimated_minutes == 120


def test_invalid_llm_output_not_applied(plan):
    before = plan.model_dump()
    with pytest.raises(ValueError):
        refine_tasks(plan, [{"id": plan.tasks[0].id, "estimated_minutes": -10}])
    assert before == plan.model_dump()
    with pytest.raises(ValueError):
        refine_tasks(plan, [{"id": plan.tasks[0].id, "parent_id": "invented"}])


def test_nontechnical_path(trajectory, constraints):
    trajectory.target_role = "Community outreach coordinator"
    trajectory.waypoints[0].outcome = "Deliver an evaluated community outreach proposal"
    trajectory.skill_gaps[0].skill = "Stakeholder interviews"
    plan = decompose(trajectory, constraints, date(2026, 11, 30))
    assert any("Stakeholder interviews" in t.title for t in plan.tasks)
    assert all("SQL" not in t.title for t in plan.tasks)
