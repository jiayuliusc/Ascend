"""Test-only Ascend server: isolated storage, mutable clock, and no external network."""

from __future__ import annotations

import os
import socket
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BACKEND = ROOT / "backend"
TEMP = Path(tempfile.mkdtemp(prefix="ascend-browser-"))

os.environ.update(
    PYTHON_DOTENV_DISABLED="1",
    PATHWISE_LINKEDIN_MODE="mock",
    ONET_API_KEY="",
    SOCIALFETCH_API_KEY="",
    OPENROUTER_API_KEY="",
    ASI_ONE_API_KEY="",
    ASCEND_DB_PATH=str(TEMP / "ascend.sqlite3"),
    PATHWISE_CACHE_DIR=str(TEMP / "cache"),
)
sys.path.insert(0, str(BACKEND))

import bridge as bridge_module  # noqa: E402
import server as ascend_server  # noqa: E402
from bridge import Bridge  # noqa: E402
from fastapi import Body  # noqa: E402


class Clock:
    def __init__(self):
        self.at = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)

    def __call__(self):
        return self.at


clock = Clock()
original_get_benchmark = bridge_module.get_benchmark


def deterministic_benchmark(role: str, alumni: list[dict]):
    if role.strip().casefold() == "data scientist" and not alumni:
        return (
            {
                "role": role,
                "provider": "O*NET Web Services v2",
                "source": "synthetic occupational benchmark fixture",
                "core_skills": [
                    {"name": "Python", "required_level": 3, "importance": 0.9},
                    {"name": "Statistics", "required_level": 3, "importance": 0.8},
                    {"name": "SQL", "required_level": 2, "importance": 0.7},
                ],
                "technology_skills": [],
                "tasks": ["Analyze synthetic datasets and explain the result."],
                "confidence": 0.8,
                "unavailable_fields": [],
            },
            [],
        )
    return original_get_benchmark(role, alumni)


bridge_module.get_benchmark = deterministic_benchmark
ascend_server.bridge.close()
ascend_server.bridge = Bridge(store_path=TEMP / "ascend.sqlite3", now=clock)
app = ascend_server.app


@app.post("/__test__/clock/advance")
def advance_clock(days: int = Body(0, embed=True), minutes: int = Body(0, embed=True)):
    clock.at += timedelta(days=days, minutes=minutes)
    return {"now": clock.at.isoformat()}


_connect = socket.socket.connect


def loopback_only(sock, address):
    host = address[0] if isinstance(address, tuple) else ""
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise AssertionError(f"unexpected external network call: {address!r}")
    return _connect(sock, address)


socket.socket.connect = loopback_only


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8788, log_level="warning")
