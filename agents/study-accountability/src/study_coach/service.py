"""StudyCoach service: the one API that every front end calls.

The Ascend backend (in-process), the uAgent chat wrapper, the LLM tools and the local
CLI all go through ``StudyCoach``. It owns a ``CoachState`` and never talks to the
network itself: methods that need GoalPlanner to change the plan *return* feedback
events, and the caller delivers them (a direct function call in the backend, a Chat
Protocol message on Agentverse) and reports the outcome with ``acknowledge``.

Bookkeeping rule: a logged session is *pending* until a synced plan lists the id of a
feedback event that carried it in ``processed_feedback``. Pending time is always
included in the next cumulative update, so a lost or stale message is simply re-sent.
"""

from __future__ import annotations

import uuid
from datetime import date

from . import accountability, feedback, personas, stats, tracker
from .feedback import FeedbackError
from .plan import PlanError, parse_plan
from .schemas import CoachState, FeedbackRecord, SessionRecord
from .tracker import TrackerError

MAX_MINUTES = 600


class CoachError(ValueError):
    """User-facing failure. Message is safe to show."""


class StudyCoach:
    def __init__(self, state: CoachState | dict | None = None):
        if isinstance(state, dict):
            state = CoachState.model_validate(state)
        self.state = state or CoachState()

    # ------------------------------------------------------------------ plan

    def sync_plan(self, raw, require_confirmed: bool = True) -> list[str]:
        """Load GoalPlanner's latest plan. Returns notes for the user."""
        try:
            view, meta = parse_plan(raw, require_confirmed)
        except PlanError as exc:
            raise CoachError(str(exc)) from exc
        s = self.state
        notes: list[str] = []
        if meta["handoff_id"]:
            if meta["handoff_id"] in s.handoff_ids:
                return ["This plan revision was already received."]
            s.handoff_ids = [*s.handoff_ids[-199:], meta["handoff_id"]]
        if meta["binding_id"]:
            s.binding_id = meta["binding_id"]
        if s.plan and s.plan.plan_id != view.plan_id:
            notes.append("New plan received; earlier study time stays in your history.")
            for r in s.records:
                if r.pending:
                    r.rejected = "belongs to a previous plan"
        processed = set(view.processed_feedback)
        for r in s.records:
            if not r.reflected and processed.intersection(r.feedback_ids):
                r.reflected = True
        for f in s.feedback:
            if f.feedback_id in processed:
                f.status = "accepted"
        s.awaiting_sync = False  # the new plan says which sessions are still open
        s.plan = view
        return notes

    # ------------------------------------------------------------------ logging

    def log_session(
        self,
        *,
        goal: str,
        minutes: int,
        today: date,
        task_id: str | None = None,
        notes: str = "",
        source: str = "ui",
        actual_minutes: int | None = None,
        distracted_minutes: int = 0,
        longest_focus_minutes: int | None = None,
        distractions: dict[str, int] | None = None,
    ) -> SessionRecord:
        if not isinstance(minutes, int) or not 1 <= minutes <= MAX_MINUTES:
            raise CoachError(f"Session length must be 1-{MAX_MINUTES} minutes.")
        plan = self.state.plan
        task = plan.task(task_id) if plan else None
        if task_id and plan and task is None:
            raise CoachError("That task isn't in your current plan.")
        record = SessionRecord(
            id=f"log-{uuid.uuid4().hex[:10]}",
            on=today,
            goal=(goal or (task.label if task else "focused study")).strip()[:300],
            task_id=task.id if task else None,
            source=source,
            minutes=minutes,
            actual_minutes=max(minutes, actual_minutes or 0) if actual_minutes is not None else minutes + distracted_minutes,
            distracted_minutes=distracted_minutes,
            longest_focus_minutes=longest_focus_minutes if longest_focus_minutes is not None else minutes,
            distractions=distractions or {},
            notes=(notes or "").strip()[:2000],
        )
        if task and task.done:
            record.rejected = "task already complete"
        self.state.records.insert(0, record)
        return record

    # ------------------------------------------------------------------ live timer (Tunnl)

    def start_timer(self, now: float, task_id: str | None = None, goal: str | None = None, mode: str = "regular") -> str:
        s = self.state
        if s.active:
            raise CoachError("A session is already running. Stop it first.")
        task = s.plan.task(task_id) if s.plan else None
        if task_id and task is None:
            raise CoachError("That task isn't in your current plan.")
        if task is None and goal is None and s.plan:
            # Earliest open session: a missed one first (catch up), else the next scheduled.
            nxt = accountability.next_session(s.plan, date.min, 0)
            task = s.plan.task(nxt.task_id) if nxt else None
        s.active = tracker.start(goal or (task.label if task else "focused study"), task.id if task else None, mode, now)
        return tracker.status_line(s.active, s.settings, now)

    def report_activity(self, now: float, distracted: bool, label: str | None = None) -> str | None:
        """Returns a persona message when the focus tracker raises an alert."""
        s = self.state
        if not s.active:
            raise CoachError("No session is running.")
        try:
            alert = tracker.report(s.active, s.settings, "distracting" if distracted else "allowed", label, now)
        except TrackerError as exc:
            raise CoachError(str(exc)) from exc
        if alert is None:
            return None
        where = label or "something else"
        return personas.message(s.settings.persona, alert, str(now), where=where, seconds=s.settings.grace_seconds)

    def pause_timer(self, now: float) -> str:
        self._timer_op(tracker.pause, now)
        return "Paused. The timer is frozen until you resume."

    def resume_timer(self, now: float) -> str:
        self._timer_op(tracker.resume, now)
        return "Resumed. Back on task."

    def _timer_op(self, op, now: float) -> None:
        if not self.state.active:
            raise CoachError("No session is running.")
        try:
            op(self.state.active, now)
        except TrackerError as exc:
            raise CoachError(str(exc)) from exc

    def stop_timer(self, now: float, today: date, notes: str = "") -> SessionRecord | None:
        s = self.state
        active = s.active
        if not active:
            raise CoachError("No session is running.")
        tracker.stop(active, now)
        summary = stats.summarize(active.events)
        s.active = None
        focused = round(summary["focused"] / 60)
        if focused < 1:
            return None
        return self.log_session(
            goal=active.goal,
            minutes=min(focused, MAX_MINUTES),
            today=today,
            task_id=active.task_id,
            notes=notes,
            source="timer",
            actual_minutes=round((summary["focused"] + summary["distracted"]) / 60),
            distracted_minutes=round(summary["distracted"] / 60),
            longest_focus_minutes=round(summary["longest_focus"] / 60),
            distractions={k: round(v) for k, v in summary["distractions"].items()},
        )

    # ------------------------------------------------------------------ feedback to GoalPlanner

    def _register(self, events: list[dict], kind: str, task_id: str | None = None) -> list[dict]:
        for event in events:
            fid = event["feedback_id"]
            tasks = {u["task_id"] for u in event["updates"]}
            if task_id:
                tasks.add(task_id)
            for r in self.state.records:
                if r.pending and r.task_id in tasks:
                    r.feedback_ids.append(fid)
            self.state.awaiting_sync = True
            self.state.feedback.append(FeedbackRecord(feedback_id=fid, kind=kind, plan_version=event["plan_version"]))
        self.state.feedback = self.state.feedback[-500:]
        return events

    def progress_feedback(self, today: date) -> list[dict]:
        """Cumulative progress for all unreflected study time (empty when nothing new)."""
        event = feedback.progress_event(self.state, today)
        return self._register([event], "progress") if event else []

    def complete_task(self, task_id: str, evidence: str, today: date, score: float | None = None) -> list[dict]:
        try:
            event = feedback.completion_event(self.state, task_id, evidence, today, score)
        except FeedbackError as exc:
            raise CoachError(str(exc)) from exc
        return self._register([event], "completion", task_id)

    def defer(
        self,
        today: date,
        now_minute: int,
        task_id: str | None = None,
        reason: str = "scheduling_conflict",
        apply=None,
    ) -> list[dict]:
        """'Move it': report the slipping (or next) task as missed so GoalPlanner reschedules it.

        If the task has unreflected study time, that progress is sent first. GoalPlanner
        re-issues session ids when it replans, so with ``apply`` (a callable that applies
        one event and returns GoalPlanner's updated plan) the coach re-syncs in between
        and the miss can retire the right sessions. Without it (e.g. over Agentverse,
        where the next plan only arrives after the student confirms) the miss is sent
        without session ids, which GoalPlanner also accepts.
        """
        plan = self.state.plan
        if plan is None:
            raise CoachError("There's no plan to adjust yet.")
        if task_id is None:
            info = accountability.insights(self.state, today, now_minute)
            if info["slipping"]:
                task_id = info["slipping"][0]["taskId"]
            elif info["next"]:
                task_id = info["next"]["taskId"]
            else:
                task_id = next((t.id for t in plan.tasks if not t.done), None)
        if task_id is None or plan.task(task_id) is None or plan.task(task_id).done:
            raise CoachError("Nothing pending to move.")
        events: list[dict] = []
        used: set[str] = set()
        first = feedback.progress_update(self.state, task_id, today, used)
        if first:
            event = feedback._event(plan, today, [first])
            events += self._register([event], "progress")
            if apply:  # re-sync clears awaiting_sync, so the miss can retire fresh session ids
                self.sync_plan(apply(event), require_confirmed=False)
        try:
            missed = feedback.missed_event(
                self.state, task_id, today, now_minute, reason, attach=apply is not None or not first
            )
        except FeedbackError as exc:
            raise CoachError(str(exc)) from exc
        events += self._register([missed], "missed", task_id)
        if apply:
            self.sync_plan(apply(missed), require_confirmed=False)
        return events

    def acknowledge(self, feedback_id: str, accepted: bool, error: str = "") -> None:
        """Record GoalPlanner's answer. A stale-version refusal is retried with the next plan."""
        rec = next((f for f in self.state.feedback if f.feedback_id == feedback_id), None)
        if rec:
            rec.status, rec.error = ("accepted", "") if accepted else ("rejected", error[:300])
        if accepted or "stale" in error.lower():
            return
        for r in self.state.records:
            if feedback_id in r.feedback_ids and r.pending:
                r.rejected = error[:300] or "rejected by GoalPlanner"

    def envelope(self, event: dict) -> dict:
        if not self.state.binding_id:
            raise CoachError("No GoalPlanner binding: this plan was pasted in, not forwarded by GoalPlanner.")
        return feedback.envelope(self.state.binding_id, event)

    # ------------------------------------------------------------------ reporting

    def insights(self, today: date, now_minute: int) -> dict:
        return accountability.insights(self.state, today, now_minute)

    def progress(self, today: date, now_minute: int) -> dict:
        """Shaped for the Ascend UI ``Progress`` type, plus an ``insights`` extension."""
        week = stats.weekly(self.state.records, self.state.plan, today)
        info = self.insights(today, now_minute)
        return {
            "weeklyHours": week["weekly_hours"],
            "streak": week["streak"],
            "dailyHours": week["daily_hours"],
            "sessions": [record_to_ui(r) for r in self.state.records],
            "nudge": accountability.nudge(self.state, today, now_minute, info),
            "insights": {
                "adherence": info["adherence"],
                "due": info["due"],
                "behind": info["behind"],
                "productivity": info["productivity"],
                "topDistraction": info["topDistraction"],
                "attention": info["attention"],
                "slipping": info["slipping"],
                "readyToComplete": info["readyToComplete"],
                "recommendations": info["recommendations"],
                "next": info["next"],
                "skillMinutes": week["skill_minutes"],
                "personalBestMinutes": week["personal_best_minutes"],
                "engine": "study-coach",
            },
        }

    def review(self, today: date, now_minute: int) -> str:
        """Readable weekly review (chat reply and LLM grounding). Markdown-light, no raw data."""
        p = self.progress(today, now_minute)
        i = p["insights"]
        days = sum(1 for h in p["dailyHours"] if h)
        lines = [f"**This week:** {p['weeklyHours']}h over {days} {'day' if days == 1 else 'days'} · {p['streak']}-day streak"]
        if i["due"]:
            lines.append(f"**Planned sessions:** {i['due'] - i['behind']} of {i['due']} done ({i['adherence']}%)")
        if i["productivity"] is not None:
            focus = f"**Focus:** {i['productivity']:.0f}%"
            lines.append(focus + (f" (most time lost to {i['topDistraction']})" if i["topDistraction"] else ""))
        if i["slipping"]:
            lines.append("**Slipping:** " + "; ".join(f"{s['task']} ({s['sessions']} missed)" for s in i["slipping"][:3]))
        if i["next"]:
            n = i["next"]
            when = date.fromisoformat(n["date"]).strftime("%a %b %-d")
            lines.append(f"**Next:** {n['action'] or n['task']}, {when} at {n['time']} ({n['minutes']} min)")
        lines.append("")
        lines.append(p["nudge"]["text"][:1].upper() + p["nudge"]["text"][1:])
        return "\n".join(lines)


def record_to_ui(r: SessionRecord) -> dict:
    notes = r.notes
    if r.source == "timer" and r.actual_minutes:
        pct = stats.productivity(r.minutes, r.distracted_minutes)
        notes = (notes + " " if notes else "") + f"({pct:.0f}% focused)"
    return {
        "id": r.id,
        "date": r.on.strftime("%b %-d").lower(),
        "goal": r.goal,
        "duration": r.minutes,
        "notes": notes,
    }


__all__ = ["StudyCoach", "CoachError"]
