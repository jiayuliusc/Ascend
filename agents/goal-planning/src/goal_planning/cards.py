"""Agent chat cards; every narration remains useful without card rendering."""

import json
import re
from datetime import UTC, datetime
from uuid import uuid4

from uagents_core.contrib.protocols.chat import ChatMessage, MetadataContent, TextContent


def normalize_incoming(text: str) -> str:
    text = re.sub(r"^@[\w.-]+\s+", "", text.strip())
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, dict):
        if data == {"action": "confirm"}:
            return "confirm plan"
        if data == {"action": "show_plan"}:
            return "show plan"
        if data.get("action") == "submit" and isinstance(data.get("message"), str):
            return data["message"]
    return text


def build_reply(reply: str, state: dict | None = None) -> ChatMessage:
    content = [TextContent(text=reply)]
    plan = (state or {}).get("plan")
    if plan:
        payload = {
            "title": f"{plan['trajectory']['target_role']} — {plan['status']}"[:120],
            "summary_rows": [
                {
                    "label": "Weekly commitment",
                    "value": f"{(plan['constraints']['weekly_minutes'] or 0) / 60:g} hours",
                },
                {"label": "Revision", "value": str(plan["version"])},
                {
                    "label": "Progress",
                    "value": f"{sum(t['status'] in ('completed', 'skipped') for t in plan['tasks'])}/{len(plan['tasks'])}",
                },
            ],
        }
        if plan["status"] == "draft":
            payload["ctas"] = [
                {"label": "Confirm plan", "selection": {"action": "confirm"}, "primary": True}
            ]
        payload["summary_rows"].extend(
            {"label": m["id"], "value": m["title"][:400]} for m in plan["milestones"][:6]
        )
        dumped = json.dumps(payload)
        if len(dumped.encode()) < 65536:
            content.append(
                MetadataContent(
                    metadata={
                        "card_protocol_version": "1",
                        "card_kind": "detail",
                        "card_payload": dumped,
                        "requires_card_interaction": "true"
                        if plan["status"] == "draft"
                        else "false",
                    }
                )
            )
    return ChatMessage(timestamp=datetime.now(UTC), msg_id=str(uuid4()), content=content)
