"""Chat brain: deterministic commands first, then an LLM that can only call StudyCoach tools.

* Exact commands ("log 45 on split: notes", "start pomodoro", "stop", "move", "review")
  run without any model, so the agent works offline and demos are predictable.
* Anything else goes to an OpenAI-compatible model: OpenRouter for testing, ASI:One for
  the team's final deliverable (switch with LLM_PROVIDER). The model chooses tools; the
  tools are the same StudyCoach methods the backend uses, so every number in a reply
  comes from deterministic code. The model never edits state directly.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date

from .schemas import CoachState
from .service import CoachError, StudyCoach

PROVIDERS = {
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "openrouter/auto"),
    "asi1": ("https://api.asi1.ai/v1", "ASI_ONE_API_KEY", "ASI_ONE_MODEL", "asi1"),
}
REQUEST_TIMEOUT = 20
TURN_TIMEOUT = 45
MAX_TOOL_ROUNDS = 4

HELP = """I'm StudyCoach, Ascend's study & accountability agent. Commands:

- Paste your GoalPlanner plan JSON (export plan) to start tracking it
- `tasks` · `next` · `review`
- `log 45 on TASK: what you did`
- `start pomodoro TASK` · `distracted by SITE` · `back` · `pause` · `resume` · `stop: notes` · `status`
- `done TASK: evidence of what you produced` (or `mastered TASK 0.9: evidence`)
- `move TASK because conflict` (or estimate, difficulty, personal)
- `persona base|kind|stern` · `reminders on|off` · `reset`
- `goalplanner update`: copy saved progress updates for GoalPlanner

TASK can be words from the task title, its number from `tasks`, or its id.
Or just talk to me: "I studied 40 minutes on the split task", "how am I doing this week?"
"""

SYSTEM = """You are StudyCoach, the Study & Accountability agent in Ascend, a USC career-planning app.
You help one student follow the study plan made by GoalPlanner. Use tools for every fact: hours,
streaks, tasks, sessions, progress. Never invent numbers, tasks or dates. When the student reports
study, log it; when they finished a task, ask for concrete evidence if they gave none, then complete
it; when they can't do a task, offer to move it. Keep replies under 120 words, plain text, warm but
direct. Never show JSON or ids to the student. Tone persona: {persona}. Today is {today}."""


@dataclass
class Turn:
    reply: str
    state: CoachState
    events: list[dict] = field(default_factory=list)  # study-feedback-1.0 for GoalPlanner


@dataclass
class Clock:
    today: date
    now: float  # epoch seconds, for live timers
    minute: int  # local minutes since midnight


# ----------------------------------------------------------------------------- tools


def resolve_task(coach: StudyCoach, ref) -> str | None:
    plan = coach.state.plan
    if ref in (None, "", "none", "general"):
        return None
    if plan is None:
        raise CoachError("No plan yet: paste your GoalPlanner plan first.")
    ref = str(ref).strip()
    if plan.task(ref):
        return ref
    open_tasks = [t for t in plan.tasks if not t.done]
    if ref.isdigit() and 1 <= int(ref) <= len(open_tasks):
        return open_tasks[int(ref) - 1].id
    low = ref.lower()
    hits = [t for t in plan.tasks if low in t.label.lower() or low == (t.skill or "").lower()]
    hits = [t for t in hits if not t.done] or hits
    if len(hits) == 1 or (hits and len({t.id for t in hits}) == 1):
        return hits[0].id
    if hits:
        raise CoachError("Which one? " + "; ".join(f"{i + 1}. {t.label}" for i, t in enumerate(hits[:5])))
    raise CoachError(f"No task matches '{ref}'. Send 'tasks' to see them.")


def task_list(coach: StudyCoach) -> str:
    plan = coach.state.plan
    if plan is None:
        return "No plan yet: paste your GoalPlanner plan (export plan) to start."
    rows = []
    for i, t in enumerate([t for t in plan.tasks if not t.done], 1):
        rows.append(f"{i}. {t.label} ({t.skill or t.category}) {t.completed_minutes}/{t.estimated_minutes} min")
    done = sum(t.done for t in plan.tasks)
    return f"Plan {plan.plan_id} v{plan.version} ({plan.status}), {done}/{len(plan.tasks)} tasks done.\n" + "\n".join(rows)


def next_text(coach: StudyCoach, clock: Clock) -> str:
    n = coach.insights(clock.today, clock.minute)["next"]
    if not n:
        return "Nothing scheduled ahead. Log any study and it still counts."
    what = n["action"] if n["action"] and n["action"] != n["task"] else n["task"]
    of = f" ({n['task']})" if what != n["task"] else ""
    lines = [f"Next: {what}{of} on {n['date']} at {n['time']}, {n['minutes']} min."]
    if n["deliverable"]:
        lines.append(f"Make: {n['deliverable']}")
    lines += [f"Check: {c}" for c in n["checks"][:3]]
    return "\n".join(lines)


TOOLS = [
    {"name": "get_review", "description": "Weekly progress, adherence, slipping tasks, focus and the coach's nudge.", "parameters": {}},
    {"name": "list_tasks", "description": "Open tasks in the plan with progress.", "parameters": {}},
    {"name": "get_next", "description": "The next scheduled session with instructions and checks.", "parameters": {}},
    {
        "name": "log_study",
        "description": "Log a finished study session.",
        "parameters": {
            "minutes": {"type": "integer", "description": "focused minutes, 1-600"},
            "task": {"type": "string", "description": "task id, number from list_tasks, or words from its title; empty if general study"},
            "notes": {"type": "string"},
        },
        "required": ["minutes"],
    },
    {
        "name": "start_timer",
        "description": "Start a live study timer.",
        "parameters": {"task": {"type": "string"}, "pomodoro": {"type": "boolean"}},
    },
    {"name": "report_distraction", "description": "Student got distracted during a live session.", "parameters": {"by": {"type": "string"}}},
    {"name": "report_refocus", "description": "Student is back on task.", "parameters": {}},
    {"name": "pause_timer", "description": "Pause the live timer.", "parameters": {}},
    {"name": "resume_timer", "description": "Resume the live timer.", "parameters": {}},
    {"name": "stop_timer", "description": "Stop the live timer and log the session.", "parameters": {"notes": {"type": "string"}}},
    {
        "name": "complete_task",
        "description": "Mark a task complete. Requires concrete evidence of what was produced. score 0-1 if assessed.",
        "parameters": {"task": {"type": "string"}, "evidence": {"type": "string"}, "score": {"type": "number"}},
        "required": ["task", "evidence"],
    },
    {
        "name": "move_task",
        "description": "Report a task as missed so GoalPlanner reschedules it. Omit task to move the slipping one.",
        "parameters": {
            "task": {"type": "string"},
            "reason": {"type": "string", "enum": ["scheduling_conflict", "duration_estimate", "learning_difficulty", "health_or_personal", "unspecified"]},
        },
    },
    {"name": "set_persona", "description": "Change coaching tone.", "parameters": {"persona": {"type": "string", "enum": ["base", "kind", "stern"]}}, "required": ["persona"]},
]


def openai_tools() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": {"type": "object", "properties": t["parameters"], "required": t.get("required", [])},
            },
        }
        for t in TOOLS
    ]


def call_tool(coach: StudyCoach, name: str, args: dict, clock: Clock, events: list[dict]) -> str:
    """Run one tool against StudyCoach. Returns text for the user/model; errors are text too."""
    try:
        if name == "get_review":
            return coach.review(clock.today, clock.minute)
        if name == "list_tasks":
            return task_list(coach)
        if name == "get_next":
            return next_text(coach, clock)
        if name == "log_study":
            minutes = int(args.get("minutes") or 0)
            task_id = resolve_task(coach, args.get("task"))
            r = coach.log_session(goal="", minutes=minutes, today=clock.today, task_id=task_id, notes=args.get("notes", ""), source="chat")
            events += coach.progress_feedback(clock.today)
            return f"Logged **{r.minutes} min** on {r.goal}." + _after(coach, clock)
        if name == "start_timer":
            task_id = resolve_task(coach, args.get("task"))
            return coach.start_timer(clock.now, task_id=task_id, mode="pomodoro" if args.get("pomodoro") else "regular")
        if name == "report_distraction":
            msg = coach.report_activity(clock.now, True, args.get("by") or "something else")
            return msg or f"Noted: {args.get('by') or 'distracted'}. Grace period started; come back soon."
        if name == "report_refocus":
            return coach.report_activity(clock.now, False) or "Back on task."
        if name == "pause_timer":
            return coach.pause_timer(clock.now)
        if name == "resume_timer":
            return coach.resume_timer(clock.now)
        if name == "status":
            a = coach.state.active
            from .tracker import status_line

            return status_line(a, coach.state.settings, clock.now) if a else "No session running."
        if name == "stop_timer":
            r = coach.stop_timer(clock.now, clock.today, args.get("notes", ""))
            if r is None:
                return "Stopped. Under a minute of focus, so nothing was logged."
            events += coach.progress_feedback(clock.today)
            pct = round(100 * r.minutes / r.actual_minutes) if r.actual_minutes else 100
            extra = f", most time lost to {max(r.distractions, key=r.distractions.get)}" if r.distractions else ""
            return f"Session done: **{r.minutes} min focused** of {r.actual_minutes} ({pct}% focus{extra})." + _after(coach, clock)
        if name == "complete_task":
            task_id = resolve_task(coach, args.get("task"))
            if task_id is None:
                raise CoachError("Which task did you finish?")
            score = args.get("score")
            events += coach.complete_task(task_id, args.get("evidence", ""), clock.today, float(score) if score is not None else None)
            label = coach.state.plan.task(task_id).label
            word = "mastered" if score is not None and float(score) >= 0.85 else "complete"
            return f"Nice, **{label}** is {word}. GoalPlanner will unlock the work that depends on it."
        if name == "move_task":
            task_id = resolve_task(coach, args.get("task"))
            new = coach.defer(clock.today, clock.minute, task_id=task_id, reason=args.get("reason") or "scheduling_conflict")
            events += new
            last = new[-1]["updates"][0]
            moved = coach.state.plan.task(last["task_id"])
            done = last["completed_minutes"]
            kept = f" The {done} min you already put in still count." if done else ""
            return f"Moved **{moved.label}** to later. GoalPlanner will find it a new slot.{kept}"
        if name == "set_persona":
            persona = args.get("persona")
            if persona not in ("base", "kind", "stern"):
                raise CoachError("Persona must be base, kind or stern.")
            coach.state.settings.persona = persona
            return f"Persona set to {persona}."
        return f"Unknown tool {name}."
    except CoachError as exc:
        return f"Couldn't do that: {exc}"
    except (TypeError, ValueError) as exc:
        return f"Couldn't do that: invalid input ({exc.__class__.__name__})."


def _after(coach: StudyCoach, clock: Clock) -> str:
    p = coach.progress(clock.today, clock.minute)
    nudge = p["nudge"]["text"]
    return f"\n\nThis week: **{p['weeklyHours']}h** · {p['streak']}-day streak\n{nudge[:1].upper() + nudge[1:]}"


def goalplanner_update(coach: StudyCoach) -> str:
    """Hand over saved study-feedback events for a pasted plan, then clear them."""
    box = coach.state.outbox
    if not box:
        return "Nothing new for GoalPlanner. Your progress is already up to date."
    coach.state.outbox = []
    head = "Send GoalPlanner " + ("this message:" if len(box) == 1 else f"these {len(box)} messages, one at a time, in order:")
    return head + "\n\n" + "\n\n".join(f"```\nfeedback {json.dumps(e, separators=(',', ':'))}\n```" for e in box)


# ----------------------------------------------------------------------------- commands

_REASONS = {"conflict": "scheduling_conflict", "estimate": "duration_estimate", "difficulty": "learning_difficulty", "personal": "health_or_personal"}


def run_command(coach: StudyCoach, text: str, clock: Clock, events: list[dict]) -> str | None:
    """Deterministic commands. Returns None when the text is not a command."""
    t = text.strip()
    low = t.lower()
    if low in ("help", "/help", "?", "hi", "hello"):
        return HELP
    if t.startswith(("{", "```")) or '"goal-handoff-1.0"' in t or '"goal-plan-2.0"' in t:
        notes = coach.sync_plan(t, require_confirmed=False)
        plan = coach.state.plan
        draft = " It's still a draft in GoalPlanner; confirm it there when you can." if plan.status != "confirmed" else ""
        return "\n".join([*notes, f"Tracking plan {plan.plan_id} v{plan.version}: {len(plan.tasks)} tasks.{draft}", next_text(coach, clock)])
    if low in ("goalplanner update", "update goalplanner", "export feedback", "feedback"):
        return goalplanner_update(coach)
    if low in ("tasks", "list", "list tasks"):
        return task_list(coach)
    if low in ("next", "what's next", "whats next"):
        return next_text(coach, clock)
    if low in ("review", "progress", "stats", "how am i doing", "how am i doing?"):
        return call_tool(coach, "get_review", {}, clock, events)
    if low in ("status", "timer"):
        return call_tool(coach, "status", {}, clock, events)
    if low in ("pause", "resume", "back", "refocused"):
        return call_tool(coach, {"pause": "pause_timer", "resume": "resume_timer"}.get(low, "report_refocus"), {}, clock, events)
    if m := re.fullmatch(r"log\s+(\d+)\s*(?:m|min|mins|minutes)?(?:\s+on\s+([^:]+?))?\s*(?::\s*(.*))?", t, re.I | re.S):
        return call_tool(coach, "log_study", {"minutes": int(m[1]), "task": m[2], "notes": m[3] or ""}, clock, events)
    if m := re.fullmatch(r"start(\s+pomodoro)?(?:\s+(.+))?", t, re.I):
        return call_tool(coach, "start_timer", {"pomodoro": bool(m[1]), "task": m[2]}, clock, events)
    if m := re.fullmatch(r"stop(?:\s*:\s*(.*))?", t, re.I | re.S):
        return call_tool(coach, "stop_timer", {"notes": m[1] or ""}, clock, events)
    if m := re.fullmatch(r"distracted(?:\s+by)?\s*(.*)", t, re.I):
        return call_tool(coach, "report_distraction", {"by": m[1] or None}, clock, events)
    if m := re.fullmatch(r"(done|mastered)\s+(.+?)(?:\s+(0?\.\d+|1(?:\.0)?))?\s*:\s*(.+)", t, re.I | re.S):
        score = float(m[3]) if m[3] else (0.9 if m[1].lower() == "mastered" else None)
        return call_tool(coach, "complete_task", {"task": m[2], "evidence": m[4], "score": score}, clock, events)
    if m := re.fullmatch(r"move(?:\s+(.+?))?(?:\s+because\s+(\w+))?", t, re.I):
        return call_tool(coach, "move_task", {"task": m[1], "reason": _REASONS.get((m[2] or "conflict").lower(), "unspecified")}, clock, events)
    if m := re.fullmatch(r"persona\s+(\w+)", t, re.I):
        return call_tool(coach, "set_persona", {"persona": m[1].lower()}, clock, events)
    if m := re.fullmatch(r"reminders\s+(on|off)", t, re.I):
        coach.state.settings.reminders = m[1].lower() == "on"
        return f"Reminders {m[1].lower()}."
    return None


# ----------------------------------------------------------------------------- LLM


def llm_config() -> tuple[str, str, str] | None:
    """(base_url, api_key, model) for the chosen provider, or None when no key is set."""
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if not provider:
        provider = "asi1" if os.getenv("ASI_ONE_API_KEY") else "openrouter"
    if provider not in PROVIDERS:
        return None
    base, key_env, model_env, default_model = PROVIDERS[provider]
    key = os.getenv(key_env, "").strip()
    return (base, key, os.getenv(model_env, "").strip() or default_model) if key else None


def make_client():
    cfg = llm_config()
    if cfg is None:
        return None, None
    from openai import AsyncOpenAI

    base, key, model = cfg
    headers = {"HTTP-Referer": "https://github.com/jiayuliusc/Ascend", "X-Title": "Ascend StudyCoach"} if "openrouter" in base else None
    return AsyncOpenAI(base_url=base, api_key=key, timeout=REQUEST_TIMEOUT, max_retries=0, default_headers=headers), model


async def llm_turn(coach: StudyCoach, text: str, clock: Clock, events: list[dict], client, model: str) -> str:
    messages = [
        {"role": "system", "content": SYSTEM.format(persona=coach.state.settings.persona, today=clock.today.isoformat())},
        {"role": "user", "content": text[:4000]},
    ]
    tools = openai_tools()
    for _ in range(MAX_TOOL_ROUNDS):
        resp = await client.chat.completions.create(model=model, messages=messages, tools=tools, temperature=0, max_tokens=500)
        msg = resp.choices[0].message
        if not msg.tool_calls:
            return (msg.content or "").strip() or "Done."
        messages.append({"role": "assistant", "content": msg.content or "", "tool_calls": [c.model_dump() for c in msg.tool_calls]})
        for c in msg.tool_calls:
            try:
                args = json.loads(c.function.arguments or "{}")
            except ValueError:
                args = {}
            result = call_tool(coach, c.function.name, args if isinstance(args, dict) else {}, clock, events)
            messages.append({"role": "tool", "tool_call_id": c.id, "content": result[:4000]})
    return "I ran out of steps on that one. Try a direct command (send 'help')."


async def answer(text: str, state: CoachState | dict | None, clock: Clock | None = None, client=None, model: str | None = None) -> Turn:
    """One chat turn. State is copied: on a failed model turn nothing changes."""
    clock = clock or Clock(today=date.today(), now=time.time(), minute=_minute_now())
    start = CoachState.model_validate(state) if isinstance(state, dict) else (state or CoachState())
    coach = StudyCoach(start.model_copy(deep=True))
    events: list[dict] = []
    text = (text or "").strip()
    if text.lower() == "reset":
        return Turn("Reset. Your StudyCoach history is cleared; paste a plan to start again.", CoachState())
    try:
        reply = run_command(coach, text, clock, events)
    except CoachError as exc:
        return Turn(f"Couldn't do that: {exc}", start)
    if reply is None:
        if client is None:
            client, model = make_client()
        if client is None:
            return Turn("I didn't recognise that command, and no LLM key is set for free-form chat.\n\n" + HELP, start)
        try:
            reply = await asyncio.wait_for(llm_turn(coach, text, clock, events, client, model), TURN_TIMEOUT)
        except Exception as exc:  # network, auth, timeout, provider error: roll back
            return Turn(f"The language model didn't answer ({exc.__class__.__name__}); nothing was changed. Commands still work: send 'help'.", start)
    return Turn(reply, coach.state, events)


def _minute_now() -> int:
    t = time.localtime()
    return t.tm_hour * 60 + t.tm_min
