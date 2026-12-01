"""Tiny OpenRouter client (OpenAI-compatible chat completions) used for optional AI assists.

Never raises: with no OPENROUTER_API_KEY, or on any error or timeout, it returns None and callers fall back to
the deterministic rules. The key is read from the environment only and never logged.
"""

from __future__ import annotations

import json
import os
import re

import httpx

BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-5.2"

# House style for anything a student reads.
STYLE = ("Write like a friendly person, not a report. Use normal punctuation, but never end a title or heading "
         "with a period for emphasis. No em dashes, avoid 'not just' or 'not only' phrasing, avoid lists of exactly "
         "three, and vary sentence length.")


def enabled() -> bool:
    return bool(os.environ.get("OPENROUTER_API_KEY", "").strip())


def model() -> str:
    return os.environ.get("OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL


def chat_json(system: str, user: str, *, timeout: float = 90.0, max_tokens: int = 8000,
              attempts: int = 2) -> dict | None:
    """Ask for a JSON object. Returns the parsed dict, or None if AI is off or every attempt fails."""
    for _ in range(max(1, attempts)):
        result = _chat_json_once(system, user, timeout=timeout, max_tokens=max_tokens)
        if result is not None:
            return result
    return None


def _chat_json_once(system: str, user: str, *, timeout: float, max_tokens: int) -> dict | None:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return None
    try:
        resp = httpx.post(
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "X-Title": "Ascend"},
            json={"model": model(), "max_tokens": max_tokens, "temperature": 0.2,
                  "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": system + " Reply with one JSON object only."},
                               {"role": "user", "content": user}]},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        choice = resp.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            return None  # cut off mid-answer, so the JSON can't be trusted
        text = choice["message"]["content"] or ""
        match = re.search(r"\{.*\}", text, re.S)  # tolerate code fences or stray prose
        data = json.loads(match.group(0) if match else text)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001  (any failure means "no AI", never a crash)
        return None


def tidy(text: str, title: bool = False) -> str:
    """Enforce the house style on generated text: no em dashes, and no emphasis period on titles."""
    text = re.sub(r"\s*[—–]\s*", ", ", str(text or "")).strip()
    return text[:-1] if title and text.endswith(".") and not text.endswith("..") else text
