"""HTN-inspired domain decomposition with stable career-to-task traceability."""

import calendar
import hashlib
import re
from datetime import date, timedelta

from .ai_tasks import prefetch
from .dependencies import build_dependencies
from .guidance import (
    configure_task,
    configure_timebound_task,
    exercise_count,
    skill_family,
    validate_guidance,
)
from .schemas import (
    CareerMilestone,
    CareerPlan,
    CareerTrajectory,
    LearningTask,
    MonthlyGoal,
    PlanningConstraints,
    SemesterGoal,
    ValidationResult,
    WeeklyGoal,
)

# At most this many skill gaps become tasks per milestone (most severe first).
MAX_SKILLS_PER_MILESTONE = 3


def stable_id(*parts) -> str:
    return "gp_" + hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16]


def add_months(start: date, count: int) -> date:
    year, month = divmod(start.year * 12 + start.month - 1 + count, 12)
    return date(year, month + 1, min(start.day, calendar.monthrange(year, month + 1)[1]))


def decompose(
    trajectory: CareerTrajectory, constraints: PlanningConstraints, start: date
) -> CareerPlan:
    root = stable_id(trajectory.trajectory_id, "objective")
    finish = constraints.target_deadline or add_months(
        start, trajectory.selected_path.estimated_months
    )
    if finish < start:
        raise ValueError("Target career deadline is in the past")
    milestones, semesters, months, weeks, tasks = [], [], [], [], []
    deferred: list[str] = []
    assigned_skills: set[str] = set()
    skipped: list[str] = []
    semester_periods = [(s.start, s.end, s.label) for s in constraints.semesters]
    if not semester_periods:
        cursor = start
        while cursor <= finish:
            end = min(finish, cursor + timedelta(days=111))
            semester_periods.append((cursor, end, f"Planning semester {len(semester_periods) + 1}"))
            cursor = end + timedelta(days=1)
    for index, waypoint in enumerate(trajectory.waypoints):
        mid = stable_id(root, "milestone", index)
        match = re.search(r"(\d+)\s*-\s*(\d+)\s*months?", waypoint.target_horizon)
        begins = add_months(start, int(match[1])) if match else start
        ends = add_months(start, int(match[2])) if match else finish
        begins, ends = min(begins, finish), min(max(ends, begins), finish)
        criteria = waypoint.success_criteria or [
            "Provide a dated artifact demonstrating the outcome"
        ]
        milestone = CareerMilestone(
            id=mid,
            parent_id=root,
            milestone_id=mid,
            source_waypoint=index,
            title=waypoint.outcome,
            success_criteria=criteria,
            start=begins,
            end=ends,
            source_horizon=waypoint.target_horizon,
        )
        milestones.append(milestone)
        associated = []
        for pstart, pend, label in semester_periods:
            if pend < begins or pstart > ends:
                continue
            semester = SemesterGoal(
                id=stable_id(mid, "semester", pstart),
                parent_id=mid,
                milestone_id=mid,
                source_waypoint=index,
                title=f"{label}: {waypoint.outcome}",
                success_criteria=criteria,
                start=max(begins, pstart),
                end=min(ends, pend),
            )
            semesters.append(semester)
            associated.append(semester)
            cursor = semester.start
            while cursor <= semester.end:
                mend = min(semester.end, add_months(cursor.replace(day=1), 1) - timedelta(days=1))
                monthly = MonthlyGoal(
                    id=stable_id(semester.id, "month", cursor.year, cursor.month),
                    parent_id=semester.id,
                    milestone_id=mid,
                    source_waypoint=index,
                    title=f"Produce evidence toward: {waypoint.outcome}",
                    success_criteria=criteria,
                    start=cursor,
                    end=mend,
                )
                months.append(monthly)
                cursor = mend + timedelta(days=1)
        if not associated:
            raise ValueError(
                f"Academic semesters do not cover waypoint {index}; extend semester dates"
            )
        monthly = next(m for m in months if m.milestone_id == mid)
        weekly = WeeklyGoal(
            id=stable_id(monthly.id, "deliverable"),
            parent_id=monthly.id,
            milestone_id=mid,
            source_waypoint=index,
            title=f"Deliver: {waypoint.outcome}",
            success_criteria=criteria,
            start=monthly.start,
            end=min(monthly.end, monthly.start + timedelta(days=6)),
        )
        weeks.append(weekly)
        relevant_gaps = [
            g for g in trajectory.skill_gaps if g.skill.lower() in waypoint.outcome.lower()
        ]
        if index == 0:
            relevant_gaps += [
                g
                for g in trajectory.skill_gaps
                if not any(g.skill.lower() in w.outcome.lower() for w in trajectory.waypoints)
            ]
        # Rank by severity and size of the gap, then cap: a milestone gets a few focused skills, not every gap.
        # Low-priority gaps are skipped entirely; deferred ones are listed in the plan assumptions.
        ranked = sorted(
            {g.skill.lower(): g for g in relevant_gaps if g.priority != "low"}.values(),
            key=lambda g: (-{"high": 3, "medium": 2, "low": 1}[g.priority],
                           -(g.required_level - g.current_level)),
        )
        deferred += [g.skill for g in ranked[MAX_SKILLS_PER_MILESTONE:]]
        skipped += [g.skill for g in relevant_gaps if g.priority == "low"]
        relevant_gaps = [g for g in ranked if g.skill.lower() not in assigned_skills][:MAX_SKILLS_PER_MILESTONE]
        assigned_skills.update(g.skill.lower() for g in relevant_gaps)  # one task per skill per plan
        prereqs = []
        for gap in relevant_gaps:
            category = {
                "confirmed_gap": "practice",
                "missing_evidence": "diagnostic",
                "unverified": "demonstration",
            }[gap.gap_type]
            level = max(gap.current_level, constraints.current_proficiency.get(gap.skill, 0))
            if level >= gap.required_level and gap.gap_type == "confirmed_gap":
                category = "demonstration"  # Claimed proficiency still needs evidence.
            action = {
                "practice": "Build and evaluate an applied exercise",
                "diagnostic": "Complete a diagnostic work sample and record rubric results",
                "demonstration": "Produce a portfolio artifact and verify it against a rubric",
            }[category]
            tid = stable_id(mid, "gap", gap.skill, gap.gap_type)
            task = LearningTask(
                id=tid,
                parent_id=weekly.id,
                milestone_id=mid,
                source_waypoint=index,
                title=f"{action}: {gap.skill}",
                description=f"{action} for the requirement {waypoint.outcome}.",
                skill=gap.skill,
                gap_type=gap.gap_type,
                category=category,
                estimated_minutes=(
                    60
                    if category == "diagnostic"
                    else 120
                    if category == "demonstration"
                    else 120 * max(1, gap.required_level - level)
                ),
                difficulty=max(1, min(5, level + 1)),
                gap_severity={"high": 1.0, "medium": 0.6, "low": 0.3}[gap.priority],
                success_criteria=[
                    f"Provide an evaluated {gap.skill} artifact, record rubric results, "
                    f"and identify the evidence supporting level {gap.required_level}"
                ],
                created_on=start,
            )
            tasks.append(task)
            prereqs.append(tid)
        project_id = stable_id(mid, "deliverable")
        tasks.append(
            LearningTask(
                id=project_id,
                parent_id=weekly.id,
                milestone_id=mid,
                source_waypoint=index,
                title=f"Produce and evaluate a deliverable: {waypoint.outcome}",
                description="Create a concrete artifact and check every source success criterion; "
                "use existing strengths rather than repeat introductory material.",
                category="project",
                estimated_minutes=240,
                prerequisites=prereqs,
                success_criteria=criteria,
                created_on=start,
            )
        )
        tasks.append(
            LearningTask(
                id=stable_id(mid, "review"),
                parent_id=weekly.id,
                milestone_id=mid,
                source_waypoint=index,
                title=f"Review evidence: {waypoint.outcome}",
                description="Obtain feedback on the deliverable and record revisions against the rubric.",
                category="review",
                estimated_minutes=60,
                prerequisites=[project_id],
                success_criteria=[
                    "Record feedback, check each success criterion, and log a revised artifact"
                ],
                created_on=start,
            )
        )
    # Task identities and upstream links stay fixed while work becomes concrete.
    # AI contexts for every skill task and milestone project, fetched in parallel up front (no-op without a key).
    gap_by_skill = {g.skill.lower(): g for g in trajectory.skill_gaps}
    contexts: dict[str, dict] = {}
    for task in tasks:
        outcome = trajectory.waypoints[task.source_waypoint].outcome
        if task.skill and task.category in ("practice", "diagnostic", "demonstration"):
            gap = gap_by_skill.get(task.skill.lower())
            contexts[task.id] = {"subject": task.skill, "outcome": outcome, "role": trajectory.target_role,
                                 "kind": "skill", "current": gap.current_level if gap else 0,
                                 "required": gap.required_level if gap else 2}
        elif task.category == "project":
            contexts[task.id] = {"subject": "", "outcome": outcome, "role": trajectory.target_role,
                                 "kind": "project", "current": 0, "required": 2}
    prefetch(list(contexts.values()))
    upgraded = []
    family_uses: dict[str, int] = {}
    for task in tasks:
        waypoint = trajectory.waypoints[task.source_waypoint]
        family = skill_family(task.skill) if task.skill else None
        if family is None and not task.skill and re.search(r"\b(reach out|apply|network|interview)", waypoint.outcome, re.I):
            family = skill_family("networking")  # hiring milestones use the outreach/interview exercises
        if family is None and not task.skill:
            associated = [
                g for g in trajectory.skill_gaps if g.skill.lower() in waypoint.outcome.lower()
            ]
            if associated:
                family = skill_family(associated[0].skill)
            else:
                # Match full known skill names in the outcome, never infer requirements from a job title.
                for name in (
                    "machine learning",
                    "statistics",
                    "SQL",
                    "Python",
                    "stakeholder interviews",
                    "communication",
                ):
                    if name.lower() in waypoint.outcome.lower():
                        family = skill_family(name)
                        break
                if family is None and re.search(r"\b(reach out|apply|network)", waypoint.outcome, re.I):
                    family = skill_family("networking")  # outreach / application milestones
        advanced = task.difficulty >= 3
        variant = None
        if family and exercise_count(family):
            # Each skill (and each repeat project) gets the next unused exercise in its family; once a
            # family runs out, the skill gets its own generated or AI-written steps instead of a repeat.
            counter = f"{family}:project" if task.category == "project" else family
            uses = family_uses.get(counter, 0)
            family_uses[counter] = uses + 1
            if task.category == "project":
                variant = uses
            elif uses < exercise_count(family):
                variant = uses
            else:
                family = None
        elif family and task.skill:
            uses = family_uses.get(family, 0)  # built-in families: alternate levels, then stop repeating
            family_uses[family] = uses + 1
            if uses == 1:
                advanced = not advanced
            elif uses >= 2:
                family = None
        upgraded.append(
            configure_task(
                task,
                family,
                waypoint.outcome,
                waypoint.success_criteria,
                advanced=advanced,
                variant=variant,
                context=contexts.get(task.id),
            )
        )
    tasks = upgraded
    graph = build_dependencies(tasks)
    return CareerPlan(
        id=stable_id(root, "plan"),
        trajectory=trajectory,
        constraints=constraints,
        objective_id=root,
        start=start,
        as_of=start,
        milestones=milestones,
        semester_goals=semesters,
        monthly_goals=months,
        weekly_goals=weeks,
        tasks=tasks,
        graph=graph,
        validation=ValidationResult(valid=True),
        assumptions=[
            "Initial task effort and priority weights are engineering estimates, not validated forecasts.",
            "Source horizons are coarse goals. Only explicit deadlines are scheduling constraints.",
            "Academic semesters default to 16-week blocks unless actual dates are supplied.",
            "Offline assignments use a bounded skill exercise catalog; unsupported work needs student details. "
            "Initial exercises demonstrate progress, not the full career transition or required proficiency.",
            *([f"Saving these for later so the plan stays doable: {', '.join(dict.fromkeys(deferred))}"]
              if deferred else []),
            *([f"Left out as lower priority: {', '.join(dict.fromkeys(skipped))}"] if skipped else []),
        ],
    )


def refine_tasks(plan: CareerPlan, proposals: list[dict], source: str = "llm") -> CareerPlan:
    """Allow semantic refinement of pending tasks, preserving their identity and source links."""
    if source not in ("llm", "user"):
        raise ValueError("Invalid task guidance source")
    if len(proposals) > 100:
        raise ValueError("Too many task proposals")
    result = plan.model_copy(deep=True)
    by_id = {t.id: t for t in result.tasks}
    allowed = {
        "title",
        "description",
        "estimated_minutes",
        "success_criteria",
        "prerequisites",
        "difficulty",
        "relevance",
        "resources",
        "steps",
    }
    seen = set()
    for proposal in proposals:
        tid = proposal.get("id")
        if tid in seen or tid not in by_id or by_id[tid].status != "pending":
            raise ValueError("Refine only unique existing pending task IDs")
        if set(proposal) - allowed - {"id"}:
            raise ValueError("Task identity, hierarchy and progress cannot be changed by the LLM")
        seen.add(tid)
        data = by_id[tid].model_dump()
        data.update({k: v for k, v in proposal.items() if k != "id"})
        if "steps" in proposal:
            data["guidance_source"] = source
            data["needs_details"] = None
        by_id[tid] = LearningTask.model_validate(data)
        if (
            any(
                k in proposal
                for k in ("title", "description", "success_criteria", "estimated_minutes")
            )
            and "steps" not in proposal
        ):
            raise ValueError(
                "Refining task content requires concrete steps, outputs and completion checks"
            )
        validate_guidance(by_id[tid].steps)
        if re.fullmatch(r"(learn|study|understand)\s+\w+", by_id[tid].title, re.I):
            raise ValueError("Replace vague task titles with an observable deliverable")
    result.tasks = [by_id[t.id] for t in result.tasks]
    result.graph = build_dependencies(result.tasks)
    return result


def attach_schedule_goals(plan: CareerPlan) -> CareerPlan:
    """Link each daily session to an actual calendar week/month under its source milestone."""
    from .schemas import ScheduledSession

    semester_map = {s.id: s for s in plan.semester_goals}
    month_map = {m.id: m for m in plan.monthly_goals}
    week_map = {w.id: w for w in plan.weekly_goals}
    task_map = {t.id: t for t in plan.tasks}
    assigned = set()
    sessions = []
    for session in sorted(plan.sessions, key=lambda s: (s.date, s.start)):
        task = task_map[session.task_id]
        milestone = next(m for m in plan.milestones if m.id == task.milestone_id)
        semester = next(
            (
                s
                for s in semester_map.values()
                if s.milestone_id == milestone.id and s.start <= session.date <= s.end
            ),
            None,
        )
        if semester is None:
            academic = next(
                (p for p in plan.constraints.semesters if p.start <= session.date <= p.end), None
            )
            if plan.constraints.semesters and academic is None:
                raise ValueError(
                    "Study dates fall outside supplied semester periods; add a break period or semester"
                )
            begin = (
                academic.start
                if academic
                else plan.start
                + timedelta(days=max(0, (session.date - plan.start).days // 112) * 112)
            )
            end = academic.end if academic else begin + timedelta(days=111)
            semester = SemesterGoal(
                id=stable_id(milestone.id, "semester", begin),
                parent_id=milestone.id,
                milestone_id=milestone.id,
                source_waypoint=task.source_waypoint,
                title=f"Semester deliverables: {milestone.title}",
                success_criteria=milestone.success_criteria,
                start=begin,
                end=end,
            )
            semester_map[semester.id] = semester
        begin = max(semester.start, session.date.replace(day=1))
        end = min(semester.end, add_months(session.date.replace(day=1), 1) - timedelta(days=1))
        month_id = stable_id(semester.id, "month", session.date.year, session.date.month)
        if month_id not in month_map:
            month_map[month_id] = MonthlyGoal(
                id=month_id,
                parent_id=semester.id,
                milestone_id=milestone.id,
                source_waypoint=task.source_waypoint,
                title=f"Produce evidence: {milestone.title}",
                success_criteria=milestone.success_criteria,
                start=begin,
                end=end,
            )
        week_begin = max(begin, session.date - timedelta(days=session.date.weekday()))
        week_end = min(end, week_begin + timedelta(days=6 - week_begin.weekday()))
        wid = stable_id(month_id, "week", week_begin)
        if wid not in week_map:
            week_map[wid] = WeeklyGoal(
                id=wid,
                parent_id=month_id,
                milestone_id=milestone.id,
                source_waypoint=task.source_waypoint,
                title=f"Complete scheduled deliverables: {milestone.title}",
                success_criteria=task.success_criteria,
                start=week_begin,
                end=week_end,
            )
        if task.id not in assigned:
            task.parent_id = wid
            assigned.add(task.id)
        sd = session.model_dump()
        sd["weekly_goal_id"] = wid
        sessions.append(ScheduledSession.model_validate(sd))
    plan.sessions = sessions
    plan.semester_goals = list(semester_map.values())
    plan.monthly_goals = list(month_map.values())
    plan.weekly_goals = list(week_map.values())
    return plan


def sync_timebound_tasks(plan: CareerPlan, today: date) -> CareerPlan:
    """Turn explicitly supplied application/interview deadlines into traceable preparation."""
    if not plan.milestones:
        return plan
    first = plan.milestones[0]
    weekly = next(w for w in plan.weekly_goals if w.milestone_id == first.id)
    by_ref = {t.constraint_ref: t for t in plan.tasks if t.constraint_ref}
    for label, deadline in plan.constraints.application_deadlines.items():
        if label in by_ref:
            task = by_ref[label]
            if task.status not in ("completed", "skipped"):
                task.deadline = deadline
            continue
        interview = "interview" in label.lower()
        action = (
            "Prepare and rehearse three evidence-backed interview responses"
            if interview
            else "Assemble a role-specific evidence package and check application requirements"
        )
        plan.tasks.append(
            LearningTask(
                id=stable_id(plan.id, "timebound", label),
                parent_id=weekly.id,
                milestone_id=first.id,
                source_waypoint=first.source_waypoint,
                title=f"{action}: {label}",
                description=f"Use existing career evidence toward {plan.trajectory.target_role}; "
                "check the supplied deadline and document remaining preparation needs.",
                category="interview" if interview else "review",
                estimated_minutes=120 if interview else 60,
                deadline=deadline,
                relevance=1,
                user_priority=0.5,
                created_on=today,
                constraint_ref=label,
                success_criteria=(
                    ["Record three rehearsed answers, obtain feedback, and revise weak evidence"]
                    if interview
                    else [
                        "Produce a checked evidence package and a completed application checklist"
                    ]
                ),
            )
        )
    for ref, task in by_ref.items():
        if ref not in plan.constraints.application_deadlines and task.status not in (
            "completed",
            "skipped",
        ):
            task.deadline = None
    plan.tasks = [
        configure_timebound_task(t) if t.constraint_ref and not t.steps else t for t in plan.tasks
    ]
    return plan
