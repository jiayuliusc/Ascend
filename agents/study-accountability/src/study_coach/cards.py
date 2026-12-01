"""Chat Protocol replies. Text always stands alone; ASI:One may also render a detail card."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from uuid import uuid4

from uagents_core.contrib.protocols.chat import ChatMessage, MetadataContent, TextContent


def normalize_incoming(text: str) -> str:
    text = re.sub(r"^@[\w.-]+\s+", "", (text or "").strip())
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, dict) and data.get("action") == "submit" and isinstance(data.get("message"), str):
        return data["message"]
    if data == {"action": "review"}:
        return "review"
    if data == {"action": "move"}:
        return "move"
    return text


def build_reply(text: str, progress: dict | None = None) -> ChatMessage:
    content = [TextContent(text=text)]
    if progress:
        i = progress.get("insights") or {}
        rows = [
            {"label": "This week", "value": f"{progress['weeklyHours']} h"},
            {"label": "Streak", "value": f"{progress['streak']} day(s)"},
        ]
        if i.get("adherence") is not None:
            rows.append({"label": "Planned sessions done", "value": f"{i['adherence']}%"})
        if i.get("productivity") is not None:
            rows.append({"label": "Focus", "value": f"{i['productivity']}%"})
        if i.get("next"):
            n = i["next"]
            rows.append({"label": "Next", "value": f"{n['task']} · {n['date']} {n['time']}"[:400]})
        payload = {"title": "StudyCoach", "summary_rows": rows, "body": progress["nudge"]["text"]}
        if progress["nudge"].get("canDefer"):
            payload["ctas"] = [
                {"label": "Move it", "selection": {"action": "move"}, "primary": True},
                {"label": "Weekly review", "selection": {"action": "review"}},
            ]
        content.append(
            MetadataContent(
                metadata={
                    "card_protocol_version": "1",
                    "card_kind": "detail",
                    "card_payload": json.dumps(payload),
                    "requires_card_interaction": "false",
                }
            )
        )
    return ChatMessage(timestamp=datetime.now(UTC), msg_id=str(uuid4()), content=content)
