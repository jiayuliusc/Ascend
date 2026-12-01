"""Glue between the Ascend UI and the agent cores.

Each agent ships a deterministic core plus a uAgents/ASI:One chat wrapper. This
module calls the cores in-process (no mailbox, no LLM keys needed) and reshapes
their output into the types the UI renders (`src/services/agents.ts`):

    LinkedIn data (pathwise_linkedin)  -> AlumniPath[]
    PathFinder (career-trajectory)     -> Trajectory[]
    GoalPlanner (goal-planning)        -> Plan
    StudyCoach (study-accountability)  -> SessionResult, Progress, nudges

Study sessions, progress and "move it" are handled by StudyCoach, the Study &
Accountability agent. It turns logged study into GoalPlanner `study-feedback-1.0`
events, which the bridge applies to GoalPlanner in-process so the plan adapts.

The original stand-in (`SessionLog` + `_standin_*`) is kept as a fallback: set
`ASCEND_STUDY_ENGINE=standin` to use it. It is also used automatically if the
StudyCoach package can't be imported.
"""

from __future__ import annotations


import logging
import os
import sys
import threading
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

AGENTS = Path(__file__).resolve().parent.parent / "agents"
for sub in ("linkedin-data", "career-trajectory", "goal-planning/src", "study-accountability/src"):
    path = str(AGENTS / sub)
    if path not in sys.path:
        sys.path.insert(0, path)

import career_profile as pf  # noqa: E402  (PathFinder)
import onet  # noqa: E402
import resume as resume_mod  # noqa: E402
import scoring  # noqa: E402
import trajectories  # noqa: E402
from goal_planning.schemas import CareerPlan, SessionState  # noqa: E402
from goal_planning.service import PlanningService  # noqa: E402
from pathwise_linkedin import Config, find_usc_alumni, make_client  # noqa: E402

log = logging.getLogger("ascend.bridge")

try:  # StudyCoach (Study & Accountability agent)
    from study_coach import CoachError, StudyCoach  # noqa: E402
    from study_coach.service import record_to_ui  # noqa: E402
except ImportError:  # pragma: no cover - only when the agent folder is missing
    StudyCoach = None  # type: ignore[assignment,misc]


def study_engine() -> str:
    """'agent' (StudyCoach) unless ASCEND_STUDY_ENGINE=standin or StudyCoach is unavailable."""
    wanted = os.environ.get("ASCEND_STUDY_ENGINE", "agent").strip().lower()
    return "agent" if wanted != "standin" and StudyCoach is not None else "standin"


class BridgeError(Exception):
    """A user-facing failure (bad input, agent refused). Message is safe to show."""


# Default availability until the UI collects it: weekday evenings + Saturday morning,
# 10 h/week. Matches GoalPlanner's examples/constraints.json minus the exam period.
DEFAULT_CONSTRAINTS = {
    "weekly_minutes": 600,
    "daily_windows": {
        "0": [{"start": 1080, "end": 1260}],
        "2": [{"start": 1080, "end": 1260}],
        "4": [{"start": 1080, "end": 1260}],
        "5": [{"start": 600, "end": 780}],
    },
    "preferred_days": [0, 2, 4],
    "daily_limit_minutes": 180,
    "max_session_minutes": 60,
    "buffer_percent": 15,
    "horizon_days": 14,
    "learning_methods": ["project", "practice"],
}

PATH_LABELS = {
    "direct_transition": "direct route",
    "skill_bridge_transition": "skill-bridge route",
    "intermediate_role_transition": "stepping-stone route",
    "longer_reskilling_path": "reskilling route",
}


# --------------------------------------------------------------------------- alumni


def search_alumni(role: str, company: str) -> dict:
    """Run the LinkedIn pipeline. Mock fixtures unless PATHWISE_LINKEDIN_MODE=live."""
    role, company = role.strip(), company.strip()
    if not role or not company or role.lower() in {"not sure", "not sure yet"}:
        raise BridgeError("tell us a target role and a dream company so we can find alumni.")
    cfg = Config()
    client = make_client(cfg, live=cfg.mode == "live")
    try:
        return find_usc_alumni(f"{role} at {company}", role=role, company=company, client=client)
    except ValueError as exc:
        raise BridgeError(str(exc)) from exc


def _year(value) -> int | None:
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return None


def alumni_to_ui(person: dict) -> dict:
    stops = [
        *person.get("usc", {}).get("internships", []),
        *person.get("after_usc", {}).get("roles_before_target", []),
        person.get("target_role") or {},
    ]
    roles = [
        {"title": (s.get("title") or "").lower(), "company": s.get("company") or "", "year": _year(s.get("start"))}
        for s in sorted(stops, key=lambda s: s.get("start") or "")
        if s.get("title")
    ]
    full_name = (person.get("person") or {}).get("full_name") or "alum"
    summary = person.get("trajectory_summary") or {}
    return {
        "id": (person.get("person") or {}).get("id") or full_name,
        # First name only: the UI never needs the full profile identity.
        "firstName": full_name.split()[0],
        "graduationYear": _year(summary.get("usc_graduation")),
        "school": "USC",
        "roles": roles,
        "yearsToTarget": summary.get("years_from_graduation_to_target"),
    }


def alumni_benchmark(role: str, alumni: list[dict], limit: int = 10) -> dict | None:
    """Role benchmark built from skills that recur among matched alumni.

    Used only when O*NET has no skill data (no ONET_API_KEY). Required level is
    capped at 3 (proficient): a handful of profiles is not evidence of expert bars.
    """
    if not alumni:
        return None
    counts = Counter(
        skill for a in alumni for skill in {s.strip() for s in a.get("skills") or [] if s and s.strip()}
    )
    if not counts:
        return None
    n = len(alumni)
    skills = []
    for name, count in counts.most_common(limit):
        importance = round(100 * count / n)
        skills.append(
            {"name": name, "importance": importance, "required_level": min(3, onet.importance_to_level(importance))}
        )
    return {"core_skills": skills, "source": f"Skills listed by {n} matched USC alumni (LinkedIn)"}


# --------------------------------------------------------------------- pathfinder


def build_profile(form: dict, resume_name: str | None, resume_bytes: bytes | None, as_of: date) -> tuple[dict, list[str]]:
    """Canonical PathFinder profile from the start form plus an optional résumé."""
    # Built directly: PathFinder's structured parser rejects a profile with no
    # experience yet, which is exactly where many students start.
    profile, warnings = pf.empty_profile(), []
    if form.get("targetRole"):
        profile["target_roles"] = [form["targetRole"].strip()[:80]]
    if form.get("school") or form.get("major"):
        profile["education"] = [
            {
                "degree": "",
                "field": pf.redact(form.get("major", ""))[:80],
                "school": pf.redact(form.get("school", ""))[:80],
                "end": str(form.get("graduationYear", ""))[:10],
                "provenance": [pf.PROVENANCE_USER],
            }
        ]
    if resume_bytes:
        parsed = resume_mod.parse_resume_bytes(resume_name or "resume", resume_bytes, as_of=as_of)
        if parsed.get("status") != "ok":
            raise BridgeError(f"couldn't read that résumé: {parsed.get('error') or 'unsupported file'}")
        profile = pf.reconcile(profile, parsed["profile"])
        warnings += parsed.get("warnings") or []
    return profile, [w for w in warnings if "schema_version" not in w]


def analyze(profile: dict, role: str, alumni: list[dict], as_of: date) -> tuple[dict, dict]:
    benchmark = onet.provider().benchmark(role)
    if not benchmark.get("core_skills"):
        extra = alumni_benchmark(role, alumni)
        if extra:
            benchmark["core_skills"] = extra["core_skills"]
            benchmark["provider"] = "alumni"
            benchmark["source"] = extra["source"]
            benchmark["unavailable_fields"] = [f for f in benchmark["unavailable_fields"] if f != "core_skills"]
    analysis = scoring.analyze(profile, benchmark, as_of=as_of)
    return analysis, trajectories.plan(profile, analysis, benchmark)


def _skill_name(strength: str) -> str:
    return strength.split(" (")[0].strip()


def trajectory_to_ui(path: dict, analysis: dict, alumni: list[dict], recommended_id: str) -> dict:
    gaps = analysis.get("gaps") or []
    alumni_note = ""
    years = [a["trajectory_summary"].get("years_from_graduation_to_target") for a in alumni]
    years = sorted(y for y in years if isinstance(y, (int, float)))
    if years:
        alumni_note = f" Matched alumni reached the role a median {years[len(years) // 2]:g} years after graduating."
    return {
        "id": path["id"],
        "title": PATH_LABELS.get(path.get("type"), path.get("type", "route").replace("_", " ")),
        "roles": [r.lower() for r in path.get("roles") or []],
        "readiness": analysis.get("readiness_score", 0),
        "alumniCount": len(alumni),
        "estimatedMonths": path.get("estimated_months"),
        "recommended": path["id"] == recommended_id,
        "skills": {
            "have": [_skill_name(s).lower() for s in analysis.get("strengths") or []][:6],
            "almost": [g["skill"].lower() for g in gaps if g["gap_type"] != "confirmed_gap"][:6],
            "missing": [g["skill"].lower() for g in gaps if g["gap_type"] == "confirmed_gap"][:6],
        },
        "evidence": (path.get("rationale") or "") + alumni_note,
    }


# --------------------------------------------------------------------- goal planner


def _short(title: str) -> str:
    return title.split(" — ")[0].split("; then")[0].strip()


def _month(d: date, today: date) -> str:
    label = d.strftime("%B").lower()
    return label if d.year == today.year else f"{label} {d.year}"


def plan_to_ui(plan: CareerPlan, today: date, notes: list[str] | None = None) -> dict:
    traj = plan.trajectory
    tasks = {t.id: t for t in plan.tasks}
    milestones = []
    for m in plan.milestones:
        mine = [t for t in plan.tasks if t.milestone_id == m.id]
        estimated = sum(t.estimated_minutes for t in mine) or 1
        done = sum(t.estimated_minutes if t.status in ("completed", "skipped") else t.completed_minutes for t in mine)
        milestones.append(
            {
                "id": m.id,
                "title": m.title.lower(),
                "targetMonth": _month(m.end, today),
                "progress": round(100 * done / estimated),
                "goals": [_short(t.title) for t in mine],
            }
        )
    titles = {m.id: m.title.lower() for m in plan.milestones}

    upcoming = sorted((s for s in plan.sessions if s.date >= today), key=lambda s: (s.date, s.start))
    week_end = today + timedelta(days=6)
    weekly, seen = [], set()
    for s in upcoming:
        if s.date > week_end or s.task_id in seen or s.task_id not in tasks:
            continue
        seen.add(s.task_id)
        t = tasks[s.task_id]
        weekly.append(
            {"id": t.id, "text": _short(t.title), "skill": (t.skill or t.category).lower(), "milestone": titles.get(t.milestone_id, "")}
        )

    first_day = upcoming[0].date if upcoming else None
    daily = []
    for s in upcoming:
        if s.date != first_day:
            break
        t = tasks.get(s.task_id)
        daily.append(
            {
                "id": s.id,
                "taskId": s.task_id,
                "text": s.action or (_short(t.title) if t else "study session"),
                "skill": ((t.skill or t.category) if t else "").lower(),
                "minutes": s.minutes,
                "time": f"{s.start // 60:02d}:{s.start % 60:02d}",
            }
        )
    if first_day is None:
        daily_label = "today"
    elif first_day == today:
        daily_label = "today"
    else:
        daily_label = f"next up · {first_day.strftime('%a %b %-d').lower()}"

    return {
        "planId": plan.id,
        "version": plan.version,
        "status": plan.status,
        "trajectory": " → ".join(r.lower() for r in traj.selected_path.roles),
        "readiness": traj.scores.readiness,
        "gaps": [g.skill.lower() for g in traj.skill_gaps],
        "milestones": milestones,
        "weeklyGoals": weekly,
        "dailyGoals": daily,
        "dailyLabel": daily_label,
        "notes": notes or [],
    }


def _ok(result: dict) -> dict:
    if "error" in result:
        raise BridgeError(result["error"])
    return result


# --------------------------------------------------------------------- session state


@dataclass
class SessionLog:
    id: str
    on: date
    goal: str
    duration: int
    notes: str
    task_id: str | None = None

    def to_ui(self) -> dict:
        return {
            "id": self.id,
            "date": self.on.strftime("%b %-d").lower(),
            "goal": self.goal,
            "duration": self.duration,
            "notes": self.notes,
        }


@dataclass
class UserSession:
    profile: dict | None = None
    target_role: str = ""
    alumni: list[dict] = field(default_factory=list)
    analysis: dict | None = None
    plan_options: dict | None = None
    planner: SessionState | None = None
    plan_notes: list[str] = field(default_factory=list)
    logs: list[SessionLog] = field(default_factory=list)  # stand-in only
    coach: object | None = None  # StudyCoach, created on first use
    lock: threading.RLock = field(default_factory=threading.RLock)


class Bridge:
    """Per-browser state, kept in memory for the lifetime of the server process."""

    def __init__(self, today=date.today, now=datetime.now):
        self._today = today
        self._now = now
        self._sessions: dict[str, UserSession] = {}
        self._lock = threading.Lock()

    def session(self, sid: str) -> UserSession:
        with self._lock:
            return self._sessions.setdefault(sid, UserSession())

    # -- step 1: profile + alumni ---------------------------------------------------

    def start(self, sid: str, form: dict, resume_name: str | None = None, resume_bytes: bytes | None = None) -> dict:
        s = self.session(sid)
        with s.lock:
            today = self._today()
            profile, warnings = build_profile(form, resume_name, resume_bytes, today)
            result = search_alumni(form.get("targetRole", ""), form.get("company", ""))
            s.profile, s.target_role, s.alumni = profile, form["targetRole"].strip(), result["alumni"]
            s.analysis = s.plan_options = s.planner = None
            s.plan_notes = []
            return {
                "alumni": [alumni_to_ui(a) for a in s.alumni],
                "source": result.get("source"),
                "warnings": warnings + list(result.get("warnings") or []),
            }

    def alumni(self, sid: str) -> dict:
        s = self.session(sid)
        return {"alumni": [alumni_to_ui(a) for a in s.alumni], "warnings": []}

    # -- step 2: PathFinder -----------------------------------------------------------

    def trajectories(self, sid: str) -> dict:
        s = self.session(sid)
        with s.lock:
            if s.profile is None:
                raise BridgeError("start with your profile so pathfinder has evidence to compare.")
            s.analysis, s.plan_options = analyze(s.profile, s.target_role, s.alumni, self._today())
            rec = s.plan_options["recommended_id"]
            options = sorted(s.plan_options["paths"], key=lambda p: p["id"] != rec)
            return {
                "trajectories": [trajectory_to_ui(p, s.analysis, s.alumni, rec) for p in options],
                "benchmark": s.analysis.get("benchmark", {}).get("source") if isinstance(s.analysis.get("benchmark"), dict) else None,
                "disclaimer": s.plan_options.get("disclaimer"),
            }

    # -- step 3: GoalPlanner ----------------------------------------------------------

    def _service(self, s: UserSession) -> PlanningService:
        now = self._now()
        return PlanningService(s.planner, self._today(), allow_confirm=True, now_minute=now.hour * 60 + now.minute)

    def _try_confirm(self, s: UserSession, service: PlanningService) -> list[str]:
        """Confirm when GoalPlanner accepts it. A refusal keeps the draft and becomes a UI note."""
        notes: list[str] = []
        for _ in range(2):  # a first call may just refresh an elapsed draft
            result = service.execute("confirm_plan")
            if "error" in result:
                notes.append(result["error"])
                break
            if service.state.plan and service.state.plan.status == "confirmed":
                break
        s.planner = service.state
        return notes

    def confirm(self, sid: str, path_id: str, timezone: str | None = None) -> dict:
        s = self.session(sid)
        with s.lock:
            if not (s.profile and s.analysis and s.plan_options):
                raise BridgeError("pick a path first.")
            if path_id not in {p["id"] for p in s.plan_options["paths"]}:
                raise BridgeError("that path isn't one of pathfinder's options anymore — reload the paths.")
            selection = trajectories.select(s.plan_options, s.analysis, path_id)
            payload = trajectories.build_payload(s.profile, s.analysis, selection)
            errors = trajectories.validate_payload(payload)
            if errors:
                raise BridgeError("pathfinder's handoff didn't validate: " + "; ".join(errors[:3]))
            constraints = dict(DEFAULT_CONSTRAINTS)
            if timezone:
                constraints["timezone"] = timezone
            s.planner = None
            service = self._service(s)
            _ok(service.execute("ingest_trajectory", raw=trajectories.dumps(payload)))
            _ok(service.execute("collect_constraints", patch=constraints))
            _ok(service.execute("generate_milestones"))
            _ok(service.execute("generate_schedule"))
            s.plan_notes = self._try_confirm(s, service)
            return plan_to_ui(s.planner.plan, self._today(), s.plan_notes)

    def plan(self, sid: str) -> dict | None:
        s = self.session(sid)
        if not (s.planner and s.planner.plan):
            return None
        return plan_to_ui(s.planner.plan, self._today(), s.plan_notes)

    # -- step 4: study ----------------------------------------------------------------
    # Public methods route to StudyCoach (default) or the original stand-in.

    def log_session(self, sid: str, goal: str, duration: int, notes: str, task_id: str | None) -> dict:
        if study_engine() == "standin":
            return self._standin_log_session(sid, goal, duration, notes, task_id)
        return self._coach_log_session(sid, goal, duration, notes, task_id)

    def defer(self, sid: str) -> dict:
        if study_engine() == "standin":
            return self._standin_defer(sid)
        return self._coach_defer(sid)

    def progress(self, sid: str) -> dict:
        if study_engine() == "standin":
            return self._standin_progress(sid)
        return self._coach_progress(sid)

    def complete_task(self, sid: str, task_id: str, evidence: str, score: float | None = None) -> dict:
        """Mark a task done with evidence (StudyCoach only). GoalPlanner unlocks dependent work."""
        if study_engine() == "standin":
            raise BridgeError("task completion needs the study agent (ASCEND_STUDY_ENGINE=agent).")
        s = self.session(sid)
        with s.lock:
            coach = self._coach(s)
            try:
                events = coach.complete_task(task_id, evidence, self._today(), score)
            except CoachError as exc:
                raise BridgeError(str(exc)) from exc
            warnings = self._apply_all(s, coach, events)
            if warnings:
                raise BridgeError(warnings[0])
            return {"plan": self.plan(sid), "progress": self._coach_progress(sid)}

    # -- StudyCoach --------------------------------------------------------------------

    def _now_minute(self) -> int:
        now = self._now()
        return now.hour * 60 + now.minute

    def _coach(self, s: UserSession):
        """This browser's StudyCoach, synced to GoalPlanner's current plan."""
        if s.coach is None:
            s.coach = StudyCoach()
        if s.planner and s.planner.plan:
            plan = s.planner.plan
            current = s.coach.state.plan
            if current is None or (current.plan_id, current.version, current.status) != (plan.id, plan.version, plan.status) \
                    or len(current.processed_feedback) != len(plan.processed_feedback):
                s.coach.sync_plan(plan.model_dump(mode="json"), require_confirmed=False)
        return s.coach

    def _apply_event(self, s: UserSession, coach, event: dict) -> dict:
        """Deliver one StudyCoach feedback event to GoalPlanner in-process; return the new plan."""
        service = self._service(s)
        result = service.execute("process_feedback", feedback=event)
        if "error" in result:
            coach.acknowledge(event["feedback_id"], False, result["error"])
            raise BridgeError(result["error"])
        s.planner = service.state
        coach.acknowledge(event["feedback_id"], True)
        return s.planner.plan.model_dump(mode="json")

    def _apply_all(self, s: UserSession, coach, events: list[dict]) -> list[str]:
        warnings: list[str] = []
        for event in events:
            try:
                self._apply_event(s, coach, event)
            except BridgeError as exc:
                warnings.append(str(exc))
                break
        if events:
            s.plan_notes = self._try_confirm(s, self._service(s))
            self._coach(s)  # pick up the confirmed revision
        return warnings

    def _coach_log_session(self, sid: str, goal: str, duration: int, notes: str, task_id: str | None) -> dict:
        s = self.session(sid)
        with s.lock:
            coach = self._coach(s)
            if task_id and coach.state.plan and coach.state.plan.task(task_id) is None:
                task_id = None  # e.g. the UI's "focused study" placeholder: still counts as study time
            try:
                record = coach.log_session(goal=goal, minutes=max(1, int(duration)), today=self._today(),
                                           task_id=task_id, notes=notes, source="ui")
            except CoachError as exc:
                raise BridgeError(str(exc)) from exc
            warnings = []
            if s.planner and s.planner.plan:
                warnings = self._apply_all(s, coach, coach.progress_feedback(self._today()))
            return {"session": record_to_ui(record), "plan": self.plan(sid), "warnings": warnings}

    def _coach_defer(self, sid: str) -> dict:
        s = self.session(sid)
        with s.lock:
            if not (s.planner and s.planner.plan):
                raise BridgeError("there's no plan to adjust yet.")
            coach = self._coach(s)
            try:
                coach.defer(self._today(), self._now_minute(), apply=lambda e: self._apply_event(s, coach, e))
            except CoachError as exc:
                raise BridgeError(str(exc)) from exc
            s.plan_notes = self._try_confirm(s, self._service(s))
            self._coach(s)
            return self.plan(sid)

    def _coach_progress(self, sid: str) -> dict:
        s = self.session(sid)
        with s.lock:
            return self._coach(s).progress(self._today(), self._now_minute())

    # -- stand-in (fallback) -----------------------------------------------------------

    def _feedback(self, s: UserSession, updates: list[dict], **extra) -> list[str]:
        plan = s.planner.plan
        service = self._service(s)
        result = service.execute(
            "process_feedback",
            feedback={
                "feedback_id": f"ui-{uuid.uuid4().hex[:16]}",
                "plan_id": plan.id,
                "plan_version": plan.version,
                "observed_on": self._today().isoformat(),
                "updates": updates,
                **extra,
            },
        )
        if "error" in result:
            return [result["error"]]
        s.planner = service.state
        s.plan_notes = self._try_confirm(s, service)
        return []

    def _standin_log_session(self, sid: str, goal: str, duration: int, notes: str, task_id: str | None) -> dict:
        s = self.session(sid)
        with s.lock:
            log = SessionLog(f"session-{uuid.uuid4().hex[:10]}", self._today(), goal, max(1, int(duration)), notes, task_id)
            s.logs.insert(0, log)
            warnings: list[str] = []
            plan = s.planner.plan if s.planner else None
            task = next((t for t in plan.tasks if t.id == task_id), None) if plan else None
            if task and task.status not in ("completed", "skipped"):
                warnings = self._feedback(
                    s,
                    [
                        {
                            "task_id": task.id,
                            "status": "partial",
                            "completed_minutes": min(task.estimated_minutes, task.completed_minutes + log.duration),
                            "actual_minutes": task.actual_minutes + log.duration,
                        }
                    ],
                )
            return {"session": log.to_ui(), "plan": self.plan(sid), "warnings": warnings}

    def _standin_defer(self, sid: str) -> dict:
        """'move it': report the next due task as missed (scheduling conflict) so GoalPlanner replans."""
        s = self.session(sid)
        with s.lock:
            if not (s.planner and s.planner.plan):
                raise BridgeError("there's no plan to adjust yet.")
            plan = s.planner.plan
            tasks = {t.id: t for t in plan.tasks}
            due = sorted((x for x in plan.sessions if x.date >= self._today()), key=lambda x: (x.date, x.start))
            task = next((tasks[x.task_id] for x in due if tasks.get(x.task_id) and tasks[x.task_id].status == "pending"), None)
            if task is None:
                raise BridgeError("nothing pending to move.")
            warnings = self._feedback(
                s, [{"task_id": task.id, "status": "missed", "reason": "scheduling_conflict"}]
            )
            if warnings:
                raise BridgeError(warnings[0])
            return self.plan(sid)

    def _standin_progress(self, sid: str) -> dict:
        s = self.session(sid)
        today = self._today()
        monday = today - timedelta(days=today.weekday())
        daily = [0.0] * 7
        for log in s.logs:
            if monday <= log.on <= monday + timedelta(days=6):
                daily[(log.on - monday).days] += log.duration / 60
        days = {log.on for log in s.logs}
        streak, cursor = 0, today if today in days else today - timedelta(days=1)
        while cursor in days:
            streak, cursor = streak + 1, cursor - timedelta(days=1)
        return {
            "weeklyHours": round(sum(daily), 1),
            "streak": streak,
            "dailyHours": [round(h, 2) for h in daily],
            "sessions": [log.to_ui() for log in s.logs],
            "nudge": self._nudge(s, today, monday),
        }

    def _nudge(self, s: UserSession, today: date, monday: date) -> dict | None:
        if not (s.planner and s.planner.plan):
            return None
        plan = s.planner.plan
        now_min = self._now().hour * 60 + self._now().minute
        due = [
            x
            for x in plan.sessions + plan.history
            if monday <= x.date <= today and (x.date < today or x.start + x.minutes <= now_min)
        ]
        logged = sum(1 for log in s.logs if log.on >= monday)
        behind = len(due) - logged
        if behind > 0:
            word = "session" if behind == 1 else "sessions"
            return {"text": f"you're {behind} {word} behind this week. want to move a goal to next week?", "canDefer": True}
        if plan.performance < 0.6:
            return {"text": "your plan has been trimmed to a pace you can sustain. keep it steady.", "canDefer": False}
        return {"text": "you're on pace this week. keep the streak going.", "canDefer": False}
