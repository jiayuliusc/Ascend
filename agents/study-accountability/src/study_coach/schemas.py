"""Data models for StudyCoach.

Two groups:

* A read-only *view* of GoalPlanner's confirmed plan (``goal-plan-2.0``). StudyCoach
  depends on the published contract, not on GoalPlanner's Python package, so the two
  agents stay independent. Unknown fields are ignored.
* StudyCoach's own state: logged study sessions, an optional live timer, settings, and
  the audit trail of feedback sent back to GoalPlanner.

Everything is JSON-serialisable so it can live in uAgents ``ctx.storage`` or in the
Ascend backend's in-memory session.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _View(BaseModel):
    model_config = ConfigDict(extra="ignore")


class PlannedTask(_View):
    id: str
    title: str
    skill: str = ""
    category: str = ""
    estimated_minutes: int
    completed_minutes: int = 0
    actual_minutes: int = 0
    status: str = "pending"  # pending | partial | completed | skipped
    prerequisites: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)
    milestone_id: str = ""

    @property
    def done(self) -> bool:
        return self.status in ("completed", "skipped")

    @property
    def label(self) -> str:
        return self.title.split(" — ")[0].split("; then")[0].strip()


class PlannedSession(_View):
    id: str
    task_id: str
    date: date
    start: int  # local minutes since midnight
    end: int
    minutes: int
    status: str = "planned"  # planned | completed | partial | missed | elapsed
    actual_minutes: int = 0
    action: str = ""
    deliverable: str = ""
    checks: list[str] = Field(default_factory=list)

    @property
    def open(self) -> bool:
        """Not yet reported to GoalPlanner (so it can still be attached to feedback)."""
        return self.status in ("planned", "elapsed")


class PlanView(_View):
    plan_id: str
    version: int
    status: str
    timezone: str = "America/Los_Angeles"
    target_role: str = ""
    weekly_minutes: int = 0
    performance: float = 1.0
    sustainable_percent: int = 100
    tasks: list[PlannedTask] = Field(default_factory=list)
    sessions: list[PlannedSession] = Field(default_factory=list)
    processed_feedback: list[str] = Field(default_factory=list)

    def task(self, task_id: str | None) -> PlannedTask | None:
        return next((t for t in self.tasks if t.id == task_id), None) if task_id else None


# --------------------------------------------------------------------------- own state

Source = Literal["ui", "chat", "timer"]


class StudyEvent(BaseModel):
    """One row of a live session's event log (same idea as Tunnl's ``events`` table).

    kind: lifecycle (started/paused/resumed/break_start/break_end/stopped),
          activity (allowed/distracting), alert (what the focus tracker said).
    """

    ts: float
    kind: Literal["lifecycle", "activity", "alert"]
    status: str
    label: str | None = None


class ActiveSession(BaseModel):
    id: str
    task_id: str | None = None
    goal: str
    mode: Literal["regular", "pomodoro"] = "regular"
    events: list[StudyEvent] = Field(default_factory=list)


class SessionRecord(BaseModel):
    """A finished study session."""

    id: str
    on: date
    goal: str
    task_id: str | None = None
    source: Source = "ui"
    minutes: int  # focused minutes credited as progress
    actual_minutes: int  # observed time (focused + distracted), excludes pauses/breaks
    distracted_minutes: int = 0
    longest_focus_minutes: int = 0
    distractions: dict[str, int] = Field(default_factory=dict)  # label -> seconds
    notes: str = ""
    # Feedback bookkeeping: ids of study-feedback events that carried this session.
    feedback_ids: list[str] = Field(default_factory=list)
    reflected: bool = False  # GoalPlanner's plan now includes this effort
    rejected: str = ""  # GoalPlanner refused it for a non-retryable reason

    @property
    def pending(self) -> bool:
        return bool(self.task_id) and not self.reflected and not self.rejected


class CoachSettings(BaseModel):
    persona: Literal["base", "kind", "stern"] = "base"
    pomodoro_work_minutes: int = Field(default=25, ge=5, le=120)
    pomodoro_break_minutes: int = Field(default=5, ge=1, le=60)
    pomodoro_rounds: int = Field(default=4, ge=1, le=12)
    grace_seconds: int = Field(default=60, ge=0, le=3600)
    repeat_seconds: int = Field(default=300, ge=30, le=7200)
    low_week_hours: float = Field(default=3.0, ge=0)  # Tunnl's low_study_hours
    reminders: bool = True


class FeedbackRecord(BaseModel):
    feedback_id: str
    kind: str  # progress | completion | missed
    plan_version: int
    status: Literal["sent", "accepted", "rejected"] = "sent"
    error: str = ""


class CoachState(BaseModel):
    schema_version: Literal["study-coach-state-1.0"] = "study-coach-state-1.0"
    plan: PlanView | None = None
    binding_id: str | None = None
    handoff_ids: list[str] = Field(default_factory=list)
    records: list[SessionRecord] = Field(default_factory=list)
    active: ActiveSession | None = None
    settings: CoachSettings = Field(default_factory=CoachSettings)
    feedback: list[FeedbackRecord] = Field(default_factory=list)
    # study-feedback events for a pasted (unbound) plan, waiting for "goalplanner update"
    outbox: list[dict] = Field(default_factory=list)
    # True after feedback was sent and before GoalPlanner's next plan arrives. GoalPlanner
    # re-issues upcoming session ids whenever it processes feedback, so while this is set,
    # further feedback carries no session ids (minutes still count).
    awaiting_sync: bool = False
    last_reminder_on: date | None = None
