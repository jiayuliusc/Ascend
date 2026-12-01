"""StudyCoach uAgent: Chat Protocol over an Agentverse mailbox.

Who can talk to it:
* Students (any verified sender, including via ASI:One): each sender address has its own
  CoachState in ``ctx.storage``. They paste GoalPlanner's exported plan, then chat.
* GoalPlanner (``GOAL_PLANNER_ADDRESS``): forwards confirmed plans as ``goal-handoff-1.0``
  with a ``binding_id``. Stored per binding. StudyCoach never replies to GoalPlanner with
  plain text (GoalPlanner would treat it as a chat message and answer, causing a loop);
  it only ever sends ``study-feedback-envelope-1.0``.

Feedback for a pasted plan (no binding) is returned to the student as a ready-to-paste
``feedback {...}`` message for GoalPlanner, which GoalPlanner's chat already accepts.
Inside the Ascend web app the backend applies feedback directly (see backend/bridge.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, TextContent, chat_protocol_spec

from . import accountability
from .brain import Clock, answer
from .cards import build_reply, normalize_incoming
from .feedback import compact
from .plan import PlanError, parse_plan
from .schemas import CoachState
from .service import StudyCoach

USER = "study-coach:user:"
BINDING = "study-coach:binding:"
USERS = "study-coach:users"
SEEN = "study-coach:seen:"
_LOCKS: dict[str, asyncio.Lock] = {}
MAX_TEXT = 120_000


def clock_for(state: CoachState, default_tz: str) -> Clock:
    tz = ZoneInfo((state.plan.timezone if state.plan else None) or default_tz)
    now = datetime.now(tz)
    return Clock(today=now.date(), now=time.time(), minute=now.hour * 60 + now.minute)


def _text(msg: ChatMessage) -> str:
    return "\n".join(c.text for c in msg.content if isinstance(c, TextContent))


async def handle_goalplanner(ctx: Context, text: str) -> None:
    """Store a bound handoff. Never answer GoalPlanner in plain text (see module docstring)."""
    try:
        view, meta = parse_plan(text)
    except PlanError:
        ctx.logger.info("GoalPlanner message ignored (not a handoff)")
        return
    if not meta["binding_id"]:
        ctx.logger.warning("GoalPlanner handoff without binding ignored")
        return
    key = BINDING + meta["binding_id"]
    coach = StudyCoach(ctx.storage.get(key) or None)
    coach.sync_plan(text)
    ctx.storage.set(key, coach.state.model_dump(mode="json"))
    ctx.logger.info(f"Stored GoalPlanner plan {view.plan_id} v{view.version}")


async def handle_chat(ctx: Context, sender: str, msg: ChatMessage, goal_planner: str, default_tz: str, responder=answer) -> None:
    await ctx.send(sender, ChatAcknowledgement(timestamp=datetime.now(UTC), acknowledged_msg_id=msg.msg_id))
    text = normalize_incoming(_text(msg))
    if not text:
        return
    if goal_planner and sender == goal_planner:
        await handle_goalplanner(ctx, text)
        return
    if len(text) > MAX_TEXT:
        await ctx.send(sender, build_reply("Message too large. Please send under 100 KB."))
        return
    key = USER + sender
    async with _LOCKS.setdefault(key, asyncio.Lock()):
        seen = ctx.storage.get(SEEN + sender) or []
        if str(msg.msg_id) in seen:
            return  # duplicate delivery
        raw = ctx.storage.get(key)
        state = CoachState.model_validate(raw) if raw else CoachState()
        try:
            turn = await responder(text, state, clock_for(state, default_tz))
        except Exception:
            ctx.logger.error("StudyCoach turn failed (payload omitted)")
            await ctx.send(sender, build_reply("Something went wrong; your progress is unchanged. Try again or send 'help'."))
            return
        reply = turn.reply
        coach = StudyCoach(turn.state)
        unsent = []
        for event in turn.events:
            if coach.state.binding_id and goal_planner:
                await ctx.send(goal_planner, _chat(json.dumps(coach.envelope(event))))
            else:
                unsent.append(event)
        if unsent:
            # Pasted plan: no automatic link to GoalPlanner. Keep updates out of the chat.
            coach.state.outbox = compact([*coach.state.outbox, *unsent])[-50:]
            n = len(coach.state.outbox)
            reply += f"\n\n_{n} progress update{'s' if n > 1 else ''} saved for GoalPlanner. Send `goalplanner update` when you want to sync your plan._"
        ctx.storage.set(key, coach.state.model_dump(mode="json"))
        ctx.storage.set(SEEN + sender, [*seen[-199:], str(msg.msg_id)])
        users = ctx.storage.get(USERS) or []
        if sender not in users:
            ctx.storage.set(USERS, [*users, sender][-5000:])
        progress = None
        if coach.state.plan:
            clk = clock_for(coach.state, default_tz)
            progress = coach.progress(clk.today, clk.minute)
        await ctx.send(sender, build_reply(reply, progress))


def _chat(text: str) -> ChatMessage:
    return ChatMessage(timestamp=datetime.now(UTC), msg_id=str(uuid4()), content=[TextContent(text=text)])


async def send_reminders(ctx: Context, default_tz: str) -> None:
    """Once a day, between 9:00 and 21:00 local, nudge students who are behind."""
    for sender in ctx.storage.get(USERS) or []:
        raw = ctx.storage.get(USER + sender)
        if not raw:
            continue
        state = CoachState.model_validate(raw)
        if not (state.plan and state.settings.reminders):
            continue
        clk = clock_for(state, default_tz)
        if state.last_reminder_on == clk.today or not 9 * 60 <= clk.minute <= 21 * 60:
            continue
        info = accountability.insights(state, clk.today, clk.minute)
        if not info["behind"]:
            continue
        nudge = accountability.nudge(state, clk.today, clk.minute, info)
        state.last_reminder_on = clk.today
        ctx.storage.set(USER + sender, state.model_dump(mode="json"))
        await ctx.send(sender, _chat("StudyCoach: " + nudge["text"] + " Reply 'move' to reschedule or 'next' for instructions."))


def use_certifi_bundle() -> None:
    """Point OpenSSL at certifi's CA bundle unless the user already chose one.

    uv-installed (python-build-standalone) Python on macOS has no system CA store, so the
    uAgents mailbox/manifest client (aiohttp) fails with CERTIFICATE_VERIFY_FAILED against
    agentverse.ai. httpx-based clients (OpenAI/OpenRouter) already use certifi, which is
    why the LLM works while the mailbox doesn't.
    """
    if os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi
    except ImportError:  # pragma: no cover - certifi ships with uagents' dependencies
        return
    os.environ["SSL_CERT_FILE"] = certifi.where()


def create_agent() -> Agent:
    load_dotenv()
    use_certifi_bundle()
    seed = os.getenv("AGENT_SEED", "").strip()
    if not seed:
        raise ValueError("Set a unique, persistent AGENT_SEED in .env before starting StudyCoach")
    goal_planner = os.getenv("GOAL_PLANNER_ADDRESS", "").strip()
    default_tz = os.getenv("AGENT_TIMEZONE", "America/Los_Angeles")
    ZoneInfo(default_tz)
    agent = Agent(
        name="StudyCoach",
        seed=seed,
        port=int(os.getenv("AGENT_PORT", "8002")),
        mailbox=True,
        description="Ascend Study & Accountability agent: tracks study sessions against your GoalPlanner plan and keeps you on pace.",
        readme_path=str(Path(__file__).with_name("PROFILE.md")),
        publish_agent_details=True,
    )
    chat = Protocol(spec=chat_protocol_spec)

    @chat.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage) -> None:
        await handle_chat(ctx, sender, msg, goal_planner, default_tz)

    @chat.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, ack: ChatAcknowledgement) -> None:
        pass

    agent.include(chat, publish_manifest=True)

    @agent.on_interval(period=3600.0)
    async def reminders(ctx: Context) -> None:
        await send_reminders(ctx, default_tz)

    return agent


def main() -> None:
    create_agent().run()


if __name__ == "__main__":
    main()
