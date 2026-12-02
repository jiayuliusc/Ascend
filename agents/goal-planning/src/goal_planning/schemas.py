"""Versioned domain models. External input is bounded and strictly validated."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .upstream import Trajectory as CareerTrajectory
from .upstream import parse_trajectory as parse_trajectory

Minutes = Annotated[StrictInt, Field(ge=0, le=1000000)]
Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Identifier = Annotated[str, Field(min_length=1, max_length=160)]
Text = Annotated[str, Field(min_length=1, max_length=2000)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class TimeWindow(Model):
    start: Annotated[StrictInt, Field(ge=0, lt=1440)]
    end: Annotated[StrictInt, Field(gt=0, le=1440)]

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("Window end must follow start; split overnight windows at midnight")
        return self


class DatePeriod(Model):
    label: Text
    start: date
    end: date
    capacity_percent: Annotated[StrictInt, Field(ge=0, le=100)] = 50

    @model_validator(mode="after")
    def ordered(self):
        if self.end < self.start:
            raise ValueError("Period end precedes start")
        return self


class Commitment(TimeWindow):
    date: date
    label: Text = "Existing commitment"


class PriorityConfig(Model):
    relevance: Unit = 0.35
    gap: Unit = 0.25
    urgency: Unit = 0.25
    downstream: Unit = 0.15
    aging_bonus: Unit = 0.10
    preference_bonus: Unit = 0.05

    @model_validator(mode="after")
    def weights(self):
        if abs(self.relevance + self.gap + self.urgency + self.downstream - 1) > 0.0001:
            raise ValueError("Primary priority weights must sum to 1")
        return self


class PlanningConstraints(Model):
    timezone: str = "America/Los_Angeles"
    weekly_minutes: Annotated[StrictInt, Field(ge=0, le=10080)] | None = None
    max_active_skills_per_week: Annotated[StrictInt, Field(ge=1, le=50)] = 3
    # Keys: Monday=0 ... Sunday=6. Windows are actual free time, not total waking hours.
    daily_windows: dict[int, list[TimeWindow]] = Field(default_factory=dict)
    preferred_days: list[Annotated[StrictInt, Field(ge=0, le=6)]] = Field(default_factory=list)
    max_session_minutes: Annotated[StrictInt, Field(ge=5, le=240)] = 60
    daily_limit_minutes: Annotated[StrictInt, Field(ge=0, le=1440)] = 180
    buffer_percent: Annotated[StrictInt, Field(ge=0, le=40)] = 15
    horizon_days: Annotated[StrictInt, Field(ge=7, le=14)] = 14
    target_deadline: date | None = None
    semesters: list[DatePeriod] = Field(default_factory=list, max_length=30)
    exam_periods: list[DatePeriod] = Field(default_factory=list, max_length=50)
    application_deadlines: dict[str, date] = Field(default_factory=dict)
    unavailable_dates: list[date] = Field(default_factory=list, max_length=1000)
    date_windows: dict[date, list[TimeWindow]] = Field(default_factory=dict)
    weekly_overrides: dict[date, Minutes] = Field(default_factory=dict)
    commitments: list[Commitment] = Field(default_factory=list, max_length=500)
    learning_methods: list[str] = Field(default_factory=list, max_length=20)
    current_proficiency: dict[str, Annotated[StrictInt, Field(ge=0, le=4)]] = Field(
        default_factory=dict
    )
    priority_config: PriorityConfig = Field(default_factory=PriorityConfig)
    ewma_alpha: Unit = 0.3

    @model_validator(mode="after")
    def valid_windows(self):
        from zoneinfo import ZoneInfo

        ZoneInfo(self.timezone)
        if any(k < 0 or k > 6 for k in self.daily_windows):
            raise ValueError("Weekday keys must be 0-6")
        for windows in [*self.daily_windows.values(), *self.date_windows.values()]:
            ordered = sorted(windows, key=lambda w: w.start)
            if any(a.end > b.start for a, b in zip(ordered, ordered[1:])):
                raise ValueError("Availability windows overlap")
        if any(day.weekday() != 0 for day in self.weekly_overrides):
            raise ValueError("Weekly override keys must be Monday dates")
        periods = sorted(self.semesters, key=lambda p: p.start)
        if any(a.end >= b.start for a, b in zip(periods, periods[1:])):
            raise ValueError("Semester dates overlap")
        return self


class Objective(Model):
    id: Identifier
    parent_id: Identifier | None
    milestone_id: Identifier
    source_waypoint: Annotated[StrictInt, Field(ge=0)]
    title: Text
    success_criteria: list[Text] = Field(min_length=1, max_length=30)
    start: date
    end: date

    @model_validator(mode="after")
    def ordered(self):
        if self.end < self.start:
            raise ValueError("Goal end precedes start")
        return self


class CareerMilestone(Objective):
    source_horizon: Text


class SemesterGoal(Objective):
    pass


class MonthlyGoal(Objective):
    pass


class WeeklyGoal(Objective):
    pass


class Assessment(Model):
    score: Unit
    evidence: Text


class LearningStep(Model):
    key: Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$")]
    action: Text
    minutes: Annotated[StrictInt, Field(ge=5, le=240)]
    instructions: list[Text] = Field(min_length=1, max_length=12)
    deliverable: Text
    checks: list[Text] = Field(min_length=1, max_length=12)


class LearningTask(Model):
    id: Identifier
    parent_id: Identifier
    milestone_id: Identifier
    source_waypoint: Annotated[StrictInt, Field(ge=0)]
    title: Text
    description: Text
    skill: str = ""
    gap_type: Literal["confirmed_gap", "missing_evidence", "unverified"] | None = None
    category: Literal[
        "diagnostic", "demonstration", "practice", "project", "review", "remediation", "interview"
    ]
    estimated_minutes: Annotated[StrictInt, Field(ge=5, le=100000)]
    difficulty: Annotated[StrictInt, Field(ge=1, le=5)] = 2
    relevance: Unit = 0.8
    gap_severity: Unit = 0.5
    priority_score: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    user_priority: Unit = 0
    prerequisites: list[Identifier] = Field(default_factory=list, max_length=100)
    success_criteria: list[Text] = Field(min_length=1, max_length=30)
    deadline: date | None = None
    mandatory: bool = True
    status: Literal["pending", "partial", "completed", "skipped"] = "pending"
    completed_minutes: Minutes = 0
    actual_minutes: Minutes = 0
    completed_on: date | None = None
    evidence: str = ""
    assessments: list[Assessment] = Field(default_factory=list, max_length=100)
    resources: list[str] = Field(default_factory=list, max_length=20)
    created_on: date
    schedule_ids: list[str] = Field(default_factory=list)
    constraint_ref: str | None = None
    steps: list[LearningStep] = Field(default_factory=list, max_length=30)
    guidance_source: Literal["curated", "user", "llm", "legacy"] = "legacy"
    needs_details: str | None = None

    @model_validator(mode="after")
    def progress_valid(self):
        if self.steps:
            from .guidance import validate_guidance

            validate_guidance(self.steps)
            if sum(s.minutes for s in self.steps) != self.estimated_minutes:
                raise ValueError("Task effort must equal the total checkpoint minutes")
        if self.completed_minutes > self.estimated_minutes:
            raise ValueError("Completed effort exceeds planned effort")
        if self.status in ("completed", "skipped") and (
            not self.evidence or self.completed_on is None
        ):
            raise ValueError("Completed/skipped tasks require evidence and completion date")
        if (
            self.status in ("completed", "skipped")
            and self.completed_minutes != self.estimated_minutes
        ):
            raise ValueError("Completed tasks must have their full planned effort accounted for")
        if (
            self.status not in ("completed", "skipped")
            and self.completed_minutes >= self.estimated_minutes
        ):
            raise ValueError("Unfinished tasks must retain some remaining effort")
        return self

    @property
    def remaining(self) -> int:
        return (
            0
            if self.status in ("completed", "skipped")
            else self.estimated_minutes - self.completed_minutes
        )


class ScheduledSession(Model):
    id: Identifier
    task_id: Identifier
    weekly_goal_id: str = ""
    date: date
    start: Annotated[StrictInt, Field(ge=0, lt=1440)]
    end: Annotated[StrictInt, Field(gt=0, le=1440)]
    minutes: Annotated[StrictInt, Field(gt=0, le=240)]
    status: Literal["planned", "completed", "missed", "partial", "elapsed"] = "planned"
    actual_minutes: Minutes = 0
    step_key: str = ""
    action: str = ""
    instructions: list[str] = Field(default_factory=list)
    deliverable: str = ""
    checks: list[str] = Field(default_factory=list)
    effort_start: Minutes = 0
    effort_end: Minutes = 0

    @model_validator(mode="after")
    def duration(self):
        if self.effort_end and self.effort_end - self.effort_start != self.minutes:
            raise ValueError("Session effort offsets must match its duration")
        if self.end - self.start != self.minutes:
            raise ValueError("Session duration does not match its time window")
        return self


class DependencyGraph(Model):
    nodes: list[Identifier]
    edges: list[tuple[Identifier, Identifier]]
    topological_order: list[Identifier]
    eligible: list[Identifier]
    blocked: list[Identifier]
    parallel_groups: list[list[Identifier]]
    downstream_importance: dict[str, Unit]


class Conflict(Model):
    code: str
    message: str
    task_ids: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)


class ValidationResult(Model):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PlanRevision(Model):
    version: Annotated[StrictInt, Field(ge=1)]
    date: date
    reason: str
    changes: list[str]


class CareerPlan(Model):
    schema_version: Literal["goal-plan-2.0"] = "goal-plan-2.0"
    id: Identifier
    version: Annotated[StrictInt, Field(ge=0)] = 0
    status: Literal["draft", "confirmed"] = "draft"
    trajectory: CareerTrajectory
    constraints: PlanningConstraints
    objective_id: Identifier
    start: date
    as_of: date
    as_of_minute: Annotated[StrictInt, Field(ge=0, le=1439)] = 0
    milestones: list[CareerMilestone]
    semester_goals: list[SemesterGoal]
    monthly_goals: list[MonthlyGoal]
    weekly_goals: list[WeeklyGoal]
    tasks: list[LearningTask] = Field(max_length=500)
    sessions: list[ScheduledSession] = Field(default_factory=list, max_length=10000)
    history: list[ScheduledSession] = Field(default_factory=list, max_length=20000)
    graph: DependencyGraph
    validation: ValidationResult
    performance: Unit = 1
    missed_count: Minutes = 0
    sustainable_percent: Annotated[StrictInt, Field(ge=25, le=100)] = 100
    processed_feedback: list[str] = Field(default_factory=list, max_length=10000)
    feedback_audit: list[dict] = Field(default_factory=list, max_length=10000)
    revisions: list[PlanRevision] = Field(default_factory=list)
    changes: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class TaskProgress(Model):
    task_id: Identifier
    status: Literal["completed", "partial", "missed", "mastered"]
    # Cumulative per-task counters, not deltas: repeated events cannot double count effort.
    completed_minutes: Minutes = 0
    actual_minutes: Minutes = 0
    assessment: Assessment | None = None
    evidence: str = Field(default="", max_length=4000)
    reason: Literal[
        "scheduling_conflict",
        "duration_estimate",
        "learning_difficulty",
        "health_or_personal",
        "unspecified",
    ] = "unspecified"
    session_ids: list[str] = Field(default_factory=list, max_length=100)


class ProgressFeedback(Model):
    schema_version: Literal["study-feedback-1.0"] = "study-feedback-1.0"
    feedback_id: Identifier
    plan_id: Identifier
    plan_version: Annotated[StrictInt, Field(ge=0)]
    observed_on: date
    updates: list[TaskProgress] = Field(default_factory=list, max_length=200)
    constraints_patch: dict = Field(default_factory=dict)
    deadlines: dict[str, date] = Field(default_factory=dict)
    priorities: dict[str, Unit] = Field(default_factory=dict)
    career_change: bool = False

    @model_validator(mode="after")
    def unique(self):
        ids = [u.task_id for u in self.updates]
        if len(ids) != len(set(ids)):
            raise ValueError("Feedback contains duplicate task updates")
        return self


class SessionState(Model):
    trajectory: CareerTrajectory | None = None
    constraints: PlanningConstraints = Field(default_factory=PlanningConstraints)
    plan: CareerPlan | None = None
    confirmed_plan: CareerPlan | None = None
    processed_messages: list[str] = Field(default_factory=list, max_length=10000)
    last_reply: str = ""
    sent_handoffs: list[str] = Field(default_factory=list)


class PlanHandoff(Model):
    schema_version: Literal["goal-handoff-1.0"] = "goal-handoff-1.0"
    handoff_id: Identifier
    binding_id: Annotated[str, Field(min_length=24, max_length=128)] | None = None
    plan: CareerPlan

    @model_validator(mode="after")
    def confirmed(self):
        if self.plan.status != "confirmed" or self.plan.version < 1:
            raise ValueError("Handoff requires a confirmed plan revision")
        return self


class FeedbackEnvelope(Model):
    schema_version: Literal["study-feedback-envelope-1.0"]
    binding_id: Annotated[str, Field(min_length=24, max_length=128)]
    feedback: ProgressFeedback
