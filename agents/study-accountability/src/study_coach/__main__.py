"""Offline local chat with StudyCoach (no Agentverse needed).

    uv run python -m study_coach --plan tests/fixtures/handoff.json
    uv run python -m study_coach --plan tests/fixtures/handoff.json --today 2026-12-02 --time 22:00

Commands work without keys. With OPENROUTER_API_KEY (or ASI_ONE_API_KEY) in .env,
free-form messages go to the LLM, which can only call StudyCoach tools.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from .brain import Clock, answer, llm_config
from .feedback import compact
from .schemas import CoachState


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Chat with StudyCoach locally")
    ap.add_argument("--plan", help="GoalPlanner handoff/plan JSON file to load first")
    ap.add_argument("--today", help="pretend today is YYYY-MM-DD (demo/testing)")
    ap.add_argument("--time", default=None, help="pretend local time HH:MM")
    ap.add_argument("--once", help="send one message, print the reply and exit")
    args = ap.parse_args()

    def clock() -> Clock:
        t = time.localtime()
        minute = t.tm_hour * 60 + t.tm_min
        if args.time:
            h, m = args.time.split(":")
            minute = int(h) * 60 + int(m)
        return Clock(today=date.fromisoformat(args.today) if args.today else date.today(), now=time.time(), minute=minute)

    state = CoachState()
    cfg = llm_config()
    print(f"StudyCoach local chat. LLM: {cfg[2] + ' @ ' + cfg[0] if cfg else 'off (commands only)'}. Type 'help' or 'quit'.")

    async def say(text: str) -> None:
        nonlocal state
        turn = await answer(text, state, clock())
        state = turn.state
        print(turn.reply)
        if turn.events:
            state.outbox = compact([*state.outbox, *turn.events])[-50:]
            print(f"({len(state.outbox)} GoalPlanner update(s) saved; 'goalplanner update' shows them)")

    async def run() -> None:
        if args.plan:
            await say(Path(args.plan).read_text())
        if args.once:
            await say(args.once)
            return
        while True:
            try:
                text = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if text.lower() in ("quit", "exit"):
                break
            if text:
                await say(text)

    asyncio.run(run())


if __name__ == "__main__":
    main()
