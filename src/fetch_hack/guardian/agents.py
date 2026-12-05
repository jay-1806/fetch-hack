"""Run Guardian and its team as six uagents in one Bureau.

    uv run --locked python -m fetch_hack.guardian.agents

Guardian is the only agent people talk to (through ASI:One, using the Agent
Chat Protocol). It hires the Treasury and four workers by sending them real
agent messages. Every agent has its own seed and address.

Environment variables:
  GUARDIAN_SEED              base seed; each agent derives its own (required with a mailbox)
  GUARDIAN_MAILBOX=1         connect every agent to Agentverse through a mailbox
  AGENTVERSE_API_KEY         with a mailbox, registers all six agents on Agentverse at startup
  GUARDIAN_PORT or PORT      local port for the Bureau (default 8010)
  GUARDIAN_OPEN_ACCESS=1     let every sender run jobs with no limits
  GUARDIAN_DEMO_MODE=1       let anyone run jobs, within per-person limits
  GUARDIAN_ALLOWED_SENDERS   comma-separated addresses that may run jobs without limits
  GUARDIAN_DB                ledger path (default guardian.sqlite3)
  GUARDIAN_OFFLINE_INTEL=1   skip live IP lookups and use built-in sample answers
  ASI1_API_KEY               lets the Investigator and Reporter write with asi1-mini
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from uagents import Agent, Bureau, Context
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    TextContent,
    chat_protocol_spec,
)
from uagents_core.registration import AgentRegistrationPolicy, BatchRegistrationPolicy
from uagents import Protocol

from ..budget import BudgetLedger
from . import cards
from .agentverse import register_team
from .chat import AccessPolicy, GuardianChat
from .keepalive import INTERVAL_SECONDS, keep_awake, keepalive_url
from .intel import IntelClient
from .llm import Llm
from .messages import NOTICE_TYPES, REPLY_TYPES, REQUEST_TYPES, BudgetEvent, GuardianMessage
from .pricing import dollars_to_nanos
from .team import AGENT_NAMES, build_nodes
from .transport import AgentRpc, Node

_TRUTHY = {"1", "true", "yes", "on"}
DEFAULT_SEED = "guardian-local-development-seed"
# Workers only hear from teammates in this process, so their Agentverse mailboxes are almost always
# empty. Checking them every second (the uagents default) wastes a small server's CPU.
WORKER_MAILBOX_POLL_SECONDS = 60.0

log = logging.getLogger(__name__)

AGENT_DESCRIPTIONS = {
    "guardian": "Guardian is the CFO for AI agent teams. Tell it a job and a budget in plain English; it hires "
                "a team of agents, pays them only while they make progress, and refunds what is not spent. "
                "Try: \"Triage today's security alerts, keep it under $40\".",
    "treasury": "Treasury holds the money for Guardian runs: hard caps, stage budgets, per-item caps, a loop "
                "breaker, and free repeat lookups. Workers must ask it before every paid step.",
    "triage_lead": "Triage Lead reads every SIEM alert, drops known noise, and groups the rest into cases.",
    "enricher": "Enricher looks up who owns each outside IP address (live ip-api.com lookups).",
    "investigator": "Investigator gathers evidence on each security case and decides if it is a real threat.",
    "reporter": "Reporter writes a one-minute security report with the actions to take first.",
}


class _NoRegistration(AgentRegistrationPolicy):
    async def register(self, *args: Any, **kwargs: Any) -> None:
        return None


class _NoBatchRegistration(BatchRegistrationPolicy):
    async def register(self) -> None:
        return None

    def add_agent(self, *args: Any) -> None:
        return None


def _is_truthy(value: str | None) -> bool:
    return bool(value and value.strip().lower() in _TRUTHY)


def _extract_text(msg: ChatMessage) -> str:
    return " ".join(i.text.strip() for i in msg.content if isinstance(i, TextContent) and i.text.strip()).strip()


def _strip_self_mention(text: str, address: str) -> str:
    parts = text.split(None, 1)
    if len(parts) == 2 and parts[0].lstrip("@") == address:
        return parts[1]
    return text


def to_chat_message(reply: cards.Reply) -> ChatMessage:
    content: list[Any] = [TextContent(type="text", text=reply.text)]
    if reply.card is not None:
        content.append(cards.card_metadata(reply.card))
    return ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(), content=content)


def _wire_messages(agent: Agent, rpc: AgentRpc, node: Node | None, contexts: dict[str, Context],
                   role: str, on_notice: Any = None) -> None:
    """Route Guardian messages: replies wake up waiting requests, requests run the node."""

    def on_reply(model: type[GuardianMessage]) -> None:
        @agent.on_message(model)
        async def _reply(ctx: Context, sender: str, msg: GuardianMessage) -> None:
            if not rpc.resolve(msg):
                ctx.logger.debug("Late or unknown reply %s", msg.request_id)

    def on_request(model: type[GuardianMessage]) -> None:
        @agent.on_message(model)
        async def _request(ctx: Context, sender: str, msg: GuardianMessage) -> None:
            contexts.setdefault(role, ctx)

            async def work() -> None:
                assert node is not None
                reply = await node.handle(msg, rpc.bind(ctx))
                if reply is not None:
                    await ctx.send(sender, reply)
            # Run in the background so this agent can keep receiving replies it is waiting on.
            asyncio.create_task(work())

    def on_note(model: type[GuardianMessage]) -> None:
        @agent.on_message(model)
        async def _notice(ctx: Context, sender: str, msg: GuardianMessage) -> None:
            if on_notice is not None:
                await on_notice(msg)

    for model in REPLY_TYPES:
        on_reply(model)
    if node is not None:
        for model in REQUEST_TYPES:
            on_request(model)
    for model in NOTICE_TYPES:
        on_note(model)


def build_system(
    *,
    seed: str = DEFAULT_SEED,
    mailbox: bool = False,
    port: int = 8010,
    ledger: BudgetLedger | None = None,
    intel: IntelClient | None = None,
    llm: Llm | None = None,
    policy: AccessPolicy | None = None,
) -> tuple[Bureau, dict[str, Agent], GuardianChat]:
    """Create the Bureau with Guardian, Treasury, and the four workers."""
    if mailbox and seed == DEFAULT_SEED:
        raise ValueError("Set GUARDIAN_SEED to a private value before using a mailbox.")
    registration: dict[str, Any] = {} if mailbox else {"registration_policy": _NoRegistration()}

    agents = {
        role: Agent(
            name=f"guardian_{role}" if role != "guardian" else "guardian",
            seed=f"{seed}/{role}",
            mailbox=mailbox,
            publish_agent_details=mailbox,
            description=AGENT_DESCRIPTIONS[role],
            **registration,
        )
        for role in AGENT_NAMES
    }
    for role, agent in agents.items():
        if role != "guardian" and agent.mailbox_client is not None:
            agent.mailbox_client._poll_interval = WORKER_MAILBOX_POLL_SECONDS
    addresses = {role: agent.address for role, agent in agents.items()}
    rpcs = {role: AgentRpc(addresses) for role in agents}
    contexts: dict[str, Context] = {}

    for role, agent in agents.items():
        @agent.on_event("startup")
        async def _remember(ctx: Context, role: str = role) -> None:
            contexts[role] = ctx

    async def treasury_notify(event: BudgetEvent) -> None:
        ctx = contexts.get("treasury")
        if ctx is not None:
            await ctx.send(addresses["guardian"], event)

    nodes = build_nodes(ledger or BudgetLedger(Path("guardian.sqlite3")), intel=intel, llm=llm,
                        notify=treasury_notify)
    for role, node in nodes.items():
        _wire_messages(agents[role], rpcs[role], node, contexts, role)

    guardian = agents["guardian"]
    chat = GuardianChat(lambda: rpcs["guardian"].bind(contexts["guardian"]), policy=policy)
    _wire_messages(guardian, rpcs["guardian"], None, contexts, "guardian", on_notice=chat.on_budget_event)

    protocol = Protocol(spec=chat_protocol_spec)

    @protocol.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage) -> None:
        contexts.setdefault("guardian", ctx)
        await ctx.send(sender, ChatAcknowledgement(timestamp=datetime.now(timezone.utc),
                                                   acknowledged_msg_id=msg.msg_id))
        if any(isinstance(item, EndSessionContent) for item in msg.content):
            return
        text = _strip_self_mention(_extract_text(msg), guardian.address)
        if not text:
            return
        received = time.perf_counter()
        log.info("Chat from %s: %r", sender[:16], text[:120])

        async def say(reply: cards.Reply) -> None:
            sent = time.perf_counter()
            await ctx.send(sender, to_chat_message(reply))
            now = time.perf_counter()
            log.info("Reply to %s at +%.1fs (send took %.1fs): %r", sender[:16], now - received, now - sent,
                     reply.text[:60])

        await chat.on_message(sender, text, say)

    @protocol.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement) -> None:
        return None

    guardian.include(protocol, publish_manifest=mailbox)

    bureau_kwargs: dict[str, Any] = {} if mailbox else {"registration_policy": _NoBatchRegistration()}
    bureau = Bureau(agents=list(agents.values()), port=port, **bureau_kwargs)
    return bureau, agents, chat


def policy_from_env() -> AccessPolicy:
    senders = frozenset(os.environ.get("GUARDIAN_ALLOWED_SENDERS", "").replace(",", " ").split())
    demo = _is_truthy(os.environ.get("GUARDIAN_DEMO_MODE"))
    max_budget = os.environ.get("GUARDIAN_DEMO_MAX_BUDGET", "").strip()
    max_runs = os.environ.get("GUARDIAN_DEMO_MAX_RUNS", "").strip()
    return AccessPolicy(
        allowed_senders=senders or None,
        demo_mode=demo,
        demo_max_budget_nanos=dollars_to_nanos(max_budget) if max_budget else dollars_to_nanos("100"),
        demo_max_runs=int(max_runs) if max_runs else 5,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    seed = os.environ.get("GUARDIAN_SEED", "").strip() or DEFAULT_SEED
    mailbox = _is_truthy(os.environ.get("GUARDIAN_MAILBOX"))
    port = int(os.environ.get("GUARDIAN_PORT") or os.environ.get("PORT") or "8010")
    db = Path(os.environ.get("GUARDIAN_DB", "").strip() or "guardian.sqlite3")
    policy = policy_from_env()
    open_access = _is_truthy(os.environ.get("GUARDIAN_OPEN_ACCESS"))
    if mailbox and policy.allowed_senders is None and not policy.demo_mode and not open_access:
        raise SystemExit("With a mailbox, set GUARDIAN_OPEN_ACCESS=1, GUARDIAN_DEMO_MODE=1, "
                         "or GUARDIAN_ALLOWED_SENDERS.")
    if open_access:
        policy = AccessPolicy()
    api_key = os.environ.get("AGENTVERSE_API_KEY", "").strip()

    async def run() -> None:
        bureau, agents, _ = build_system(
            seed=seed, mailbox=mailbox, port=port, ledger=BudgetLedger(db),
            intel=IntelClient(offline=_is_truthy(os.environ.get("GUARDIAN_OFFLINE_INTEL"))),
            llm=Llm.from_api_key(os.environ.get("ASI1_API_KEY")), policy=policy,
        )
        for role, agent in agents.items():
            print(f"{AGENT_NAMES[role]:<13} {agent.address}", flush=True)
        if open_access:
            print("Open access: every sender can run jobs with no limits.", flush=True)
        if mailbox and api_key:
            results = await asyncio.to_thread(register_team, agents, seed, api_key)
            done = sum(results.values())
            print(f"Agentverse registration: {done} of {len(results)} agents registered.", flush=True)
        elif mailbox:
            print("AGENTVERSE_API_KEY is not set: open each agent's Inspector link to connect its mailbox.",
                  flush=True)
        url = keepalive_url()
        if url:
            print(f"Keep-alive: pinging {url} every {INTERVAL_SECONDS // 60} minutes.", flush=True)
            background.add(asyncio.create_task(keep_awake(url)))
        await bureau.run_async()

    background: set[asyncio.Task] = set()

    asyncio.run(run())


if __name__ == "__main__":
    main()
