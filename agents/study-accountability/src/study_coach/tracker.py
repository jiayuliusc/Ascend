"""Live study sessions: an event log plus Tunnl's focus state machine.

Adapted from Tunnl (``rules/focus_tracker.py``, ``sessions/control.py``,
``sessions/timer.py``). Tunnl watched the macOS screen; an Agentverse agent cannot,
so the *signal* changes but the logic does not: a client reports what is happening
("start", "distracted by youtube", "back", "pause", "stop") and every report is
appended to the session's event log exactly like Tunnl's ``events`` table. Stats are
then computed from the log by ``stats.py``.
"""

from __future__ import annotations

import uuid

from .schemas import ActiveSession, CoachSettings, StudyEvent


class TrackerError(ValueError):
    """Invalid timer action for the current state. Message is user-safe."""


class FocusTracker:
    """Decides WHEN to warn. Unchanged from Tunnl apart from types and docstrings.

    Feed it ``allowed`` / ``distracting`` / ``neutral`` / ``idle``; it returns
    ``drifting`` (just left), ``distracted`` (past the grace period),
    ``still_distracted`` (repeat reminder) or ``refocused`` (came back after a warning).
    """

    def __init__(self, grace_seconds: float, repeat_seconds: float):
        self.grace = grace_seconds
        self.repeat = repeat_seconds
        self.last_allowed = None
        self.reset()

    def reset(self) -> None:
        self.state = "FOCUSED"
        self.off_since: float | None = None
        self.last_alert: float | None = None

    def update(self, activity, status: str, now: float) -> str | None:
        if status in ("neutral", "idle"):
            return None
        if status == "allowed":
            self.last_allowed = activity
            was_distracted = self.state == "DISTRACTED"
            self.reset()
            return "refocused" if was_distracted else None
        if self.state == "FOCUSED":
            self.state, self.off_since = "DRIFTING", now
            return "drifting"
        if self.state == "DRIFTING" and now - self.off_since >= self.grace:
            self.state, self.last_alert = "DISTRACTED", now
            return "distracted"
        if self.state == "DISTRACTED" and now - self.last_alert >= self.repeat:
            self.last_alert = now
            return "still_distracted"
        return None


def pomodoro_phase(elapsed_seconds: float, work_min: int, break_min: int, rounds: int):
    """(phase, round, seconds_left) for a Pomodoro session. From Tunnl's sessions/timer.py."""
    cycle = (work_min + break_min) * 60
    total = rounds * cycle - break_min * 60  # no break after the last round
    if elapsed_seconds >= total:
        return "done", rounds, 0
    rnd, into = divmod(elapsed_seconds, cycle)
    if into < work_min * 60:
        return "work", int(rnd) + 1, int(work_min * 60 - into)
    return "break", int(rnd) + 1, int(cycle - into)


def _state(active: ActiveSession) -> str:
    """running | paused | break, from the last lifecycle event."""
    for e in reversed(active.events):
        if e.kind == "lifecycle":
            return {"paused": "paused", "break_start": "break"}.get(e.status, "running")
    return "running"


def _replay(active: ActiveSession, settings: CoachSettings) -> FocusTracker:
    """Rebuild the tracker from the log (state survives restarts as plain JSON)."""
    tracker = FocusTracker(settings.grace_seconds, settings.repeat_seconds)
    for e in active.events:
        if e.kind == "lifecycle" and e.status in ("paused", "break_start", "resumed", "break_end"):
            tracker.reset()
        elif e.kind == "activity":
            tracker.update(e.label, e.status, e.ts)
    return tracker


def start(goal: str, task_id: str | None, mode: str, now: float) -> ActiveSession:
    active = ActiveSession(id=f"sc-{uuid.uuid4().hex[:12]}", task_id=task_id, goal=goal, mode=mode)
    active.events += [
        StudyEvent(ts=now, kind="lifecycle", status="started"),
        StudyEvent(ts=now, kind="activity", status="allowed", label=goal),
    ]
    return active


def report(active: ActiveSession, settings: CoachSettings, status: str, label: str | None, now: float) -> str | None:
    """Record an activity report; returns the tracker's alert (if any), also logged."""
    if status not in ("allowed", "distracting"):
        raise TrackerError("activity must be allowed or distracting")
    if _state(active) != "running":
        raise TrackerError("the session is paused; resume it first")
    tracker = _replay(active, settings)
    active.events.append(StudyEvent(ts=now, kind="activity", status=status, label=label))
    alert = tracker.update(label, status, now)
    if alert in ("distracted", "still_distracted", "refocused"):
        active.events.append(StudyEvent(ts=now, kind="alert", status=alert, label=label))
    return alert


def pause(active: ActiveSession, now: float, kind: str = "paused") -> None:
    if _state(active) != "running":
        raise TrackerError("the session is already paused")
    active.events.append(StudyEvent(ts=now, kind="lifecycle", status=kind))


def resume(active: ActiveSession, now: float) -> None:
    state = _state(active)
    if state == "running":
        raise TrackerError("the session is already running")
    status = "break_end" if state == "break" else "resumed"
    active.events.append(StudyEvent(ts=now, kind="lifecycle", status=status))
    # After a pause you are back on task until told otherwise.
    active.events.append(StudyEvent(ts=now, kind="activity", status="allowed", label=active.goal))


def stop(active: ActiveSession, now: float) -> None:
    active.events.append(StudyEvent(ts=now, kind="lifecycle", status="stopped"))


def status_line(active: ActiveSession, settings: CoachSettings, now: float) -> str:
    started = active.events[0].ts
    state = _state(active)
    mins = int((now - started) // 60)
    if active.mode == "pomodoro":
        phase, rnd, left = pomodoro_phase(
            now - started, settings.pomodoro_work_minutes, settings.pomodoro_break_minutes, settings.pomodoro_rounds
        )
        return f"Pomodoro round {rnd}/{settings.pomodoro_rounds}: {phase}, {left // 60}m left ({state})."
    return f"Session on '{active.goal}' running {mins}m ({state})."
