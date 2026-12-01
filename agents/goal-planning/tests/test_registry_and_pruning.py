"""Plans for skills outside the built-in families: concrete, capped and non-repetitive (offline)."""

from collections import Counter

from conftest import TODAY

from goal_planning.decomposer import MAX_SKILLS_PER_MILESTONE, decompose
from goal_planning.guidance import (
    REGISTRY,
    practice,
    registry_family,
    skill_family,
    validate_guidance,
)
from goal_planning.scheduler import GreedyScheduler
from goal_planning.schemas import CareerTrajectory

NON_TECH_GAPS = ["Financial Modeling", "Due Diligence", "Deal Execution", "Market Research", "Account Management",
                 "Analytical Skills", "AutoCAD", "Government", "Banking"]


def _trajectory(actual_payload, gaps, priorities=None):
    payload = dict(actual_payload)
    payload["waypoints"] = [
        {"outcome": "Build and share a work sample showing Financial Modeling, Due Diligence and Deal Execution",
         "target_horizon": "0-4 months",
         "success_criteria": ["One finished artifact that uses each of these skills, with a short write-up"]},
        {"outcome": "Show evidence of Banking from real work", "target_horizon": "4-8 months",
         "success_criteria": ["Point to one concrete artifact for each skill"]},
    ]
    payload["skill_gaps"] = [
        {"skill": g, "current_level": 0, "required_level": 2, "gap_type": "confirmed_gap",
         "priority": (priorities or {}).get(g, "high"), "source": "alumni"}
        for g in gaps
    ]
    return CareerTrajectory.model_validate(payload)


def test_registry_families_are_valid_and_reachable():
    assert len(REGISTRY) >= 6
    for family, spec in REGISTRY.items():
        for advanced in (False, True):
            validate_guidance(practice(family, advanced))  # concrete verbs, deliverables, observable checks
        for alias in spec["aliases"]:
            assert skill_family(alias) is not None, (family, alias)
    assert registry_family("DCF Analysis") == "financial_modeling"
    assert registry_family("Account Management") == "client_work"
    assert skill_family("SQL") == "sql"  # built-ins still win


def test_no_placeholder_tasks_and_caps(actual_payload, constraints):
    plan = decompose(_trajectory(actual_payload, NON_TECH_GAPS), constraints, TODAY)
    titles = [t.title for t in plan.tasks]
    assert not any(t.startswith("Define a concrete work sample") for t in titles)
    assert not any("one-page work-sample brief" in s.action for t in plan.tasks for s in t.steps)
    per_milestone = Counter(t.milestone_id for t in plan.tasks if t.skill)
    assert max(per_milestone.values()) <= MAX_SKILLS_PER_MILESTONE
    assert any("Saving these for later" in a for a in plan.assumptions)


def test_low_priority_skills_are_not_scheduled(actual_payload, constraints):
    traj = _trajectory(actual_payload, NON_TECH_GAPS, {"AutoCAD": "low", "Government": "low"})
    plan = decompose(traj, constraints, TODAY)
    skills = {t.skill for t in plan.tasks if t.skill}
    assert not skills & {"AutoCAD", "Government"}
    assert any("Left out as lower priority" in a and "AutoCAD" in a for a in plan.assumptions)


def test_no_duplicate_titles_in_a_week(actual_payload, constraints):
    plan = GreedyScheduler().generate(decompose(_trajectory(actual_payload, NON_TECH_GAPS), constraints, TODAY),
                                      TODAY)
    by_week = Counter((t.parent_id, t.title) for t in plan.tasks)
    assert max(by_week.values()) == 1


def test_unknown_skill_gets_concrete_generated_steps(actual_payload, constraints):
    plan = decompose(_trajectory(actual_payload, ["Underwater Basket Weaving"]), constraints, TODAY)
    task = next(t for t in plan.tasks if t.skill == "Underwater Basket Weaving")
    assert task.needs_details is None
    assert [s.key for s in task.steps] == ["postings", "build", "feedback"]
    validate_guidance(task.steps)
