"""Read GoalPlanner's plan into StudyCoach's view.

Accepts any of:
* ``goal-handoff-1.0`` (what GoalPlanner forwards to AGENT_4_ADDRESS, or its export)
* a bare ``goal-plan-2.0`` plan dict (what the Ascend backend has in memory)
* either one as a JSON string, optionally inside a ```json fence
"""

from __future__ import annotations

import json
import re

from .schemas import PlanView

HANDOFF = "goal-handoff-1.0"
PLAN = "goal-plan-2.0"


class PlanError(ValueError):
    """The input is not a usable confirmed GoalPlanner plan. Message is user-safe."""


def _load(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise PlanError("Expected a GoalPlanner plan as JSON.")
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise PlanError("No JSON object found.")
    try:
        data = json.loads(text[start:])
    except ValueError as exc:
        raise PlanError("That plan JSON could not be parsed.") from exc
    if not isinstance(data, dict):
        raise PlanError("Expected a JSON object.")
    return data


def parse_plan(raw, require_confirmed: bool = True) -> tuple[PlanView, dict]:
    """Return (view, meta). meta has handoff_id and binding_id when present.

    ``require_confirmed=False`` is for the in-process backend, which also tracks drafts
    (GoalPlanner keeps a plan as a draft while some assignments still need details).
    Handoffs always require a confirmed plan, as GoalPlanner's contract does.
    """
    data = _load(raw)
    meta = {"handoff_id": None, "binding_id": None}
    if data.get("schema_version") == HANDOFF:
        meta["handoff_id"] = data.get("handoff_id")
        meta["binding_id"] = data.get("binding_id")
        data = data.get("plan") or {}
    if data.get("schema_version") != PLAN:
        raise PlanError("This is not a GoalPlanner plan (expected goal-handoff-1.0 or goal-plan-2.0).")
    if meta["handoff_id"] and (data.get("status") != "confirmed" or int(data.get("version") or 0) < 1):
        raise PlanError("Only confirmed GoalPlanner plans can be tracked. Confirm the plan first.")
    if require_confirmed and data.get("status") != "confirmed":
        raise PlanError("Only confirmed GoalPlanner plans can be tracked. Confirm the plan first.")
    constraints = data.get("constraints") or {}
    trajectory = data.get("trajectory") or {}
    try:
        view = PlanView.model_validate(
            {
                "plan_id": data["id"],
                "version": data["version"],
                "status": data["status"],
                "timezone": constraints.get("timezone") or "America/Los_Angeles",
                "target_role": trajectory.get("target_role") or "",
                "weekly_minutes": constraints.get("weekly_minutes") or 0,
                "performance": data.get("performance", 1.0),
                "sustainable_percent": data.get("sustainable_percent", 100),
                "tasks": data.get("tasks") or [],
                # history holds reported/elapsed sessions; sessions holds what is still ahead.
                "sessions": [*(data.get("history") or []), *(data.get("sessions") or [])],
                "processed_feedback": data.get("processed_feedback") or [],
            }
        )
    except (KeyError, ValueError) as exc:
        raise PlanError("The plan is missing required fields.") from exc
    # A session can appear in both lists while GoalPlanner moves it; keep the reported copy.
    seen: dict[str, int] = {}
    deduped = []
    for s in view.sessions:
        if s.id in seen:
            if not s.open:
                deduped[seen[s.id]] = s
            continue
        seen[s.id] = len(deduped)
        deduped.append(s)
    view.sessions = sorted(deduped, key=lambda s: (s.date, s.start))
    return view, meta
