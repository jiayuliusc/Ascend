"""Chat brain (commands + mocked LLM tool loop) and the uAgent adapter with an in-memory context."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
from conftest import ML_SPLIT

from study_coach.agent import BINDING, USER, USERS, handle_chat, send_reminders
from study_coach.brain import Clock, answer, llm_config
from study_coach.schemas import CoachState

WED_NIGHT = Clock(today=date(2026, 12, 2), now=1_000_000.0, minute=22 * 60)


@pytest.fixture()
def loaded(handoff):
    import asyncio

    return asyncio.run(answer(json.dumps(handoff), CoachState(), WED_NIGHT)).state


async def test_paste_plan_then_commands(handoff):
    t = await answer(json.dumps(handoff), CoachState(), WED_NIGHT)
    assert "Tracking plan" in t.reply and t.state.plan.version == 2
    t = await answer("log 40 on split: saved split.json", t.state, WED_NIGHT)
    assert "Logged **40 min**" in t.reply and len(t.events) == 1 and "{" not in t.reply
    assert t.events[0]["updates"][0]["task_id"] == ML_SPLIT
    t = await answer("review", t.state, WED_NIGHT)
    assert "**Slipping:**" in t.reply and "**Next:**" in t.reply


async def test_errors_leave_state_unchanged(loaded):
    t = await answer("done 1: short", loaded, WED_NIGHT)
    assert t.reply.startswith("Couldn't do that") and t.state.records == loaded.records
    t = await answer("log 30 on nonexistent thing", loaded, WED_NIGHT)
    assert "No task matches" in t.reply and not t.state.records


async def test_unknown_text_without_llm(loaded, monkeypatch):
    for k in ("OPENROUTER_API_KEY", "ASI_ONE_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    t = await answer("how is my week going?", loaded, WED_NIGHT)
    assert "no LLM key" in t.reply


def test_provider_selection(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "ASI_ONE_API_KEY", "LLM_PROVIDER", "OPENROUTER_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert llm_config() is None
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert llm_config() == ("https://openrouter.ai/api/v1", "k", "openrouter/auto")
    monkeypatch.setenv("ASI_ONE_API_KEY", "a")
    assert llm_config()[0] == "https://api.asi1.ai/v1"  # ASI:One preferred when both are set
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    assert llm_config()[0] == "https://openrouter.ai/api/v1"


class FakeLLM:
    """Scripted OpenAI-compatible client: first asks for tools, then answers."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            msg = SimpleNamespace(content=step, tool_calls=None)
        else:
            calls = [
                SimpleNamespace(
                    id=f"c{i}",
                    function=SimpleNamespace(name=n, arguments=json.dumps(a)),
                    model_dump=lambda n=n, a=a, i=i: {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}},
                )
                for i, (n, a) in enumerate(step)
            ]
            msg = SimpleNamespace(content="", tool_calls=calls)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


async def test_llm_uses_tools_and_numbers_come_from_code(loaded):
    llm = FakeLLM([[("log_study", {"minutes": 40, "task": "train/test split", "notes": "saved ids"})], "Nice work, logged 40 minutes."])
    t = await answer("I studied 40 minutes on the train/test split", loaded, WED_NIGHT, client=llm, model="m")
    assert t.reply == "Nice work, logged 40 minutes."
    assert t.state.records[0].minutes == 40 and t.state.records[0].task_id == ML_SPLIT and len(t.events) == 1
    tool_msg = llm.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "Logged **40 min**" in tool_msg["content"]
    assert {f["function"]["name"] for f in llm.calls[0]["tools"]} >= {"log_study", "move_task", "complete_task"}


async def test_llm_failure_rolls_back(loaded):
    llm = FakeLLM([[("log_study", {"minutes": 40, "task": "split"})], TimeoutError()])
    t = await answer("I studied 40 minutes on the split", loaded, WED_NIGHT, client=llm, model="m")
    assert "nothing was changed" in t.reply and t.state.records == [] and t.events == []


async def test_llm_tool_errors_are_reported_not_raised(loaded):
    llm = FakeLLM([[("complete_task", {"task": "split", "evidence": "x"})], "Tell me what you produced."])
    t = await answer("I finished the split", loaded, WED_NIGHT, client=llm, model="m")
    assert "Couldn't do that" in llm.calls[1]["messages"][-1]["content"]
    assert t.events == []


# ----------------------------------------------------------------------------- agent adapter


class Ctx:
    def __init__(self):
        self.data, self.sent = {}, []
        self.storage = SimpleNamespace(get=self.data.get, set=self.data.__setitem__)
        self.logger = SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None)

    async def send(self, to, msg):
        self.sent.append((to, msg))


def chat(text, mid="1"):
    from datetime import UTC, datetime
    from uuid import NAMESPACE_URL, uuid5

    from uagents_core.contrib.protocols.chat import ChatMessage, TextContent

    # Readable test ids ("1", "x") mapped to stable version-4-shaped UUIDs, as the protocol requires.
    raw = bytearray(uuid5(NAMESPACE_URL, mid).bytes)
    raw[6] = (raw[6] & 0x0F) | 0x40
    from uuid import UUID

    uid = UUID(bytes=bytes(raw))
    return ChatMessage(timestamp=datetime.now(UTC), msg_id=uid, content=[TextContent(text=text)])


def texts(ctx, to):
    from uagents_core.contrib.protocols.chat import ChatMessage, TextContent

    return [c.text for t, m in ctx.sent if t == to and isinstance(m, ChatMessage) for c in m.content if isinstance(c, TextContent)]


async def fixed_responder(text, state, clock):
    return await answer(text, state, WED_NIGHT)


async def test_student_chat_persists_state_and_returns_feedback_to_paste(handoff):
    ctx = Ctx()
    student = "agent1qstudent"
    await handle_chat(ctx, student, chat(json.dumps(handoff), "1"), "", "America/Los_Angeles", fixed_responder)
    await handle_chat(ctx, student, chat("log 30 on split", "2"), "", "America/Los_Angeles", fixed_responder)
    replies = texts(ctx, student)
    assert "Tracking plan" in replies[0]
    assert "1 progress update saved for GoalPlanner" in replies[1] and "{" not in replies[1]
    await handle_chat(ctx, student, chat("goalplanner update", "3"), "", "America/Los_Angeles", fixed_responder)
    handover = texts(ctx, student)[-1]
    assert "Send GoalPlanner this message:" in handover and "feedback {" in handover
    assert CoachState.model_validate(ctx.data[USER + student]).outbox == []
    assert CoachState.model_validate(ctx.data[USER + student]).records[0].minutes == 30
    assert ctx.data[USERS] == [student]
    # duplicate delivery of the same message id is ignored
    await handle_chat(ctx, student, chat("log 30 on split", "2"), "", "America/Los_Angeles", fixed_responder)
    assert len(CoachState.model_validate(ctx.data[USER + student]).records) == 1
    await handle_chat(ctx, student, chat("goalplanner update", "4"), "", "America/Los_Angeles", fixed_responder)
    assert "Nothing new for GoalPlanner" in texts(ctx, student)[-1]


async def test_goalplanner_handoff_is_stored_and_never_answered_with_text(handoff):
    ctx = Ctx()
    gp = "agent1qgoalplanner"
    handoff["binding_id"] = "b" * 40
    await handle_chat(ctx, gp, chat(json.dumps(handoff)), gp, "America/Los_Angeles", fixed_responder)
    assert CoachState.model_validate(ctx.data[BINDING + "b" * 40]).plan.version == 2
    assert texts(ctx, gp) == []  # only the ChatAcknowledgement: no reply loop
    await handle_chat(ctx, gp, chat("StudyCoach must use a bound feedback envelope.", "x"), gp, "America/Los_Angeles", fixed_responder)
    assert texts(ctx, gp) == []


async def test_bound_state_sends_envelopes_to_goalplanner(handoff):
    from goal_planning.schemas import FeedbackEnvelope

    ctx = Ctx()
    gp, student = "agent1qgoalplanner", "agent1qstudent"
    state = (await answer(json.dumps(handoff), CoachState(), WED_NIGHT)).state
    state.binding_id = "b" * 40
    ctx.data[USER + student] = state.model_dump(mode="json")
    await handle_chat(ctx, student, chat("log 30 on split"), gp, "America/Los_Angeles", fixed_responder)
    env = FeedbackEnvelope.model_validate(json.loads(texts(ctx, gp)[0]))
    assert env.binding_id == "b" * 40 and env.feedback.updates[0].completed_minutes == 30
    assert "saved for GoalPlanner" not in texts(ctx, student)[0]


async def test_daily_reminder_only_when_behind(handoff, monkeypatch):
    import study_coach.agent as agent_mod

    ctx = Ctx()
    state = (await answer(json.dumps(handoff), CoachState(), WED_NIGHT)).state
    ctx.data[USER + "s"] = state.model_dump(mode="json")
    ctx.data[USERS] = ["s"]
    monkeypatch.setattr(agent_mod, "clock_for", lambda st, tz: Clock(date(2026, 12, 2), 0, 20 * 60))
    await send_reminders(ctx, "America/Los_Angeles")
    await send_reminders(ctx, "America/Los_Angeles")  # same day: no second reminder
    msgs = texts(ctx, "s")
    assert len(msgs) == 1 and "slipped" in msgs[0]
