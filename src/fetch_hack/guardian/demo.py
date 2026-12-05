"""Watch a full Guardian conversation in the terminal, no ASI:One needed.

    uv run --locked python -m fetch_hack.guardian.demo
    uv run --locked python -m fetch_hack.guardian.demo --budget 30 --decision skip
    uv run --locked python -m fetch_hack.guardian.demo --interactive

It uses the same Guardian, Treasury, and workers as the real agents, wired
together in one process.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import tempfile
from pathlib import Path

from ..budget import BudgetLedger
from .cards import Reply
from .chat import GuardianChat
from .intel import IntelClient
from .llm import Llm
from .messages import BudgetEvent
from .team import build_local_team

DECISIONS = {"more": "1", "skip": "2", "stop": "3"}


async def run(args: argparse.Namespace) -> None:
    chat: GuardianChat | None = None

    async def notify(event: BudgetEvent) -> None:
        assert chat is not None
        await chat.on_budget_event(event)

    db = Path(tempfile.mkdtemp()) / "guardian-demo.sqlite3"
    transport = build_local_team(BudgetLedger(db), intel=IntelClient(offline=args.offline),
                                 llm=Llm.from_api_key(os.environ.get("ASI1_API_KEY")), notify=notify)
    chat = GuardianChat(lambda: transport)

    async def say(reply: Reply) -> None:
        card = f"   [card: {reply.card.kind}]" if reply.card else ""
        print(f"\nGuardian:{card}\n{reply.text}")

    async def user(text: str) -> None:
        print(f"\nYou: {text}")
        await chat.on_message("demo-user", text, say)

    async def settle() -> str:
        session = chat.sessions["demo-user"]
        await asyncio.sleep(0.05)
        while session.state == "running":
            await asyncio.sleep(0.05)
        return session.state

    if args.interactive:
        print("Talk to Guardian. Try: triage today's security alerts. Ctrl+C to quit.")
        while True:
            text = await asyncio.to_thread(input, "\nYou: ")
            await chat.on_message("demo-user", text, say)
            await asyncio.sleep(0.1)
            await settle()

    budget = f", keep it under ${args.budget}" if args.budget else ""
    await user(f"Hi Guardian, please triage today's security alerts{budget}.")
    await user("Approve")
    while (state := await settle()) == "paused":
        await user(DECISIONS[args.decision])
    task = chat.sessions["demo-user"].task
    if task is not None:
        await task


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a Guardian conversation locally.")
    parser.add_argument("--budget", help="budget cap in dollars (default: Guardian's suggestion)")
    parser.add_argument("--decision", choices=sorted(DECISIONS), default="more",
                        help="what to answer when Guardian pauses stuck cases")
    parser.add_argument("--offline", action="store_true", help="use built-in IP data instead of live lookups")
    parser.add_argument("--interactive", action="store_true", help="type your own messages")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
