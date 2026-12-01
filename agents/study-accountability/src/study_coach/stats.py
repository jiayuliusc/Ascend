"""Turn event logs and session records into numbers.

The interval maths is Tunnl's ``data/stats.py``: each activity row means "this status
until the next row", lifecycle rows start or end stretches of pause/break, and gaps
longer than ``max_gap`` are skipped. Tunnl needed a 30 s heartbeat to bound gaps; a chat
client has no heartbeat, so the default gap here is a generous 4 h (a forgotten timer
is capped instead of counting overnight).

The weekly report is Tunnl's ``report()`` re-keyed from classes to plan skills and from
calendar deadlines to GoalPlanner sessions.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from .schemas import PlanView, SessionRecord, StudyEvent

MAX_GAP_SECONDS = 4 * 3600
_LIFECYCLE_STATUS = {"paused": "paused", "break_start": "break"}


def intervals(events: list[StudyEvent], max_gap: float = MAX_GAP_SECONDS):
    """Yield (status, label, start, end) for every counted stretch, oldest first."""
    current = None
    for row, nxt in zip(events, events[1:]):
        if row.kind == "activity":
            current = (row.status, row.label)
        elif row.kind == "lifecycle":
            s = _LIFECYCLE_STATUS.get(row.status)
            current = (s, None) if s else None
        if current and 0 <= nxt.ts - row.ts <= max_gap:
            yield current[0], current[1], row.ts, nxt.ts


def durations(events, max_gap=MAX_GAP_SECONDS) -> dict[str, float]:
    totals: dict[str, float] = defaultdict(float)
    for status, _label, start, end in intervals(events, max_gap):
        totals[status] += end - start
    return dict(totals)


def longest_focus(events, max_gap=MAX_GAP_SECONDS) -> float:
    best = run = 0.0
    run_end = None
    for status, _label, start, end in intervals(events, max_gap):
        if status != "allowed":
            run_end = None
            continue
        run = run + (end - start) if start == run_end else end - start
        run_end = end
        best = max(best, run)
    return best


def distractions(events, max_gap=MAX_GAP_SECONDS) -> dict[str, float]:
    totals: dict[str, float] = defaultdict(float)
    for status, label, start, end in intervals(events, max_gap):
        if status == "distracting":
            totals[label or "unknown"] += end - start
    return dict(totals)


def productivity(focused: float, distracted: float) -> float | None:
    """Breaks, pauses and idle time count neither for nor against you."""
    judged = focused + distracted
    return round(100 * focused / judged, 1) if judged else None


def summarize(events, max_gap=MAX_GAP_SECONDS) -> dict:
    t = durations(events, max_gap)
    focused, distracted = t.get("allowed", 0.0), t.get("distracting", 0.0)
    return {
        "focused": focused,
        "distracted": distracted,
        "paused": t.get("paused", 0.0) + t.get("break", 0.0),
        "productivity": productivity(focused, distracted),
        "longest_focus": longest_focus(events, max_gap),
        "distractions": distractions(events, max_gap),
        "warnings": sum(1 for e in events if e.kind == "alert" and e.status in ("distracted", "still_distracted")),
    }


# ----------------------------------------------------------------------------- weekly


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def streak(records: list[SessionRecord], today: date) -> int:
    """Consecutive study days ending today (or yesterday, so the streak survives until tonight)."""
    days = {r.on for r in records if r.minutes > 0}
    cursor = today if today in days else today - timedelta(days=1)
    count = 0
    while cursor in days:
        count, cursor = count + 1, cursor - timedelta(days=1)
    return count


def weekly(records: list[SessionRecord], plan: PlanView | None, today: date) -> dict:
    monday = week_start(today)
    this_week = [r for r in records if monday <= r.on <= monday + timedelta(days=6)]
    daily = [0.0] * 7
    for r in this_week:
        daily[(r.on - monday).days] += r.minutes / 60
    skill_minutes: dict[str, int] = defaultdict(int)
    dist: dict[str, float] = defaultdict(float)
    for r in this_week:
        task = plan.task(r.task_id) if plan else None
        skill_minutes[(task.skill or task.category) if task else "unplanned"] += r.minutes
        for label, secs in r.distractions.items():
            dist[label] += secs
    focused = sum(r.minutes for r in this_week)
    distracted = sum(r.distracted_minutes for r in this_week)
    top = sorted(dist.items(), key=lambda kv: -kv[1])[:5]
    return {
        "week_start": monday,
        "daily_hours": [round(h, 2) for h in daily],
        "weekly_hours": round(sum(daily), 1),
        "streak": streak(records, today),
        "skill_minutes": dict(skill_minutes),
        "productivity": productivity(focused, distracted),
        "personal_best_minutes": max((r.longest_focus_minutes for r in records), default=0),
        "top_distractions": [{"name": k, "minutes": round(v / 60)} for k, v in top],
        "sessions": len(this_week),
    }
