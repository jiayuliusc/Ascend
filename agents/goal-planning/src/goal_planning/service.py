"""Transactional planning capabilities, independent from models and transport."""

import json
from datetime import date
from threading import RLock

from .decomposer import decompose, refine_tasks
from .dependencies import build_dependencies
from .guidance import session_guidance
from .prioritization import rank_tasks
from .replanner import process_feedback, replan_schedule, update_constraints
from .scheduler import GreedyScheduler, validate_schedule
from .schemas import (
    CareerPlan,
    PlanHandoff,
    PlanRevision,
    ProgressFeedback,
    SessionState,
    parse_trajectory,
)


def summarize(plan: CareerPlan) -> str:
    done = sum(t.status in ("completed", "skipped") for t in plan.tasks)
    lines = [
        f"{plan.trajectory.target_role} — {plan.status}, version {plan.version}",
        f"{(plan.constraints.weekly_minutes or 0) / 60:g} hours/week; "
        f"{plan.constraints.buffer_percent}% buffer; {done}/{len(plan.tasks)} tasks complete.",
        f"Career horizon: {plan.start} to "
        f"{plan.constraints.target_deadline or max(m.end for m in plan.milestones)}.",
        "Milestones:",
    ]
    lines.extend(f"- {m.title} ({m.source_horizon})" for m in plan.milestones[:6])
    semester = next((s for s in plan.semester_goals if s.start <= plan.as_of <= s.end), None)
    if semester:
        lines.append(f"Semester goal ({semester.start} to {semester.end}): {semester.title}")
    current = next((m for m in plan.monthly_goals if m.start <= plan.as_of <= m.end), None)
    if current:
        lines.append(f"Monthly objective: {current.title}")
    by_id = {t.id: t for t in plan.tasks}
    upcoming = sorted(plan.sessions, key=lambda s: (s.date, s.start))
    if upcoming:
        first_week = upcoming[0].date.isocalendar()[:2]
        ids = list(
            dict.fromkeys(s.task_id for s in upcoming if s.date.isocalendar()[:2] == first_week)
        )
        lines.append(
            "Current weekly deliverables: " + "; ".join(by_id[tid].title for tid in ids[:3])
        )
    lines.append(f"Daily sessions — next {plan.constraints.horizon_days} days:")
    described = set()
    for s in upcoming[:12]:
        task = by_id[s.task_id]

        def clock(minute):
            return f"{minute // 60:02d}:{minute % 60:02d}"

        lines.append(
            f"- {s.date} {clock(s.start)}–{clock(s.end)} ({s.minutes} min): "
            f"{s.action or task.title} [{task.id}]"
        )
        checkpoint_id = (task.id, s.step_key)
        if checkpoint_id not in described:
            lines.append("  Produce: " + (s.deliverable or task.description))
            lines.append("  Done when: " + "; ".join((s.checks or task.success_criteria)[:2]))
            if task.prerequisites:
                lines.append("  Prerequisites: " + ", ".join(task.prerequisites))
            described.add(checkpoint_id)
    if len(upcoming) > 12:
        lines.append(f"{len(upcoming) - 12} more sessions are available with export plan.")
    lines.append("Use next for step-by-step instructions, or task <id> for the full assignment.")
    for conflict in plan.validation.conflicts[:3]:
        lines.append(
            f"Constraint conflict: {conflict.message} Options: " + "; ".join(conflict.alternatives)
        )
    if plan.changes:
        lines.append("Changes: " + " ".join(plan.changes[-4:]))
    if plan.status == "draft":
        lines.append("Review this draft, then send confirm plan to accept this revision.")
    return "\n".join(lines)


def task_brief(plan: CareerPlan, task_id: str) -> str:
    task = next((t for t in plan.tasks if t.id == task_id), None)
    if task is None:
        raise ValueError("Unknown task ID; use show plan to see your assignment IDs")
    waypoint = plan.trajectory.waypoints[task.source_waypoint]
    lines = [
        task.title,
        f"Why: {waypoint.outcome} supports {plan.trajectory.target_role}.",
        f"Estimated effort: {task.estimated_minutes} min; remaining: {task.remaining} min.",
    ]
    if task.needs_details:
        lines.append("To tailor this assignment: " + task.needs_details)
    for index, checkpoint in enumerate(task.steps, 1):
        lines.append(f"{index}. {checkpoint.action} ({checkpoint.minutes} min)")
        lines.extend(f"   - {instruction}" for instruction in checkpoint.instructions)
        lines.append("   Produce: " + checkpoint.deliverable)
        lines.append("   Done when: " + "; ".join(checkpoint.checks))
    if task.resources:
        lines.append("References: " + "; ".join(task.resources))
    return "\n".join(lines)


def next_assignment(plan: CareerPlan) -> str:
    sessions = sorted(plan.sessions, key=lambda s: (s.date, s.start))
    if not sessions:
        questions = list(
            dict.fromkeys(t.needs_details for t in plan.tasks if t.needs_details and t.remaining)
        )
        return (
            ("I need a little more detail: " + " ".join(questions))
            if questions
            else (
                "No work is scheduled in the current window. Review constraints or refresh with replan."
            )
        )
    session = sessions[0]
    task = next(t for t in plan.tasks if t.id == session.task_id)
    checkpoint, _ = session_guidance(task, session.effort_start)
    waypoint = plan.trajectory.waypoints[task.source_waypoint]
    lines = [
        f"Next: {session.action or task.title}",
        f"When: {session.date} {session.start // 60:02d}:{session.start % 60:02d}; {session.minutes} minutes.",
        f"Why: {waypoint.outcome} supports your {plan.trajectory.target_role} target.",
    ]
    if checkpoint and session.minutes < checkpoint.minutes:
        lines.append(
            "This is one work block within the checkpoint. Save your progress; finish its checks across the remaining blocks."
        )
    lines.extend(f"{i}. {instruction}" for i, instruction in enumerate(session.instructions, 1))
    lines.extend(
        [
            "Produce: " + session.deliverable,
            "Done when: " + "; ".join(session.checks),
            f"Assignment ID: {task.id}. Use complete {task.id}: <evidence> only after the entire assignment passes its checks.",
            "Use progress <task_id> <completed_minutes> <actual_minutes>: <note> for partial progress.",
        ]
    )
    if task.resources:
        lines.append("Reference: " + task.resources[0])
    return "\n".join(lines)


class PlanningService:
    """One service per verified user request; tools cannot select another user's state."""

    def __init__(
        self,
        state: SessionState | None,
        today: date,
        allow_confirm: bool = False,
        now_minute: int = 0,
    ):
        self.state = (state or SessionState()).model_copy(deep=True)
        self.today = today
        self.now_minute = now_minute
        self.allow_confirm = allow_confirm
        self.lock = RLock()

    def _commit(self, candidate: SessionState) -> None:
        checked = SessionState.model_validate(candidate.model_dump(mode="json"))
        if checked.plan:
            result = validate_schedule(checked.plan)
            if not result.valid:
                raise ValueError("; ".join(result.errors))
            if self.state.plan:
                previous = {
                    t.id: t for t in self.state.plan.tasks if t.status in ("completed", "skipped")
                }
                current = {t.id: t for t in checked.plan.tasks}
                for tid, task in previous.items():
                    if tid not in current or current[tid].model_dump() != task.model_dump():
                        # Computed rank and session links may be refreshed, actual work may not.
                        keys = (
                            "status",
                            "evidence",
                            "completed_on",
                            "completed_minutes",
                            "actual_minutes",
                            "assessments",
                            "title",
                            "success_criteria",
                            "steps",
                        )
                        if tid not in current or any(
                            getattr(task, k) != getattr(current[tid], k) for k in keys
                        ):
                            raise ValueError("Completed work cannot be changed or removed")
        self.state = checked

    def _plan(self) -> CareerPlan:
        if self.state.plan is None:
            raise ValueError("Generate milestones from a validated trajectory first")
        return self.state.plan

    def _planning_input(self) -> CareerPlan:
        plan = self._plan().model_copy(deep=True)
        plan.as_of_minute = self.now_minute
        return plan

    def execute(self, operation: str, **kwargs) -> dict:
        with self.lock:
            method = getattr(self, f"op_{operation}", None)
            if method is None:
                return {"error": "Unknown planning capability"}
            previous = self.state.model_copy(deep=True)
            try:
                return method(**kwargs)
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                self.state = previous
                # Only domain errors are returned. Network/credential errors are handled at the brain boundary.
                return {"error": str(exc)[:1000], "state_preserved": True}

    def op_ingest_trajectory(self, raw: str) -> dict:
        trajectory = parse_trajectory(raw)
        if self.state.trajectory and self.state.trajectory.model_dump() == trajectory.model_dump():
            return {"message": "Trajectory already received; current work preserved."}
        if self.state.plan:
            raise ValueError(
                "A plan already exists. Use a separate session or explicitly reset before a new career trajectory"
            )
        candidate = self.state.model_copy(deep=True)
        candidate.trajectory = trajectory
        self._commit(candidate)
        return {
            "message": f"Received {trajectory.target_role}.",
            "missing_constraints": self.op_collect_constraints({})["missing_constraints"],
        }

    def op_collect_constraints(self, patch: dict) -> dict:
        candidate = self.state.model_copy(deep=True)
        candidate.constraints = update_constraints(candidate.constraints, patch)
        missing = []
        if candidate.constraints.weekly_minutes is None:
            missing.append("How many study hours per week are available?")
        if not (candidate.constraints.daily_windows or candidate.constraints.date_windows):
            missing.append("Which days and time windows are free for study?")
        if candidate.plan:
            if "current_proficiency" in patch:
                raise ValueError(
                    "Use assessment feedback to demonstrate mastery after a plan exists"
                )
            candidate.plan = (
                replan_schedule(
                    self._planning_input(),
                    self.today,
                    patch,
                    "Updated constraints: " + ", ".join(sorted(patch)),
                )
                if patch
                else candidate.plan
            )
        self._commit(candidate)
        return {
            "constraints": self.state.constraints.model_dump(mode="json"),
            "missing_constraints": missing,
            "message": "Constraints validated.",
        }

    def op_generate_milestones(self) -> dict:
        if not self.state.trajectory:
            raise ValueError("Ingest a PathFinder schema 2.0 trajectory first")
        if self.state.plan:
            return {
                "milestones": [m.model_dump(mode="json") for m in self.state.plan.milestones],
                "message": "Existing stable milestones preserved.",
            }
        candidate = self.state.model_copy(deep=True)
        candidate.plan = decompose(candidate.trajectory, candidate.constraints, self.today)
        candidate.plan.as_of_minute = self.now_minute
        self._commit(candidate)
        return {
            "milestones": [m.model_dump(mode="json") for m in self.state.plan.milestones],
            "tasks": [t.model_dump(mode="json") for t in self.state.plan.tasks],
        }

    def op_decompose_goals(
        self, task_proposals: list[dict] | None = None, source: str = "llm"
    ) -> dict:
        if self.state.plan is None:
            self.op_generate_milestones()
        candidate = self.state.model_copy(deep=True)
        if task_proposals:
            candidate.plan = refine_tasks(self._plan(), task_proposals, source=source)
            candidate.plan.sessions = []
            for task in candidate.plan.tasks:
                task.schedule_ids = []
            candidate.plan.status = "draft"
            candidate.plan.changes.append("Refined pending task deliverables and estimates.")
        self._commit(candidate)
        return {
            "objective_id": self._plan().objective_id,
            "tasks": [t.model_dump(mode="json") for t in self._plan().tasks],
            "hierarchy": {
                key: [g.model_dump(mode="json") for g in getattr(self._plan(), key)]
                for key in ("milestones", "semester_goals", "monthly_goals", "weekly_goals")
            },
        }

    def op_build_dependencies(self) -> dict:
        return self._plan().graph.model_dump(mode="json")

    def op_rank_tasks(self) -> dict:
        p = self._plan()
        return {
            "scores": rank_tasks(p.tasks, build_dependencies(p.tasks), p.constraints, self.today),
            "assumption": "Initial engineering heuristic, not empirically validated.",
        }

    def op_generate_schedule(self) -> dict:
        candidate = self.state.model_copy(deep=True)
        candidate.plan = replan_schedule(self._planning_input(), self.today)
        self._commit(candidate)
        return {
            "summary": summarize(self._plan()),
            "validation": self._plan().validation.model_dump(mode="json"),
        }

    def op_validate_schedule(self) -> dict:
        return validate_schedule(self._plan()).model_dump(mode="json")

    def op_process_feedback(self, feedback: dict) -> dict:
        candidate = self.state.model_copy(deep=True)
        candidate.plan = process_feedback(
            self._planning_input(), ProgressFeedback.model_validate(feedback), self.today
        )
        candidate.constraints = candidate.plan.constraints
        self._commit(candidate)
        return {
            "summary": summarize(self._plan()),
            "performance": self._plan().performance,
            "changes": self._plan().changes[-10:],
        }

    def op_replan_schedule(self, constraints_patch: dict | None = None) -> dict:
        return (
            self.op_collect_constraints(constraints_patch)
            if constraints_patch
            else self.op_generate_schedule()
        )

    def op_compare_scenarios(self, scenarios: list[dict]) -> dict:
        if not 1 <= len(scenarios) <= 4:
            raise ValueError("Compare one to four constraint patches")
        results = []
        for patch in scenarios:
            p = replan_schedule(self._planning_input(), self.today, patch)
            results.append(
                {
                    "constraints": patch,
                    "scheduled_minutes": sum(s.minutes for s in p.sessions),
                    "task_minutes_remaining": sum(t.remaining for t in p.tasks),
                    "conflicts": [c.model_dump(mode="json") for c in p.validation.conflicts],
                    "deadline": p.constraints.target_deadline.isoformat()
                    if p.constraints.target_deadline
                    else None,
                }
            )
        return {"scenarios": results, "message": "Comparison only; active plan unchanged."}

    def op_explain_task(self, task_id: str) -> dict:
        p = self._plan()
        task = next((t for t in p.tasks if t.id == task_id), None)
        if task is None:
            raise ValueError("Unknown task ID")
        weekly = next(g for g in p.weekly_goals if g.id == task.parent_id)
        monthly = next(g for g in p.monthly_goals if g.id == weekly.parent_id)
        semester = next(g for g in p.semester_goals if g.id == monthly.parent_id)
        milestone = next(g for g in p.milestones if g.id == semester.parent_id)
        return {
            "task": task.model_dump(mode="json"),
            "target_role": p.trajectory.target_role,
            "trace": [p.objective_id, milestone.id, semester.id, monthly.id, weekly.id, task.id],
            "source_waypoint": p.trajectory.waypoints[task.source_waypoint].model_dump(mode="json"),
            "prerequisites": task.prerequisites,
            "unblocks": [b for a, b in p.graph.edges if a == task.id],
        }

    def op_confirm_plan(self) -> dict:
        if not self.allow_confirm:
            raise ValueError("Ask the student to review the draft and explicitly send confirm plan")
        p = self._plan()
        if p.status == "confirmed":
            return {"message": "This plan revision is already confirmed.", "version": p.version}
        # Recompute feasibility from domain inputs; never trust model-supplied validation flags.
        if p.as_of != self.today or any(
            s.date == self.today and s.start < self.now_minute for s in p.sessions
        ):
            candidate = self.state.model_copy(deep=True)
            candidate.plan = replan_schedule(
                self._planning_input(),
                self.today,
                reason="Elapsed time required a new draft; please review before confirmation",
            )
            self._commit(candidate)
            return {"summary": summarize(candidate.plan)}
        checked = GreedyScheduler().generate(self._planning_input(), self.today)
        if not checked.validation.valid or checked.validation.conflicts:
            raise ValueError(
                "This plan is still a draft because a few things don't fit your week yet, like "
                + " and ".join(c.message.rstrip(".").lower()[:1] + c.message.rstrip(".")[1:]
                               for c in checked.validation.conflicts[:2])
            )
        candidate = self.state.model_copy(deep=True)
        checked.version += 1
        checked.status = "confirmed"
        checked.revisions.append(
            PlanRevision(
                version=checked.version,
                date=self.today,
                reason="Student confirmed the reviewed revision",
                changes=list(checked.changes),
            )
        )
        checked.changes = []
        candidate.plan = checked
        candidate.confirmed_plan = checked.model_copy(deep=True)
        self._commit(candidate)
        return {"message": "Plan confirmed.", "plan": checked.model_dump(mode="json")}


def export_plan(plan: CareerPlan) -> dict:
    checked = CareerPlan.model_validate(plan.model_dump(mode="json"))
    valid = validate_schedule(checked)
    if checked.status != "confirmed" or not valid.valid or checked.validation.conflicts:
        raise ValueError("Only validated, conflict-free confirmed plans may be handed off")
    return PlanHandoff(handoff_id=f"{checked.id}:{checked.version}", plan=checked).model_dump(
        mode="json", exclude_none=True
    )


def json_result(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)
