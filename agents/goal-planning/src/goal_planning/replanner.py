"""Feedback policies and rolling revisions. Completion counters are cumulative."""

from datetime import date

from .decomposer import stable_id
from .dependencies import build_dependencies
from .scheduler import GreedyScheduler
from .schemas import (
    CareerPlan,
    LearningStep,
    LearningTask,
    PlanningConstraints,
    ProgressFeedback,
    ScheduledSession,
)


def update_constraints(current: PlanningConstraints, patch: dict) -> PlanningConstraints:
    data = current.model_dump(mode="json")
    data.update(patch)
    return PlanningConstraints.model_validate(data)


def replan_schedule(
    plan: CareerPlan,
    today: date,
    patch: dict | None = None,
    reason: str = "Rolling-horizon refresh",
) -> CareerPlan:
    result = plan.model_copy(deep=True)
    if patch:
        result.constraints = update_constraints(result.constraints, patch)
    result.status = "draft"
    result.changes = list(dict.fromkeys([*result.changes, reason]))
    return GreedyScheduler().generate(result, today)


def process_feedback(plan: CareerPlan, feedback: ProgressFeedback, today: date) -> CareerPlan:
    if feedback.plan_id != plan.id:
        raise ValueError("Feedback refers to another plan")
    if feedback.feedback_id in plan.processed_feedback:
        return plan.model_copy(deep=True)
    if feedback.plan_version != plan.version:
        raise ValueError("Feedback version is stale; request the current confirmed plan")
    if feedback.observed_on > today or feedback.observed_on < plan.start:
        raise ValueError("Feedback observation date is outside the active plan history")
    if feedback.career_change:
        raise ValueError(
            "Career change requires a revised trajectory from PathFinder; current plan preserved"
        )
    result = plan.model_copy(deep=True)
    by_id = {t.id: t for t in result.tasks}
    known_sessions = {s.id: s for s in result.sessions + result.history}
    expected, achieved, unallocated = 0, 0, 0
    retired = set()
    changes = []
    ordered_updates = sorted(
        feedback.updates,
        key=lambda u: result.graph.topological_order.index(u.task_id) if u.task_id in by_id else -1,
    )
    for update in ordered_updates:
        if update.task_id not in by_id:
            raise ValueError("Feedback includes an unknown task ID")
        task = by_id[update.task_id]
        if task.status in ("completed", "skipped"):
            raise ValueError(
                "Completed work is immutable; submit new evidence as a separate assessment task"
            )
        if (
            update.completed_minutes < task.completed_minutes
            or update.actual_minutes < task.actual_minutes
        ):
            raise ValueError("Cumulative progress counters cannot decrease")
        if update.completed_minutes > task.estimated_minutes:
            raise ValueError("Completed effort exceeds the task estimate")
        if update.status in ("completed", "mastered"):
            if not update.evidence.strip():
                raise ValueError("Completion requires measurable evidence")
            if any(by_id[p].status not in ("completed", "skipped") for p in task.prerequisites):
                raise ValueError(
                    "Complete prerequisites before reporting the dependent task complete"
                )
        if update.status == "mastered" and (
            not update.assessment or update.assessment.score < 0.85
        ):
            raise ValueError(
                "Mastery-based skipping requires assessment evidence and a score >= 0.85"
            )
        if update.status == "partial" and update.completed_minutes >= task.estimated_minutes:
            raise ValueError("Use completed status when the entire estimated task is complete")
        if update.status == "missed" and update.completed_minutes != task.completed_minutes:
            raise ValueError("Missed status cannot add completed effort")
        actual_delta = update.actual_minutes - task.actual_minutes
        selected = []
        for sid in update.session_ids:
            session = known_sessions.get(sid)
            if (
                session is None
                or session.task_id != task.id
                or session.status not in ("planned", "elapsed")
            ):
                raise ValueError(
                    "Session ID is unknown, already processed, or belongs to another task"
                )
            if session.date > feedback.observed_on or sid in retired:
                raise ValueError("Cannot report a future or duplicate session")
            selected.append(session)
            retired.add(sid)
        expected += sum(s.minutes for s in selected) or task.remaining
        completed = (
            task.estimated_minutes
            if update.status in ("completed", "mastered")
            else update.completed_minutes
        )
        achieved += max(0, completed - task.completed_minutes)
        data = task.model_dump()
        data.update(
            completed_minutes=completed,
            actual_minutes=update.actual_minutes,
            status={"mastered": "skipped", "missed": task.status}.get(update.status, update.status),
            evidence=update.evidence or task.evidence,
        )
        if update.status in ("completed", "mastered"):
            data["completed_on"] = feedback.observed_on
        if update.assessment:
            data["assessments"].append(update.assessment.model_dump())
        revised = LearningTask.model_validate(data)
        by_id[task.id] = revised
        allocated_actual = 0
        for s in selected:
            actual = min(s.minutes, max(0, actual_delta - allocated_actual))
            allocated_actual += actual
            sd = s.model_dump()
            sd.update(
                status="missed"
                if update.status == "missed"
                else "completed"
                if update.status in ("completed", "mastered")
                else "partial",
                actual_minutes=actual,
            )
            result.history = [h for h in result.history if h.id != s.id]
            result.history.append(ScheduledSession.model_validate(sd))
        unallocated += max(0, actual_delta - allocated_actual)
        if update.status == "missed":
            result.missed_count += max(1, len(selected))
            changes.append(
                f"Reschedule unfinished work for {task.id}; reported cause: {update.reason}."
            )
            if update.reason == "duration_estimate":
                td = revised.model_dump()
                extra = max(30, revised.remaining // 4)
                td["estimated_minutes"] += extra
                if revised.steps:
                    previous_step = revised.steps[-1]
                    additions = []
                    while extra:
                        minutes = min(120, extra)
                        extra -= minutes
                        additions.append(
                            LearningStep(
                                key=stable_id(task.id, feedback.feedback_id, len(additions)),
                                action=f"Finish the extra work and recheck {previous_step.action.lower()} ({len(additions) + 1})",
                                minutes=minutes,
                                instructions=list(previous_step.instructions),
                                deliverable=previous_step.deliverable,
                                checks=list(previous_step.checks),
                            )
                        )
                    td["steps"] = [s.model_dump() for s in revised.steps + additions]
                by_id[task.id] = LearningTask.model_validate(td)
                changes.append(
                    "Increased the underestimated effort; no motivation inference was made."
                )
        elif update.status == "mastered":
            changes.append(f"Skipped redundant work for {task.id} using demonstrated mastery.")
        else:
            changes.append(f"{task.id}: {update.status}; preserved cumulative evidence and effort.")
        if update.assessment and update.assessment.score < 0.6:
            rem_id = stable_id(task.id, "remediation", feedback.feedback_id)
            completed_task = revised.status in ("completed", "skipped")
            remediation = LearningTask(
                id=rem_id,
                parent_id=task.parent_id,
                milestone_id=task.milestone_id,
                source_waypoint=task.source_waypoint,
                title=f"Correct assessment errors and repeat the rubric: {task.skill or task.title}",
                description="Review incorrect assessment items, produce corrected work, then reassess.",
                skill=task.skill,
                gap_type=task.gap_type,
                category="remediation",
                estimated_minutes=60,
                prerequisites=[task.id] if completed_task else list(task.prerequisites),
                success_criteria=[
                    "Correct each failed rubric item and record a reassessment score >= 0.60"
                ],
                relevance=task.relevance,
                gap_severity=1,
                created_on=today,
                deadline=task.deadline,
                steps=[
                    LearningStep(
                        key="inspect-errors",
                        action="Inspect the failed assessment checks",
                        minutes=30,
                        instructions=[
                            "Compare the submitted artifact against the task's existing completion checks.",
                            "List each failed check, the observed error and a proposed correction.",
                        ],
                        deliverable="assessment_corrections.txt",
                        checks=["Each correction is linked to a failed check and evidence."],
                    ),
                    LearningStep(
                        key="reassess",
                        action="Correct the artifact and repeat the failed checks",
                        minutes=30,
                        instructions=[
                            "Apply the listed corrections to the existing artifact.",
                            "Repeat the failed checks and record the new assessment result; keep failures visible.",
                        ],
                        deliverable="corrected_artifact and reassessment.txt",
                        checks=["The report records old/new results and any unresolved checks."],
                    ),
                ],
                guidance_source="curated",
            )
            by_id[rem_id] = remediation
            if not completed_task:
                td = by_id[task.id].model_dump()
                td["prerequisites"] = [*td["prerequisites"], rem_id]
                by_id[task.id] = LearningTask.model_validate(td)
            changes.append(f"Inserted targeted remediation {rem_id} after a low assessment score.")
    for tid, deadline in feedback.deadlines.items():
        if tid not in by_id or by_id[tid].status in ("completed", "skipped"):
            raise ValueError("Deadline updates require an existing unfinished task")
        by_id[tid].deadline = deadline
        changes.append(f"Changed deadline for {tid} to {deadline}.")
    for tid, priority in feedback.priorities.items():
        if tid not in by_id or by_id[tid].status in ("completed", "skipped"):
            raise ValueError("Priority updates require an existing unfinished task")
        by_id[tid].user_priority = priority
        changes.append(f"Updated priority for {tid}.")
    result.tasks = list(by_id.values())
    result.sessions = [s for s in result.sessions if s.id not in retired]
    result.graph = build_dependencies(result.tasks)
    if expected:
        observed = min(1.0, achieved / expected)
        alpha = result.constraints.ewma_alpha
        result.performance = alpha * observed + (1 - alpha) * result.performance
    if feedback.constraints_patch:
        result.constraints = update_constraints(result.constraints, feedback.constraints_patch)
        changes.append("Updated planning availability/constraints from feedback.")
    if result.missed_count >= 3:
        result.sustainable_percent = max(25, min(100, round(result.performance * 100)))
        changes.append(
            f"Repeated missed work: sustainable effort estimate is {result.performance:.0%}. "
            f"Future allocation is capped at {result.sustainable_percent}% of buffered capacity. "
            "Review conflicts, duration estimates and learning difficulty; adjust constraints as needed."
        )
    result.feedback_audit.append(
        {
            "feedback_id": feedback.feedback_id,
            "observed_on": feedback.observed_on.isoformat(),
            "unallocated_actual_minutes": unallocated,
            "reported_reasons": [u.reason for u in feedback.updates],
        }
    )
    result.processed_feedback.append(feedback.feedback_id)
    result.changes = [*result.changes, *changes]
    return replan_schedule(result, today, reason="Adapted to validated progress feedback")
