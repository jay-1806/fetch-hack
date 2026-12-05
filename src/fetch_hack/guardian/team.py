"""Build Guardian's team of agent nodes (Treasury + the four workers)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from ..budget import BudgetLedger
from .intel import IntelClient
from .llm import Llm
from .messages import BudgetEvent, GuardianMessage
from .transport import LocalTransport, Node, Transport
from .treasury import Treasury
from .workers import Enricher, Investigator, Reporter, TriageLead

AGENT_NAMES = {
    "guardian": "Guardian",
    "treasury": "Treasury",
    "triage_lead": "Triage Lead",
    "enricher": "Enricher",
    "investigator": "Investigator",
    "reporter": "Reporter",
}


class TreasuryNode:
    def __init__(self, treasury: Treasury) -> None:
        self.treasury = treasury

    async def handle(self, msg: GuardianMessage, transport: Transport) -> GuardianMessage | None:
        return await self.treasury.handle(msg)


def build_nodes(ledger: BudgetLedger, *, intel: IntelClient | None = None, llm: Llm | None = None,
                notify: Callable[[BudgetEvent], Awaitable[None]] | None = None) -> dict[str, Node]:
    return {
        "treasury": TreasuryNode(Treasury(ledger, notify)),
        "triage_lead": TriageLead(),
        "enricher": Enricher(intel),
        "investigator": Investigator(llm),
        "reporter": Reporter(llm),
    }


def build_local_team(ledger: BudgetLedger, *, intel: IntelClient | None = None, llm: Llm | None = None,
                     notify: Callable[[BudgetEvent], Awaitable[None]] | None = None) -> LocalTransport:
    return LocalTransport(build_nodes(ledger, intel=intel, llm=llm, notify=notify))
