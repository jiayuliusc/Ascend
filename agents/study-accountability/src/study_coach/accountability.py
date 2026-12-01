"""Accountability: compare what was planned with what actually happened.

Inputs are GoalPlanner's scheduled sessions (the promise) and StudyCoach's session
records (what happened). Outputs:

* coverage: which due sessions this week were actually studied
* insights: adherence, sessions behind, slipping tasks, attention areas, focus quality
* one nudge for the UI, worded by persona, choosing the most useful thing to say

All deterministic: no LLM in the numbers.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from . import personas, stats
from .schemas import CoachState, PlannedSession, PlanView, SessionRecord

LOW_FOCUS_PERCENT = 70
MIN_JUDGED_MINUTES = 30


def _due(plan: PlanView, since: date, today: date, now_minute: int) -> list[PlannedSession]:
    """Sessions whose time has passed since ``since`` (missed ones were already rescheduled)."""
    return [
        s
        for s in plan.sessions
        if since <= s.date <= today
        and (s.date < today or s.end <= now_minute)
        and s.status != "missed"
    ]


def coverage(plan: PlanView, records: list[SessionRecord], today: date, now_minute: int) -> dict:
    """Match logged minutes to due sessions, earliest first.

    A due session counts as done when GoalPlanner already has it reported, or when at
    least half its planned minutes were logged that week (on its task first, then any
    unplanned study). Lenient on purpose: accountability, not grading.
    """
    monday = stats.week_start(today)
    due = _due(plan, monday, today, now_minute)
    pool: dict[str | None, float] = defaultdict(float)
    for r in records:
        if monday <= r.on <= today:
            key = r.task_id if plan.task(r.task_id) else None
            pool[key] += r.minutes
    # Minutes already turned into reported sessions must not cover a second session.
    for s in plan.sessions:
        if monday <= s.date <= today and s.status in ("completed", "partial") and s.task_id in pool:
            pool[s.task_id] = max(0.0, pool[s.task_id] - s.minutes)
    covered, uncovered = [], []
    for s in due:
        if not s.open:
            covered.append(s)
            continue
        need = s.minutes / 2
        for key in (s.task_id, None):
            take = min(pool[key], need)
            pool[key] -= take
            need -= take
        (covered if need <= 0 else uncovered).append(s)
    return {"due": due, "covered": covered, "uncovered": uncovered}


def next_session(plan: PlanView, today: date, now_minute: int) -> PlannedSession | None:
    for s in plan.sessions:
        task = plan.task(s.task_id)
        if not s.open or not task or task.done:
            continue
        if s.date > today or (s.date == today and s.end > now_minute):
            return s
    return None


def pending_minutes(state: CoachState, task_id: str) -> tuple[int, int]:
    """(focused, actual) minutes logged on a task that GoalPlanner has not reflected yet."""
    rs = [r for r in state.records if r.task_id == task_id and r.pending]
    return sum(r.minutes for r in rs), sum(r.actual_minutes for r in rs)


def insights(state: CoachState, today: date, now_minute: int) -> dict:
    plan = state.plan
    week = stats.weekly(state.records, plan, today)
    out = {
        "adherence": None,
        "due": 0,
        "behind": 0,
        "slipping": [],
        "attention": [],
        "readyToComplete": [],
        "productivity": week["productivity"],
        "topDistraction": week["top_distractions"][0]["name"] if week["top_distractions"] else None,
        "personalBestMinutes": week["personal_best_minutes"],
        "recommendations": [],
        "next": None,
    }
    if plan is None:
        out["recommendations"].append("confirm a plan so study time counts toward your goals.")
        return out
    cov = coverage(plan, state.records, today, now_minute)
    out["due"], out["behind"] = len(cov["due"]), len(cov["uncovered"])
    if cov["due"]:
        out["adherence"] = round(100 * len(cov["covered"]) / len(cov["due"]))
    by_task: dict[str, list[PlannedSession]] = defaultdict(list)
    for s in cov["uncovered"]:
        by_task[s.task_id].append(s)
    for task_id, missed in sorted(by_task.items(), key=lambda kv: (-len(kv[1]), kv[1][0].date)):
        t = plan.task(task_id)
        if t:
            out["slipping"].append({"taskId": t.id, "task": t.label, "sessions": len(missed), "minutes": sum(s.minutes for s in missed)})
    skills: dict[str, int] = defaultdict(int)
    for s in cov["uncovered"]:
        t = plan.task(s.task_id)
        if t:
            skills[(t.skill or t.category).lower()] += s.minutes
    out["attention"] = [k for k, _ in sorted(skills.items(), key=lambda kv: -kv[1])]
    for t in plan.tasks:
        if t.done:
            continue
        focused, _ = pending_minutes(state, t.id)
        if t.completed_minutes + focused >= t.estimated_minutes - 1:
            out["readyToComplete"].append({"taskId": t.id, "task": t.label})
    nxt = next_session(plan, today, now_minute)
    if nxt:
        t = plan.task(nxt.task_id)
        out["next"] = {
            "sessionId": nxt.id,
            "taskId": nxt.task_id,
            "task": t.label if t else nxt.action,
            "action": nxt.action,
            "date": nxt.date.isoformat(),
            "time": f"{nxt.start // 60:02d}:{nxt.start % 60:02d}",
            "minutes": nxt.minutes,
            "deliverable": nxt.deliverable,
            "checks": nxt.checks,
        }
    recs = out["recommendations"]
    if out["behind"]:
        recs.append("study the slipping task next, or move it so GoalPlanner reschedules it.")
    if out["behind"] >= 3 and plan.weekly_minutes:
        recs.append(f"consider a lighter next week (~{round(plan.weekly_minutes * 0.6 / 60)}h) to rebuild consistency.")
    if out["readyToComplete"]:
        recs.append("mark finished tasks complete with evidence so dependent work unlocks.")
    if _low_focus(state, today):
        recs.append("focus is slipping: try pomodoro mode and keep the top distraction closed.")
    return out


def _low_focus(state: CoachState, today: date) -> bool:
    monday = stats.week_start(today)
    week = [r for r in state.records if r.on >= monday]
    focused = sum(r.minutes for r in week)
    distracted = sum(r.distracted_minutes for r in week)
    pct = stats.productivity(focused, distracted)
    return pct is not None and focused + distracted >= MIN_JUDGED_MINUTES and pct < LOW_FOCUS_PERCENT


def nudge(state: CoachState, today: date, now_minute: int, info: dict | None = None) -> dict:
    """The one message the Study screen shows. ``canDefer`` enables the 'move it' button."""
    info = info or insights(state, today, now_minute)
    persona = state.settings.persona
    seed = today.isoformat()
    plan = state.plan
    nxt = info.get("next")
    nxt_task = nxt["task"] if nxt else "your next task"

    def say(event, **f):
        return personas.message(persona, event, seed, **f)

    if info["behind"]:
        top = info["slipping"][0] if info["slipping"] else None
        if top and top["sessions"] >= 2:
            text = say("slipping", task=top["task"], n=top["sessions"], word=personas.plural(top["sessions"], "session"))
        else:
            n = info["behind"]
            text = say("behind", n=n, word=personas.plural(n, "session"))
        return {"text": text, "canDefer": True}
    if plan and (plan.performance < 0.6 or plan.sustainable_percent < 100):
        return {"text": say("trimmed"), "canDefer": False}
    if info["readyToComplete"]:
        return {"text": say("ready_to_complete", task=info["readyToComplete"][0]["task"]), "canDefer": False}
    if _low_focus(state, today):
        return {
            "text": say("low_focus", pct=round(info["productivity"]), where=info["topDistraction"] or "switching tasks"),
            "canDefer": False,
        }
    n = stats.streak(state.records, today)
    if n >= 2:
        return {"text": say("streak", n=n, task=nxt_task), "canDefer": False}
    if info["due"]:
        return {"text": say("on_pace"), "canDefer": False}
    if nxt:
        d = date.fromisoformat(nxt["date"])
        when = f"today at {nxt['time']}" if d == today else (
            f"tomorrow at {nxt['time']}" if d == today + timedelta(days=1) else f"{d.strftime('%a %b %-d').lower()} at {nxt['time']}"
        )
        return {"text": say("first", task=nxt_task, when=when), "canDefer": False}
    return {"text": say("idle"), "canDefer": False}
