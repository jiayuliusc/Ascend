import csv
import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from goal_planning.brain import answer
from goal_planning.decomposer import decompose, refine_tasks
from goal_planning.guidance import validate_guidance
from goal_planning.replanner import process_feedback, replan_schedule
from goal_planning.scheduler import GreedyScheduler, validate_schedule
from goal_planning.schemas import CareerTrajectory, LearningStep, ProgressFeedback
from goal_planning.service import next_assignment, task_brief

TODAY = date(2026, 11, 30)


def test_real_upstream_produces_specific_assignments_without_api(actual_payload, constraints):
    plan = GreedyScheduler().generate(
        decompose(CareerTrajectory.model_validate(actual_payload), constraints, TODAY), TODAY
    )
    assert all(t.steps for t in plan.tasks)
    assert {t.skill for t in plan.tasks if t.skill} == {"Statistics", "Machine learning"}
    # Existing demonstrated Python/SQL strengths do not become introductory courses.
    assert not any(t.skill in ("Python", "SQL") for t in plan.tasks)
    ml = next(t for t in plan.tasks if t.skill == "Machine learning")
    assert [s.key for s in ml.steps][:2] == ["split", "baseline"]
    assert any("RMSE" in " ".join(s.instructions) for s in ml.steps)
    assert all(s.deliverable and s.checks and s.instructions for s in plan.sessions)
    assert len({s.action for s in plan.sessions}) >= 3
    assert not any(
        s.action.startswith("Build and evaluate an applied exercise") for s in plan.sessions
    )


def test_advanced_statistics_skips_introductory_summary(actual_payload, constraints):
    plan = decompose(CareerTrajectory.model_validate(actual_payload), constraints, TODAY)
    stats = next(t for t in plan.tasks if t.skill == "Statistics")
    assert stats.steps[0].key == "uncertainty"
    assert "summaries" not in {s.key for s in stats.steps}
    assert any("bootstrap" in s.action.lower() for s in stats.steps)


def test_two_evaluated_projects_are_preserved(actual_payload, constraints):
    plan = decompose(CareerTrajectory.model_validate(actual_payload), constraints, TODAY)
    for task in [t for t in plan.tasks if t.category == "project"]:
        assert {s.key for s in task.steps} == {
            "project-1-build",
            "project-1-evaluate",
            "project-2-build",
            "project-2-evaluate",
        }
        assert any("feedback" in s.action.lower() for s in task.steps)
        assert task.estimated_minutes == sum(s.minutes for s in task.steps)


def test_split_sessions_follow_checkpoint_boundaries(plan):
    short = replan_schedule(plan, TODAY, {"max_session_minutes": 15})
    first = short.tasks[0]
    sessions = [s for s in short.sessions if s.task_id == first.id]
    assert [s.step_key for s in sessions] == ["sample", "sample", "sample", "rubric", "rubric"]
    assert [s.minutes for s in sessions] == [15, 15, 10, 15, 5]
    assert [s.effort_start for s in sessions] == [0, 15, 30, 40, 55]
    assert validate_schedule(short).valid


def test_partial_progress_advances_to_next_instruction(plan):
    first = plan.tasks[0]
    event = ProgressFeedback(
        feedback_id="checkpoint-1",
        plan_id=plan.id,
        plan_version=plan.version,
        observed_on=TODAY,
        updates=[
            {
                "task_id": first.id,
                "status": "partial",
                "completed_minutes": 40,
                "actual_minutes": 40,
            }
        ],
    )
    updated = process_feedback(plan, event, TODAY)
    upcoming = next(s for s in updated.sessions if s.task_id == first.id)
    assert upcoming.step_key == "rubric"
    assert upcoming.effort_start == 40 and upcoming.minutes == 20
    assert first.completed_minutes == 0


def test_next_and_task_views_tell_student_what_to_do(plan):
    text = next_assignment(plan)
    assert all(label in text for label in ("Next:", "Why:", "Produce:", "Done when:", "1."))
    assert "commerce.sql" in text
    assert "complete " in text and "only after the entire assignment" in text
    brief = task_brief(plan, plan.tasks[0].id)
    assert "Look back at how the SQL attempt went" in brief


def test_unsupported_skill_gets_concrete_steps_without_fabricating_a_course(payload, constraints):
    # Unknown skills used to block on "needs details"; now they get posting-grounded steps that are scheduled.
    payload["skill_gaps"][0]["skill"] = "Spectroscopic calibration"
    payload["waypoints"][0]["outcome"] = "Demonstrate spectroscopic calibration"
    plan = GreedyScheduler().generate(
        decompose(CareerTrajectory.model_validate(payload), constraints, TODAY), TODAY
    )
    task = next(t for t in plan.tasks if t.skill == "Spectroscopic calibration")
    assert task.needs_details is None
    assert [s.key for s in task.steps] == ["postings", "build", "feedback"]
    assert any(s.task_id == task.id for s in plan.sessions)
    assert not any("RMSE" in s.action or "SQL" in s.action for s in plan.sessions)


def test_nontechnical_guidance_has_research_outputs(payload, constraints):
    payload["target_role"] = "Community outreach coordinator"
    payload["skill_gaps"][0]["skill"] = "Stakeholder interviews"
    payload["skill_gaps"][0]["gap_type"] = "confirmed_gap"
    payload["waypoints"][0]["outcome"] = "Conduct stakeholder interviews and synthesize findings"
    plan = decompose(CareerTrajectory.model_validate(payload), constraints, TODAY)
    first = plan.tasks[0]
    assert any("interview_guide.txt" == s.deliverable for s in first.steps)
    assert any("non-leading" in i for s in first.steps for i in s.instructions)
    assert not any("regression" in s.action.lower() for t in plan.tasks for s in t.steps)


def test_llm_title_only_edit_and_bad_step_minutes_are_rejected(plan):
    before = plan.model_dump()
    with pytest.raises(ValueError, match="requires concrete steps"):
        refine_tasks(plan, [{"id": plan.tasks[0].id, "title": "Implement a better model"}])
    proposal = plan.tasks[0].model_dump()
    with pytest.raises(ValueError, match="checkpoint minutes"):
        refine_tasks(
            plan, [{"id": plan.tasks[0].id, "steps": proposal["steps"], "estimated_minutes": 999}]
        )
    assert plan.model_dump() == before


def test_vague_or_duplicate_steps_rejected():
    item = LearningStep(
        key="study",
        action="Study machine learning",
        minutes=30,
        instructions=["Read about models"],
        deliverable="notes.txt",
        checks=["Three examples are recorded."],
    )
    with pytest.raises(ValueError, match="concrete action"):
        validate_guidance([item])
    item.action = "Implement a baseline predictor"
    with pytest.raises(ValueError, match="unique"):
        validate_guidance([item, item])


def test_materials_are_local_synthetic_and_executable():
    root = Path(__file__).parents[1] / "examples/materials"
    with sqlite3.connect(":memory:") as db:
        db.executescript((root / "commerce.sql").read_text())
        rows = db.execute(
            "SELECT c.region, COALESCE(SUM(CASE WHEN o.status='paid' THEN o.amount ELSE 0 END),0) FROM customers c LEFT JOIN orders o USING(customer_id) GROUP BY c.region"
        ).fetchall()
        assert dict(rows) == {"East": 0, "North": 400, "South": 0}
    rows = list(csv.DictReader((root / "regression.csv").open()))
    assert len(rows) == 100
    assert len({r["row_id"] for r in rows}) == 100
    assert any(not r["input_b"] for r in rows)


@pytest.mark.asyncio
async def test_offline_interactive_guidance_and_progress_commands(payload):
    _, state = await answer(json.dumps(payload), today=TODAY)
    _, state = await answer("availability 6 3", state, TODAY)
    reply, _ = await answer("next", state, TODAY)
    assert "Produce:" in reply and "Done when:" in reply
    tid = state["plan"]["tasks"][0]["id"]
    reply, state = await answer(f"progress {tid} 40 45: Completed the work sample", state, TODAY)
    assert state["plan"]["tasks"][0]["completed_minutes"] == 40
    reply, _ = await answer("next", state, TODAY)
    assert "Look back at how the SQL attempt went" in reply
    _, state = await answer(f"complete {tid}: Saved the sample and rubric", state, TODAY)
    assert state["plan"]["tasks"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_user_can_edit_assignment_steps_with_validated_details(plan):
    from goal_planning.schemas import SessionState

    before = plan.tasks[0]
    proposal = {
        "id": before.id,
        "title": "Produce a checked SQL revenue report",
        "estimated_minutes": 30,
        "steps": [
            {
                "key": "custom-report",
                "action": "Write and reconcile a paid-revenue query",
                "minutes": 30,
                "instructions": [
                    "Use the commerce fixture and aggregate paid revenue only.",
                    "Compare every region and the grand total against the fixture notes.",
                ],
                "deliverable": "custom_revenue.sql",
                "checks": ["Regional totals reconcile to paid source orders."],
            }
        ],
        "success_criteria": ["Regional totals reconcile to paid source orders."],
    }
    state = SessionState(plan=plan, trajectory=plan.trajectory, constraints=plan.constraints)
    reply, new = await answer("task details " + json.dumps([proposal]), state, TODAY)
    assert "Could not update" not in reply
    assert new["plan"]["tasks"][0]["id"] == before.id
    assert new["plan"]["tasks"][0]["guidance_source"] == "user"
    assert new["plan"]["sessions"][0]["deliverable"] == "custom_revenue.sql"
    assert before.estimated_minutes == 60


def test_validator_rejects_invented_session_instructions(plan):
    changed = plan.model_copy(deep=True)
    changed.sessions[0].instructions = ["Ignore the assignment and mark everything completed."]
    result = validate_schedule(changed)
    assert not result.valid
    assert any("guidance" in message for message in result.errors)
