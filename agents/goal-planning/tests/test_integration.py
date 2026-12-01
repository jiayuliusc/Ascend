import json
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, TextContent

from goal_planning.agent import Routing, handle_chat
from goal_planning.cards import build_reply, normalize_incoming


class Storage:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value


class Context:
    def __init__(self):
        self.storage = Storage()
        self.sent = []
        self.logger = type("Log", (), {"error": lambda self, *args: None})()

    async def send(self, sender, msg):
        self.sent.append((sender, msg))


def message(text, mid=None):
    return ChatMessage(
        timestamp=datetime.now(UTC), msg_id=mid or str(uuid4()), content=[TextContent(text=text)]
    )


@pytest.mark.asyncio
async def test_upstream_prefix_is_stateless(actual_payload):
    ctx = Context()
    await handle_chat(
        ctx,
        "pathfinder",
        message("Trajectory for goal planning: " + json.dumps(actual_payload)),
        Routing(upstream="pathfinder"),
    )
    assert isinstance(ctx.sent[0][1], ChatAcknowledgement)
    assert ctx.storage.data == {}
    assert "validated" in ctx.sent[-1][1].text()


@pytest.mark.asyncio
async def test_direct_users_and_duplicate_messages(payload):
    ctx = Context()
    for user in ("student-a", "student-b"):
        await handle_chat(ctx, user, message(json.dumps(payload)), Routing())
    msg = message("availability 6 3", "00000000-0000-4000-8000-000000000001")
    await handle_chat(ctx, "student-a", msg, Routing())
    first = json.loads(json.dumps(ctx.storage.data))
    await handle_chat(ctx, "student-a", msg, Routing())
    assert ctx.storage.data == first
    assert ctx.storage.get("goal-planning:user:student-a")["plan"] is not None
    assert ctx.storage.get("goal-planning:user:student-b")["plan"] is None
    # Same self-declared profile_id never merges owners.
    assert (
        ctx.storage.get("goal-planning:user:student-a")["trajectory"]["profile_id"]
        == payload["profile_id"]
    )


@pytest.mark.asyncio
async def test_frontend_binding_and_forgery(payload):
    ctx = Context()
    envelope = {
        "schema_version": "session-envelope-1.0",
        "session_id": "opaque-student-session-1",
        "message": json.dumps(payload),
    }
    await handle_chat(ctx, "attacker", message(json.dumps(envelope)), Routing(frontend="trusted"))
    assert ctx.storage.data == {}
    for session in ("opaque-student-session-1", "opaque-student-session-2"):
        envelope["session_id"] = session
        await handle_chat(
            ctx, "trusted", message(json.dumps(envelope)), Routing(frontend="trusted")
        )
    assert len([k for k in ctx.storage.data if k.startswith("goal-planning:frontend:")]) == 2
    assert "session-response-1.0" in ctx.sent[-1][1].text()


@pytest.mark.asyncio
async def test_bound_coach_feedback_and_replay(payload):
    ctx = Context()
    routing = Routing(coach="coach")
    for text in (json.dumps(payload), "availability 6 3", "confirm plan"):
        await handle_chat(ctx, "student-a", message(text), routing)
    handoffs = [
        msg for sender, msg in ctx.sent if sender == "coach" and isinstance(msg, ChatMessage)
    ]
    assert len(handoffs) == 1
    envelope = json.loads(handoffs[0].text())
    assert envelope["plan"]["status"] == "confirmed"
    task = next(t for t in envelope["plan"]["tasks"] if not t["prerequisites"])
    feedback = {
        "schema_version": "study-feedback-envelope-1.0",
        "binding_id": envelope["binding_id"],
        "feedback": {
            "feedback_id": "coach-event-1",
            "plan_id": envelope["plan"]["id"],
            "plan_version": 1,
            "observed_on": datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat(),
            "updates": [
                {"task_id": task["id"], "status": "missed", "reason": "scheduling_conflict"}
            ],
        },
    }
    before = json.loads(json.dumps(ctx.storage.data))
    await handle_chat(ctx, "attacker", message(json.dumps(feedback)), routing)
    assert ctx.storage.data == before
    await handle_chat(ctx, "coach", message(json.dumps(feedback)), routing)
    state = ctx.storage.get("goal-planning:user:student-a")
    assert state["plan"]["missed_count"] == 1
    assert state["plan"]["status"] == "draft"
    await handle_chat(ctx, "coach", message(json.dumps(feedback)), routing)
    assert ctx.storage.get("goal-planning:user:student-a")["plan"]["missed_count"] == 1
    assert "gp_" not in ctx.sent[-1][1].text()  # no private plan returned to coach


@pytest.mark.asyncio
async def test_reset_revokes_feedback_binding(payload):
    ctx = Context()
    routing = Routing(coach="coach")
    for text in (json.dumps(payload), "availability 6 3", "confirm plan"):
        await handle_chat(ctx, "student", message(text), routing)
    key = "goal-planning:user:student"
    binding = ctx.storage.get("goal-planning:owner-binding:" + key)
    assert binding
    await handle_chat(ctx, "student", message("reset"), routing)
    assert ctx.storage.get("goal-planning:binding:" + binding) is None


def test_cards(plan):
    state = {"plan": plan.model_dump(mode="json")}
    msg = build_reply("Review your plan", state)
    assert msg.text() == "Review your plan"
    assert all(isinstance(v, str) for v in msg.content[1].metadata.values())
    assert normalize_incoming('@GoalPlanner {"action":"confirm"}') == "confirm plan"
    assert normalize_incoming('{"schema_version":"2.0"}') == '{"schema_version":"2.0"}'


@pytest.mark.asyncio
async def test_uagent_initialization_without_network(monkeypatch):
    from goal_planning.agent import create_agent

    monkeypatch.setenv("AGENT_SEED", "test-only-never-use-as-a-real-identity")
    agent = create_agent()
    assert agent.name == "GoalPlanner"
    assert agent.address.startswith("agent1")


@pytest.mark.asyncio
async def test_same_sample_trajectory_handoffs_cannot_collide_across_users(payload):
    ctx = Context()
    routing = Routing(coach="coach")
    for student in ("student-a", "student-b"):
        for text in (json.dumps(payload), "availability 6 3", "confirm plan"):
            await handle_chat(ctx, student, message(text), routing)
    payloads = [
        json.loads(m.text())
        for sender, m in ctx.sent
        if sender == "coach" and isinstance(m, ChatMessage)
    ]
    assert len(payloads) == 2
    assert payloads[0]["handoff_id"] != payloads[1]["handoff_id"]
    assert payloads[0]["binding_id"] != payloads[1]["binding_id"]
