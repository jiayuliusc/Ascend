"""Mailbox adapter with verified-sender isolation and explicit relay bindings."""

import asyncio
import json
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    TextContent,
    chat_protocol_spec,
)

from .brain import answer
from .cards import build_reply, normalize_incoming
from .schemas import (
    FeedbackEnvelope,
    PlanHandoff,
    PlanningConstraints,
    SessionState,
    parse_trajectory,
)
from .service import export_plan

_LOCKS: dict[str, asyncio.Lock] = {}


@dataclass(frozen=True)
class Routing:
    coach: str = ""
    upstream: str = ""
    frontend: str = ""
    timezone: str = "America/Los_Angeles"


def _json(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


async def handle_chat(
    ctx, sender: str, msg: ChatMessage, routing: Routing, responder=answer
) -> None:
    await ctx.send(
        sender, ChatAcknowledgement(timestamp=datetime.now(UTC), acknowledged_msg_id=msg.msg_id)
    )
    text = normalize_incoming(msg.text())
    if not text:
        return
    if len(text) > 120000:
        await ctx.send(sender, build_reply("Message too large. Please send under 100 KB."))
        return
    data = _json(text)
    key = f"goal-planning:user:{sender}"
    frontend_session = None
    feedback_bound = False
    if isinstance(data, dict) and data.get("schema_version") == "session-envelope-1.0":
        if (
            not routing.frontend
            or sender != routing.frontend
            or set(data) != {"schema_version", "session_id", "message"}
        ):
            await ctx.send(sender, build_reply("Untrusted or malformed frontend session envelope."))
            return
        session = data.get("session_id")
        if (
            not isinstance(session, str)
            or not 16 <= len(session) <= 128
            or not isinstance(data.get("message"), str)
        ):
            await ctx.send(
                sender, build_reply("Frontend session_id must be an opaque 16-128 character ID.")
            )
            return
        # The trusted frontend authenticates students and guarantees unguessable, stable session IDs.
        frontend_session = session
        key = "goal-planning:frontend:" + sender + ":" + session
        text = normalize_incoming(data["message"])
    elif isinstance(data, dict) and data.get("schema_version") == "study-feedback-envelope-1.0":
        if (
            not routing.coach
            or sender != routing.coach
            or set(data) != {"schema_version", "binding_id", "feedback"}
        ):
            await ctx.send(
                sender,
                build_reply("Feedback requires the configured StudyCoach sender and a binding."),
            )
            return
        binding = data.get("binding_id")
        if not isinstance(binding, str) or len(binding) > 128:
            await ctx.send(sender, build_reply("Invalid feedback binding."))
            return
        key = ctx.storage.get("goal-planning:binding:" + binding)
        if not isinstance(key, str):
            await ctx.send(sender, build_reply("Unknown feedback binding."))
            return
        try:
            feedback = FeedbackEnvelope.model_validate(data).feedback
        except ValueError:
            await ctx.send(
                sender, build_reply("Malformed StudyCoach feedback; no changes applied.")
            )
            return
        feedback_bound = True
        text = "feedback " + feedback.model_dump_json()
    elif (routing.upstream and sender == routing.upstream) or text.startswith(
        "Trajectory for goal planning:"
    ):
        # Upstream schema 2.0 carries no verifiable end-user/session ownership.
        try:
            parse_trajectory(text)
            reply = (
                "PathFinder handoff validated. Automatic user binding is not present in schema 2.0. "
                "Have the student paste the raw JSON into GoalPlanner directly, or use the configured "
                "authenticated frontend session envelope. No student plan was stored under PathFinder."
            )
        except ValueError:
            reply = "Invalid PathFinder trajectory; no state was stored."
        await ctx.send(sender, build_reply(reply))
        return
    elif routing.coach and sender == routing.coach:
        await ctx.send(sender, build_reply("StudyCoach must use a bound feedback envelope."))
        return
    async with _LOCKS.setdefault(key, asyncio.Lock()):
        try:
            raw = ctx.storage.get(key) or {}
            state = (
                SessionState.model_validate(raw)
                if raw
                else SessionState(constraints=PlanningConstraints(timezone=routing.timezone))
            )
            mid = str(msg.msg_id)
            if mid in state.processed_messages:
                await ctx.send(
                    sender, build_reply("This message was already processed; no changes applied.")
                )
                return
            local = datetime.now(ZoneInfo(state.constraints.timezone))
            today = local.date()
            reply, updated = await responder(
                text, state, today, now_minute=local.hour * 60 + local.minute
            )
            updated = SessionState.model_validate(updated)
            # Reset cannot orphan a coach binding; revoke it before state replacement.
            if text.lower() == "reset":
                old_binding = ctx.storage.get("goal-planning:owner-binding:" + key)
                if old_binding:
                    ctx.storage.set("goal-planning:binding:" + old_binding, None)
                    ctx.storage.set("goal-planning:owner-binding:" + key, None)
            updated.processed_messages = [*state.processed_messages[-9998:], mid]
            updated.last_reply = reply[:20000]
            ctx.storage.set(key, updated.model_dump(mode="json"))
            if (
                routing.coach
                and updated.plan
                and updated.plan.status == "confirmed"
                and not feedback_bound
            ):
                stamp = f"{updated.plan.id}:{updated.plan.version}"
                if stamp not in updated.sent_handoffs:
                    binding = ctx.storage.get("goal-planning:owner-binding:" + key)
                    if not binding:
                        binding = secrets.token_urlsafe(32)
                        ctx.storage.set("goal-planning:owner-binding:" + key, binding)
                        ctx.storage.set("goal-planning:binding:" + binding, key)
                    handoff = export_plan(updated.plan)
                    handoff["binding_id"] = binding
                    handoff["handoff_id"] = f"bound:{binding}:{stamp}"
                    handoff = PlanHandoff.model_validate(handoff).model_dump(
                        mode="json", exclude_none=True
                    )
                    await ctx.send(
                        routing.coach,
                        ChatMessage(
                            timestamp=datetime.now(UTC),
                            msg_id=str(uuid4()),
                            content=[TextContent(text=json.dumps(handoff))],
                        ),
                    )
                    updated.sent_handoffs.append(stamp)
                    ctx.storage.set(key, updated.model_dump(mode="json"))
            if feedback_bound:
                # Detailed private plan/evidence is never returned on the coach transport.
                await ctx.send(
                    sender,
                    build_reply(
                        "Bound feedback processed. The owner can review the draft revision."
                        if feedback.feedback_id
                        in (updated.plan.processed_feedback if updated.plan else [])
                        else "Feedback was rejected; no plan changes applied."
                    ),
                )
            elif frontend_session:
                response = {
                    "schema_version": "session-response-1.0",
                    "session_id": frontend_session,
                    "message": reply,
                }
                await ctx.send(sender, build_reply(json.dumps(response)))
            else:
                await ctx.send(sender, build_reply(reply, updated.model_dump(mode="json")))
        except Exception:
            ctx.logger.error(
                "GoalPlanner adapter failed; retry or inspect configuration (payloads omitted)"
            )
            await ctx.send(
                sender,
                build_reply(
                    "Unable to finish this request. Stored progress is preserved. "
                    "If a downstream send failed, send show plan to retry."
                ),
            )


def create_agent() -> Agent:
    load_dotenv()
    seed = os.getenv("AGENT_SEED", "").strip()
    if not seed:
        raise ValueError("Set a unique persistent AGENT_SEED in .env before starting GoalPlanner")
    routing = Routing(
        coach=os.getenv("AGENT_4_ADDRESS", "").strip(),
        upstream=os.getenv("PATHFINDER_ADDRESS", "").strip(),
        frontend=os.getenv("TRUSTED_FRONTEND_ADDRESS", "").strip(),
        timezone=os.getenv("AGENT_TIMEZONE", "America/Los_Angeles"),
    )
    ZoneInfo(routing.timezone)
    agent = Agent(
        name="GoalPlanner",
        seed=seed,
        port=int(os.getenv("AGENT_PORT", "8001")),
        mailbox=True,
        description="Adaptive, constraint-aware career goals and study scheduling for Ascend.",
        readme_path=str(Path(__file__).with_name("PROFILE.md")),
        publish_agent_details=True,
    )
    chat = Protocol(spec=chat_protocol_spec)

    @chat.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage) -> None:
        await handle_chat(ctx, sender, msg, routing)

    @chat.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, ack: ChatAcknowledgement) -> None:
        pass

    agent.include(chat, publish_manifest=True)
    return agent


def main() -> None:
    create_agent().run()


if __name__ == "__main__":
    main()
