"""Offline local CLI or OpenRouter conversation when a key is configured."""

import argparse
import asyncio
import json
from pathlib import Path

from dotenv import load_dotenv

from .brain import answer


async def run(args):
    load_dotenv()
    state = {}
    if args.trajectory:
        reply, state = await answer(args.trajectory.read_text(), state)
        print(reply)
        if not state.get("trajectory"):
            return 1
        if args.constraints:
            reply, state = await answer("constraints " + args.constraints.read_text(), state)
            print(reply)
        reply, state = (
            await answer(f"availability {args.hours} {args.days}", state)
            if not args.constraints
            else await answer("generate plan", state)
        )
        print(reply)
        if not state.get("plan"):
            return 1
        if not args.export:
            next_reply, _ = await answer("next", state)
            print("\nStart here:\n" + next_reply)
    if args.export:
        if not state.get("plan"):
            print("--export requires --trajectory")
            return 1
        args.export.write_text(json.dumps(state["plan"], indent=2) + "\n")
        return 0
    print(
        "GoalPlanner local chat. Type help for commands or quit to exit. State lasts this session."
    )
    while True:
        try:
            text = input("> ")
        except (EOFError, KeyboardInterrupt):
            break
        if text.strip().lower() in ("quit", "exit"):
            break
        reply, state = await answer(text, state)
        print(reply)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Ascend GoalPlanner demo")
    parser.add_argument("--trajectory", type=Path)
    parser.add_argument("--constraints", type=Path)
    parser.add_argument("--hours", type=str, default="6")
    parser.add_argument("--days", type=int, default=3)
    parser.add_argument("--export", type=Path)
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
