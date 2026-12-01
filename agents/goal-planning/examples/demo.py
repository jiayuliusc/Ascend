"""Reproducible offline end-to-end demo, with no external service calls."""

import json
from datetime import date
from pathlib import Path
from time import perf_counter

from goal_planning.schemas import SessionState
from goal_planning.service import PlanningService, export_plan, next_assignment, summarize

ROOT = Path(__file__).parent
TODAY = date(2026, 11, 30)


def main():
    service = PlanningService(SessionState(), TODAY, allow_confirm=True)
    for name, args in [
        ("ingest_trajectory", {"raw": (ROOT / "trajectory.json").read_text()}),
        ("collect_constraints", {"patch": json.loads((ROOT / "constraints.json").read_text())}),
        ("generate_milestones", {}),
        ("generate_schedule", {}),
        ("confirm_plan", {}),
    ]:
        result = service.execute(name, **args)
        if "error" in result:
            raise ValueError(result["error"])
    initial = service.state.plan.model_copy(deep=True)
    first = next(t for t in initial.tasks if not t.prerequisites)
    unfinished = next(t for t in initial.tasks if t.id != first.id)
    feedback = {
        "schema_version": "study-feedback-1.0",
        "feedback_id": "demo-missed-001",
        "plan_id": initial.id,
        "plan_version": initial.version,
        "observed_on": TODAY.isoformat(),
        "updates": [
            {
                "task_id": first.id,
                "status": "completed",
                "completed_minutes": first.estimated_minutes,
                "actual_minutes": first.estimated_minutes,
                "evidence": "Evaluated work artifact with recorded rubric results",
            },
            {"task_id": unfinished.id, "status": "missed", "reason": "scheduling_conflict"},
        ],
        "constraints_patch": {"weekly_overrides": {"2026-12-07": 300}},
    }
    start = perf_counter()
    result = service.execute("process_feedback", feedback=feedback)
    elapsed = perf_counter() - start
    if "error" in result:
        raise ValueError(result["error"])
    draft = service.state.plan.model_copy(deep=True)
    confirmation = service.execute("confirm_plan")
    if "error" in confirmation:
        raise ValueError(confirmation["error"])
    revised = service.state.plan
    out = ROOT / "demo-output"
    out.mkdir(exist_ok=True)
    for filename, data in [
        ("initial-plan.json", initial.model_dump(mode="json")),
        ("feedback.json", feedback),
        ("revised-plan.json", revised.model_dump(mode="json")),
        ("handoff.json", export_plan(revised)),
    ]:
        (out / filename).write_text(json.dumps(data, indent=2) + "\n")
    report = (
        f"Initial confirmed version: {initial.version}\n"
        f"Revised confirmed version: {revised.version}\n"
        f"Task IDs preserved: {set(t.id for t in initial.tasks) == set(t.id for t in revised.tasks)}\n"
        f"Completed work preserved: {next(t for t in revised.tasks if t.id == first.id).status == 'completed'}\n"
        f"Missed cause: scheduling_conflict\n"
        f"Availability next week: 300 minutes (temporary override)\n"
        f"Effort-weighted EWMA: {draft.performance:.2f}\n"
        f"Replan runtime: {elapsed:.4f} seconds\n\n"
        + summarize(revised)
        + "\n\nYour next assignment:\n"
        + next_assignment(revised)
        + "\n\nFor an editable chat, run: uv run python -m goal_planning --trajectory examples/trajectory.json --constraints examples/constraints.json"
    )
    (out / "demo.txt").write_text(report + "\n")
    print(report)


if __name__ == "__main__":
    main()
