"""Deterministic greedy scheduler with an independent hard-constraint validator.

Integer local-clock minutes and an explicit timezone are used throughout. This
interface can be implemented by a CP-SAT solver without changing domain models.
"""

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Protocol

from .decomposer import attach_schedule_goals, stable_id, sync_timebound_tasks
from .dependencies import build_dependencies
from .guidance import session_guidance, skill_family
from .prioritization import effective_deadlines, rank_tasks
from .schemas import CareerPlan, Conflict, PlanningConstraints, ScheduledSession, ValidationResult


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def canonical_skill(skill: str) -> str:
    """Stable weekly-focus identity; reviewed exercise-family aliases count together."""
    family = skill_family(skill)
    if family:
        return family
    return " ".join(re.sub(r"[^a-z0-9+#. ]", " ", str(skill or "").casefold()).split())


def task_skill_sets(plan: CareerPlan) -> dict[str, frozenset[str]]:
    """Skills exercised by each task, including projects/reviews through prerequisites."""
    by_id = {task.id: task for task in plan.tasks}
    memo: dict[str, frozenset[str]] = {}

    def visit(task_id: str, visiting: frozenset[str] = frozenset()) -> frozenset[str]:
        if task_id in memo:
            return memo[task_id]
        if task_id in visiting or task_id not in by_id:
            return frozenset()
        task = by_id[task_id]
        if task.skill:
            value = canonical_skill(task.skill)
            result = frozenset([value]) if value else frozenset()
        elif task.category in ("project", "review", "remediation"):
            result = frozenset().union(*(visit(pid, visiting | {task_id}) for pid in task.prerequisites))
        else:
            result = frozenset()
        memo[task_id] = result
        return result

    return {task_id: visit(task_id) for task_id in by_id}


def _skill_allowed(existing: set[str], candidate: frozenset[str], limit: int) -> bool:
    if not candidate or candidate <= existing:
        return True
    # Legacy studied history may already exceed the cap. Preserve it, but introduce no new skill.
    if len(existing) > limit:
        return False
    return len(existing | candidate) <= limit


def week_budget(constraints: PlanningConstraints, day: date) -> int:
    raw = constraints.weekly_overrides.get(monday(day), constraints.weekly_minutes or 0)
    return raw * (100 - constraints.buffer_percent) // 100


def plan_week_budget(plan: CareerPlan, day: date) -> int:
    return week_budget(plan.constraints, day) * plan.sustainable_percent // 100


def free_windows(c: PlanningConstraints, day: date) -> list[tuple[int, int]]:
    if day in c.unavailable_dates:
        return []
    windows = [
        (w.start, w.end) for w in c.date_windows.get(day, c.daily_windows.get(day.weekday(), []))
    ]
    for commitment in (b for b in c.commitments if b.date == day):
        split = []
        for start, end in windows:
            if commitment.end <= start or commitment.start >= end:
                split.append((start, end))
            else:
                if start < commitment.start:
                    split.append((start, commitment.start))
                if commitment.end < end:
                    split.append((commitment.end, end))
        windows = split
    return sorted(windows)


def day_budget(c: PlanningConstraints, day: date) -> int:
    percent = min(
        (p.capacity_percent for p in c.exam_periods if p.start <= day <= p.end), default=100
    )
    return (
        min(c.daily_limit_minutes, sum(end - start for start, end in free_windows(c, day)))
        * percent
        // 100
    )


class Scheduler(Protocol):
    def generate(self, plan: CareerPlan, today: date) -> CareerPlan: ...


def _completion_deadlines(
    plan: CareerPlan,
    today: date,
    sessions: list[ScheduledSession],
    remaining: dict[str, int],
    deadlines: dict,
) -> list[Conflict]:
    conflicts = []
    end = today + timedelta(days=plan.constraints.horizon_days - 1)
    for task in plan.tasks:
        deadline = deadlines[task.id]
        if not task.mandatory or task.remaining == 0 or deadline is None:
            continue
        if deadline <= end and (
            remaining[task.id] > 0
            or any(s.date > deadline for s in sessions if s.task_id == task.id)
        ):
            conflicts.append(
                Conflict(
                    code="deadline_capacity",
                    task_ids=[task.id],
                    message=f"{task.title} cannot finish by {deadline} under the current greedy allocation.",
                    alternatives=[
                        "Extend the deadline",
                        "Increase available time",
                        "Reduce optional work",
                        "Try a different allocation or future CP-SAT solver",
                    ],
                )
            )
    return conflicts


class GreedyScheduler:
    def generate(self, plan: CareerPlan, today: date) -> CareerPlan:
        result = plan.model_copy(deep=True)
        c = result.constraints
        result = sync_timebound_tasks(result, today)
        if c.weekly_minutes is None or not (c.daily_windows or c.date_windows):
            raise ValueError("Provide weekly study minutes and daily availability windows first")
        result.as_of = today
        result.graph = build_dependencies(result.tasks)
        scores = rank_tasks(result.tasks, result.graph, c, today)
        by_id = {t.id: t for t in result.tasks}
        skills_by_task = task_skill_sets(result)
        deadlines = effective_deadlines(result.tasks, result.graph, c.target_deadline)
        # A required descendant makes its prerequisites deadline-critical too.
        critical = {t.id for t in result.tasks if t.mandatory}
        for tid in reversed(result.graph.topological_order):
            if tid in critical:
                critical.update(by_id[tid].prerequisites)
        remaining = {t.id: t.remaining for t in result.tasks}
        done = {t.id for t in result.tasks if t.remaining == 0}
        historical = {s.id: s.model_copy(deep=True) for s in result.history}
        for session in result.sessions:
            if session.date < today:
                data = session.model_dump()
                if session.status == "planned":
                    data["status"] = "elapsed"
                historical[session.id] = ScheduledSession.model_validate(data)
        result.history = sorted(historical.values(), key=lambda s: (s.date, s.start, s.id))
        prior = {(s.date, s.start): s.task_id for s in result.sessions if s.date >= today}
        # Historical events already occupying this week consume its real capacity.
        weekly_used = defaultdict(int)
        daily_used = defaultdict(int)
        weekly_skills: dict[date, set[str]] = defaultdict(set)
        fixed = []
        for s in result.history:
            if s.status in ("completed", "partial"):
                weekly_used[monday(s.date)] += s.actual_minutes
                daily_used[s.date] += s.actual_minutes
                if s.actual_minutes:
                    weekly_skills[monday(s.date)].update(skills_by_task.get(s.task_id, frozenset()))
            if s.date >= today:
                fixed.append(s)
        for audit in result.feedback_audit:
            observed = date.fromisoformat(audit["observed_on"])
            weekly_used[monday(observed)] += audit["unallocated_actual_minutes"]
            daily_used[observed] += audit["unallocated_actual_minutes"]
        actual_weekly = dict(weekly_used)
        sessions = []
        last_task = None
        skill_limit_blocked: set[str] = set()
        for offset in range(c.horizon_days):
            day = today + timedelta(days=offset)
            daily_remaining = max(0, day_budget(c, day) - daily_used[day])
            for start, end in free_windows(c, day):
                cursor = max(start, result.as_of_minute if offset == 0 else 0)
                while cursor < end:
                    overlapping = [
                        s for s in fixed if s.date == day and s.end > cursor and s.start < end
                    ]
                    busy = next((s for s in overlapping if s.start <= cursor < s.end), None)
                    if busy:
                        cursor = busy.end
                        continue
                    slot_end = min([end] + [s.start for s in overlapping if s.start > cursor])
                    capacity = min(
                        slot_end - cursor,
                        daily_remaining,
                        max(0, plan_week_budget(result, day) - weekly_used[monday(day)]),
                        c.max_session_minutes,
                    )
                    if capacity <= 0:
                        break
                    otherwise_eligible = [
                        t
                        for t in result.tasks
                        if remaining[t.id] > 0
                        and not t.needs_details
                        and set(t.prerequisites) <= done
                        and (deadlines[t.id] is None or day <= deadlines[t.id])
                    ]
                    week = monday(day)
                    eligible = [
                        task for task in otherwise_eligible
                        if _skill_allowed(weekly_skills[week], skills_by_task.get(task.id, frozenset()),
                                          c.max_active_skills_per_week)
                    ]
                    skill_limit_blocked.update(task.id for task in otherwise_eligible if task not in eligible)
                    if not eligible:
                        break
                    # Soft preferred days: defer only if enough same-week preferred time remains.
                    if c.preferred_days and day.weekday() not in c.preferred_days:
                        preferred_capacity = sum(
                            day_budget(c, day + timedelta(days=n))
                            for n in range(1, min(c.horizon_days - offset, 7 - day.weekday()))
                            if (day + timedelta(days=n)).weekday() in c.preferred_days
                        )
                        urgent = any(
                            deadlines[t.id]
                            and deadlines[t.id] <= day + timedelta(days=6 - day.weekday())
                            for t in eligible
                        )
                        if (
                            not urgent
                            and preferred_capacity
                            >= plan_week_budget(result, day) - weekly_used[monday(day)]
                        ):
                            break

                    def key(task):
                        deadline = deadlines[task.id] or date.max
                        mandatory_deadline = deadline if task.id in critical else date.max
                        stability = 0.03 if prior.get((day, cursor)) == task.id else 0
                        continuity = 0.02 if last_task == task.id else 0
                        # Earliest mandatory deadline overrides heuristic ranking.
                        return (
                            mandatory_deadline,
                            -(scores[task.id] + stability + continuity),
                            task.id,
                        )

                    task = min(eligible, key=key)
                    offset = task.estimated_minutes - remaining[task.id]
                    checkpoint, checkpoint_remaining = session_guidance(task, offset)
                    duration = min(capacity, remaining[task.id], checkpoint_remaining)
                    session = ScheduledSession(
                        id=stable_id(result.id, task.id, day, cursor, duration),
                        task_id=task.id,
                        date=day,
                        start=cursor,
                        end=cursor + duration,
                        minutes=duration,
                        step_key=checkpoint.key if checkpoint else "",
                        action=checkpoint.action if checkpoint else task.title,
                        instructions=checkpoint.instructions if checkpoint else [task.description],
                        deliverable=checkpoint.deliverable
                        if checkpoint
                        else "Existing plan artifact",
                        checks=checkpoint.checks if checkpoint else task.success_criteria,
                        effort_start=offset,
                        effort_end=offset + duration,
                    )
                    sessions.append(session)
                    cursor += duration
                    daily_remaining -= duration
                    weekly_used[monday(day)] += duration
                    weekly_skills[monday(day)].update(skills_by_task.get(task.id, frozenset()))
                    remaining[task.id] -= duration
                    last_task = task.id
                    if remaining[task.id] == 0:
                        done.add(task.id)
        result.sessions = sessions
        for task in result.tasks:
            task.priority_score = scores[task.id]
            task.schedule_ids = [s.id for s in sessions if s.task_id == task.id]
        conflicts = _completion_deadlines(result, today, sessions, remaining, deadlines)
        blocked_remaining = sorted(tid for tid in skill_limit_blocked if remaining.get(tid, 0) > 0)
        schedule_warnings = []
        if blocked_remaining:
            schedule_warnings.append(
                f"{len(blocked_remaining)} task(s) remain in the backlog because each calendar week allows at most "
                f"{c.max_active_skills_per_week} distinct active skills."
            )
        for week, skills in sorted(weekly_skills.items()):
            if len(skills) > c.max_active_skills_per_week:
                schedule_warnings.append(
                    f"Studied history for the week of {week} already contains {len(skills)} skills; "
                    "it was preserved and no additional skill was introduced."
                )
        detail_questions = list(
            dict.fromkeys(t.needs_details for t in result.tasks if t.needs_details and t.remaining)
        )
        if detail_questions:
            conflicts.append(
                Conflict(
                    code="task_details_needed",
                    message="A specialist assignment needs more detail before it can be scheduled.",
                    task_ids=[t.id for t in result.tasks if t.needs_details and t.remaining],
                    alternatives=detail_questions,
                )
            )
        if any(remaining.values()) and not sessions:
            conflicts.append(
                Conflict(
                    code="no_capacity",
                    message="No eligible work fits the available windows.",
                    task_ids=[tid for tid, minutes in remaining.items() if minutes],
                    alternatives=[
                        "Add free study windows",
                        "Increase weekly availability",
                        "Move unavailable dates or deadlines",
                    ],
                )
            )
        # Check distant deadlines with an optimistic capacity bound, without speculative daily tasks.
        for deadline in sorted(
            {d for d in deadlines.values() if d and d > today + timedelta(days=c.horizon_days - 1)}
        ):
            if (deadline - today).days > 3660:
                continue
            required = sum(
                t.remaining
                for t in result.tasks
                if t.id in critical and deadlines[t.id] and deadlines[t.id] <= deadline
            )
            capacity_by_week = defaultdict(int)
            for offset in range((deadline - today).days + 1):
                d = today + timedelta(days=offset)
                capacity_by_week[monday(d)] += max(0, day_budget(c, d) - daily_used[d])
            upper = sum(
                min(
                    value,
                    max(0, plan_week_budget(result, w) - actual_weekly.get(w, 0)),
                )
                for w, value in capacity_by_week.items()
            )
            if required > upper:
                conflicts.append(
                    Conflict(
                        code="deadline_capacity",
                        message=f"At least {required} minutes are required by {deadline}; at most {upper} fit.",
                        alternatives=[
                            "Extend the timeline",
                            "Increase availability",
                            "Reduce optional work",
                        ],
                    )
                )
        result = attach_schedule_goals(result)
        validation = validate_schedule(result)
        validation.conflicts = conflicts
        validation.warnings = [
            "Greedy allocation is deterministic, not proof of a globally optimal schedule.",
            *schedule_warnings,
        ]
        result.validation = validation
        if not validation.valid:
            raise ValueError(
                "Generated schedule failed validation: " + "; ".join(validation.errors)
            )
        return result


def validate_schedule(plan: CareerPlan) -> ValidationResult:
    try:
        plan = CareerPlan.model_validate(plan.model_dump(mode="json"))
    except ValueError as exc:
        return ValidationResult(valid=False, errors=[str(exc)])
    errors = []
    c = plan.constraints
    try:
        graph = build_dependencies(plan.tasks)
    except ValueError as exc:
        return ValidationResult(valid=False, errors=[str(exc)])
    if plan.graph != graph:
        errors.append("Stored dependency graph does not match the task prerequisites")
    by_id = {t.id: t for t in plan.tasks}
    milestones = {m.id: m for m in plan.milestones}
    levels = [plan.milestones, plan.semester_goals, plan.monthly_goals, plan.weekly_goals]
    known = {plan.objective_id}
    parents = {}
    all_ids = [plan.objective_id]
    for level in levels:
        for goal in level:
            if goal.parent_id not in known:
                errors.append(f"Invalid hierarchy parent: {goal.id}")
            if goal.parent_id in parents:
                parent = parents[goal.parent_id]
                if (
                    parent.milestone_id != goal.milestone_id
                    or parent.source_waypoint != goal.source_waypoint
                ):
                    errors.append(f"Goal crosses career source links: {goal.id}")
            if goal.milestone_id not in milestones or goal.source_waypoint >= len(
                plan.trajectory.waypoints
            ):
                errors.append(f"Invalid source waypoint: {goal.id}")
        parents = {g.id: g for g in level}
        known = set(parents)
        all_ids.extend(known)
    for task in plan.tasks:
        if task.parent_id not in known or task.milestone_id not in milestones:
            errors.append(f"Task has no valid career parent: {task.id}")
        elif (
            task.source_waypoint != milestones[task.milestone_id].source_waypoint
            or parents[task.parent_id].milestone_id != task.milestone_id
            or parents[task.parent_id].source_waypoint != task.source_waypoint
        ):
            errors.append(f"Task source does not match milestone: {task.id}")
        if task.source_waypoint >= len(plan.trajectory.waypoints):
            errors.append(f"Unknown waypoint: {task.id}")
        if task.remaining == 0 and task.status in ("completed", "skipped"):
            for parent in task.prerequisites:
                if by_id[parent].status not in ("completed", "skipped"):
                    errors.append(f"Completed task has unfinished prerequisite: {task.id}")
    all_ids.extend(by_id)
    if len(all_ids) != len(set(all_ids)):
        errors.append("Hierarchy and task identifiers must be globally unique")
    if len({s.id for s in plan.sessions + plan.history}) != len(plan.sessions + plan.history):
        errors.append("Duplicate session identifier")
    daily, weekly, allocated = defaultdict(int), defaultdict(int), defaultdict(int)
    skills_by_task = task_skill_sets(plan)
    history_skills: dict[date, set[str]] = defaultdict(set)
    past_fixed = [s for s in plan.history if s.status in ("completed", "partial")]
    for s in past_fixed:
        daily[s.date] += s.actual_minutes
        weekly[monday(s.date)] += s.actual_minutes
        if s.actual_minutes:
            history_skills[monday(s.date)].update(skills_by_task.get(s.task_id, frozenset()))
    weekly_skills = defaultdict(set, {week: set(skills) for week, skills in history_skills.items()})
    for audit in plan.feedback_audit:
        observed = date.fromisoformat(audit["observed_on"])
        daily[observed] += audit["unallocated_actual_minutes"]
        weekly[monday(observed)] += audit["unallocated_actual_minutes"]
    ordered = sorted(plan.sessions, key=lambda s: (s.date, s.start, s.id))
    # Completed prerequisites are available only after their reported completion date.
    finished = {
        t.id: (t.completed_on, 0) for t in plan.tasks if t.status in ("completed", "skipped")
    }
    deadlines = effective_deadlines(plan.tasks, graph, c.target_deadline)
    previous = None
    for s in ordered:
        if s.task_id not in by_id:
            errors.append(f"Unknown scheduled task: {s.task_id}")
            continue
        task = by_id[s.task_id]
        goal = next((w for w in plan.weekly_goals if w.id == s.weekly_goal_id), None)
        if (
            goal is None
            or goal.milestone_id != task.milestone_id
            or not goal.start <= s.date <= goal.end
        ):
            errors.append(f"Daily session has no matching weekly goal: {s.id}")
        if s.status != "planned":
            errors.append(f"Actual session must be in history: {s.id}")
        if not plan.as_of <= s.date < plan.as_of + timedelta(days=c.horizon_days):
            errors.append(f"Session outside rolling horizon: {s.id}")
        if s.date == plan.as_of and s.start < plan.as_of_minute:
            errors.append(f"Session is earlier than the current planning time: {s.id}")
        if s.minutes > c.max_session_minutes:
            errors.append(f"Session too long: {s.id}")
        if previous and previous.date == s.date and previous.end > s.start:
            errors.append(f"Overlapping sessions: {s.id}")
        previous = s
        if any(h.date == s.date and h.start < s.end and s.start < h.end for h in past_fixed):
            errors.append(f"Session overlaps completed work: {s.id}")
        if not any(start <= s.start < s.end <= end for start, end in free_windows(c, s.date)):
            errors.append(f"Session outside free availability: {s.id}")
        daily[s.date] += s.minutes
        weekly[monday(s.date)] += s.minutes
        week = monday(s.date)
        task_skills = skills_by_task.get(s.task_id, frozenset())
        if not _skill_allowed(weekly_skills[week], task_skills, c.max_active_skills_per_week):
            errors.append(f"Weekly active-skill limit exceeded: {week}")
        weekly_skills[week].update(task_skills)
        offset = task.completed_minutes + allocated[s.task_id]
        checkpoint, checkpoint_remaining = session_guidance(task, offset)
        if task.needs_details:
            errors.append(f"Task is missing required assignment details: {task.id}")
        if task.steps:
            if (
                checkpoint is None
                or s.step_key != checkpoint.key
                or s.action != checkpoint.action
                or s.instructions != checkpoint.instructions
                or s.deliverable != checkpoint.deliverable
                or s.checks != checkpoint.checks
                or s.minutes > checkpoint_remaining
                or s.effort_start != offset
                or s.effort_end != offset + s.minutes
            ):
                errors.append(
                    f"Session guidance does not match the planned work checkpoint: {s.id}"
                )
        allocated[s.task_id] += s.minutes
        if daily[s.date] > day_budget(c, s.date):
            errors.append(f"Daily capacity exceeded: {s.date}")
        if weekly[monday(s.date)] > plan_week_budget(plan, s.date):
            errors.append(f"Weekly capacity exceeded: {s.date}")
        if allocated[s.task_id] > task.remaining:
            errors.append(f"Task overallocated: {task.id}")
        for prerequisite in task.prerequisites:
            finish = finished.get(prerequisite)
            if finish is None or finish[0] is None or finish > (s.date, s.start):
                errors.append(f"Prerequisite ordering violated: {task.id}")
        if deadlines[task.id] and s.date > deadlines[task.id]:
            errors.append(f"Task scheduled beyond deadline: {task.id}")
        if allocated[s.task_id] == task.remaining:
            finished[s.task_id] = (s.date, s.end)
    for task in plan.tasks:
        expected = [s.id for s in plan.sessions if s.task_id == task.id]
        if task.schedule_ids != expected:
            errors.append(f"Stale task-session links: {task.id}")
    return ValidationResult(valid=not errors, errors=errors)
