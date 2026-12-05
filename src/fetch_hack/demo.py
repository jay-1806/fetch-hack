from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from .budget import BudgetLedger
from .chat import ChatHandler
from .metered import MeteredService, create_asi1_client

SENDER = "local-demo"
SESSION_ID = "local-demo-session"



class DemoError(RuntimeError):
    """A demo prerequisite or smoke check failed."""


async def run_demo() -> None:
    api_key = os.environ.get("ASI1_API_KEY", "").strip()
    if not api_key:
        raise DemoError("Set ASI1_API_KEY to run the live ASI:One demo.")
    print("Fetch Hack demo with real ASI:One calls through the local chat handler.", flush=True)

    with tempfile.TemporaryDirectory() as directory:
        ledger = BudgetLedger(Path(directory) / "demo.sqlite3")
        async with create_asi1_client(api_key) as client:
            handler = ChatHandler(MeteredService(ledger, client))

            async def send(command: str, expected: str) -> str:
                print(f"> {command}", flush=True)
                try:
                    reply = await handler.handle_command(SENDER, SESSION_ID, str(uuid4()), command)
                except Exception as exc:
                    raise DemoError(f"Command failed ({type(exc).__name__}).") from None
                print(reply.replace(api_key, "[REDACTED]"), end="\n\n", flush=True)
                if expected not in reply:
                    raise DemoError(f"Expected {expected!r} after {command!r}.")
                return reply

            await send("select OPS-42", "Selected OPS-42")
            await send("budget 0.01", "limit $0.01")
            await send("work", "Budget Review rejected")
            await send("plan verified", "Budget Review rejected")
            await send("approve 0.05", " — succeeded.")
            await send("budget 0.20", "limit $0.20")
            stalled = await send("work stall", "Two research attempts")
            resumed = await send(
                "plan focused Use the fixture retry contract and retain delivery review",
                " — succeeded.",
            )
            if stalled.split(" — ", 1)[0] != resumed.split(" — ", 1)[0]:
                raise DemoError("The cheaper plan must resume the same Work Run.")
            for _ in range(2):
                await send("work", " — succeeded.")
            await send("recommend", "No historical Budget Recommendation")
            await send("work", " — succeeded.")
            await send("recommend", "median of 5 succeeded")
            await send("status", "reserved $0.00")


def main() -> int:
    try:
        asyncio.run(run_demo())
    except DemoError as exc:
        print(f"Demo aborted: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Demo aborted by user.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
