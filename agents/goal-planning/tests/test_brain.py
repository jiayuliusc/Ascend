import json
from datetime import date

import httpx
import pytest
from langchain_core.messages import AIMessage

from goal_planning.brain import answer, make_tools
from goal_planning.schemas import SessionState
from goal_planning.service import PlanningService, export_plan

TODAY = date(2026, 11, 30)


def test_tools_exposed_and_invalid_mutation_rejected(plan):
    svc = PlanningService(
        SessionState(plan=plan, trajectory=plan.trajectory, constraints=plan.constraints), TODAY
    )
    tools = {t.name: t for t in make_tools(svc)}
    assert len(tools) == 13
    assert all(t.description for t in tools.values())
    before = svc.state.model_dump()
    result = json.loads(
        tools["decompose_goals"].invoke(
            {"task_proposals": [{"id": plan.tasks[0].id, "estimated_minutes": -5}]}
        )
    )
    assert "error" in result
    assert svc.state.model_dump() == before
    result = json.loads(tools["confirm_plan"].invoke({}))
    assert "error" in result  # model cannot confirm on its own


@pytest.mark.asyncio
async def test_offline_command_flow_and_version(payload):
    reply, state = await answer(json.dumps(payload), today=TODAY)
    assert "study hours" in reply
    _, state = await answer("availability 6 3", state, TODAY)
    assert state["plan"]["status"] == "draft" and state["plan"]["version"] == 0
    _, state = await answer("confirm plan", state, TODAY)
    assert state["plan"]["status"] == "confirmed" and state["plan"]["version"] == 1
    _, same = await answer("confirm plan", state, TODAY)
    assert same["plan"]["version"] == 1
    _, state = await answer("replan 4 2", state, TODAY)
    assert state["plan"]["status"] == "draft" and state["plan"]["version"] == 1
    _, state = await answer("confirm plan", state, TODAY)
    assert state["plan"]["version"] == 2
    assert len(state["plan"]["revisions"]) == 2
    assert (
        export_plan(SessionState.model_validate(state).plan)["schema_version"] == "goal-handoff-1.0"
    )


@pytest.mark.asyncio
async def test_timeout_rolls_back_all_tool_changes(plan):
    state = SessionState(plan=plan, trajectory=plan.trajectory, constraints=plan.constraints)

    async def fake(service, messages):
        service.execute("collect_constraints", patch={"weekly_minutes": 120})
        raise httpx.ReadTimeout("private upstream text must not leak")

    reply, new = await answer("Make this less intense", state, TODAY, runner=fake)
    assert new == state.model_dump(mode="json")
    assert "preserved" in reply and "private upstream" not in reply


@pytest.mark.asyncio
async def test_actual_langchain_tool_loop_with_mock_model(plan, monkeypatch):
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    class ToolModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    model = ToolModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-1",
                        "name": "collect_constraints",
                        "args": {"patch": {"weekly_minutes": 300}},
                    }
                ],
            ),
            AIMessage(
                content="", tool_calls=[{"id": "call-2", "name": "validate_schedule", "args": {}}]
            ),
            AIMessage(content="Updated the draft for midterms."),
        ]
    )
    state = SessionState(plan=plan, trajectory=plan.trajectory, constraints=plan.constraints)

    async def runner(service, messages):
        return await create_agent(model, tools=make_tools(service)).ainvoke({"messages": messages})

    reply, new = await answer("Midterms: five hours next week please", state, TODAY, runner=runner)
    assert new["plan"]["constraints"]["weekly_minutes"] == 300
    assert new["plan"]["status"] == "draft"
    assert "Updated" in reply


@pytest.mark.asyncio
async def test_missing_key_natural_help_without_network(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    reply, state = await answer("Make this less intense", today=TODAY)
    assert "OPENROUTER_API_KEY" in reply
    assert state["plan"] is None


def test_scenarios_and_explanations_do_not_mutate(plan):
    svc = PlanningService(SessionState(plan=plan, constraints=plan.constraints), TODAY)
    before = svc.state.model_dump()
    result = svc.execute(
        "compare_scenarios", scenarios=[{"weekly_minutes": 360}, {"weekly_minutes": 720}]
    )
    assert len(result["scenarios"]) == 2
    explanation = svc.execute("explain_task", task_id=plan.tasks[0].id)
    assert len(explanation["trace"]) == 6
    assert explanation["trace"][0] == plan.objective_id
    assert svc.state.model_dump() == before


def test_confirm_infeasible_plan_rejected(plan):
    svc = PlanningService(
        SessionState(plan=plan, constraints=plan.constraints), TODAY, allow_confirm=True
    )
    assert "error" not in svc.execute("collect_constraints", patch={"weekly_minutes": 0})
    assert "error" in svc.execute("confirm_plan")
    assert svc.state.plan.version == 0


def test_llm_client_timeout_and_retries(monkeypatch, plan):
    import langchain.agents
    import langchain_openai

    from goal_planning.brain import build_agent

    captured = {}

    def fake_llm(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("OPENROUTER_API_KEY", "mock-only")
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", fake_llm)
    monkeypatch.setattr(langchain.agents, "create_agent", lambda *a, **k: None)
    build_agent(PlanningService(SessionState(plan=plan), TODAY), None)
    assert captured["timeout"] == 10 and captured["max_retries"] == 0
    assert captured["base_url"] == "https://openrouter.ai/api/v1"
    assert captured["model"] == "openai/gpt-5.2"


def test_elapsed_time_requires_review_before_confirm(plan):
    svc = PlanningService(
        SessionState(plan=plan, constraints=plan.constraints),
        TODAY,
        allow_confirm=True,
        now_minute=700,
    )
    result = svc.execute("confirm_plan")
    assert "summary" in result
    assert svc.state.plan.status == "draft" and svc.state.plan.version == 0
    assert all(s.start >= 700 for s in svc.state.plan.sessions if s.date == TODAY)


def test_multistep_tool_failure_is_atomic(trajectory, constraints):
    svc = PlanningService(SessionState(trajectory=trajectory, constraints=constraints), TODAY)
    before = svc.state.model_dump()
    result = svc.execute(
        "decompose_goals", task_proposals=[{"id": "nonexistent", "estimated_minutes": -5}]
    )
    assert "error" in result
    assert svc.state.model_dump() == before
