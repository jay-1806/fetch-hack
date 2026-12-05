"""Guardian's conversation with the user in ASI:One.

People talk to Guardian in plain English ("triage today's security alerts,
keep it under $30"). Guardian answers with a plan and a budget, runs the team
when the user approves, posts progress while it works, asks when something
needs a decision, and ends with a report and a final bill.

Card clicks arrive either as JSON (when the user @mentions Guardian directly)
or as a sentence written by the ASI:One planner. Numbered replies ("1", "2",
"3") work everywhere as a fallback.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from . import cards
from .engine import Decision, RunEngine, RunOutcome, Say
from .messages import BudgetEvent
from .playbooks import PLAYBOOKS, Quote, quote_security_triage
from .pricing import PRICING_LABEL, dollars_to_nanos, usd
from .transport import Transport

Action = Literal["pick", "budget", "approve", "cancel", "more", "skip", "stop", "status", "help",
                 "whoami", "bill", "unknown"]

_MONEY = re.compile(r"\$\s*(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s*(?:dollars|usd|bucks)\b", re.I)
_WORDS = {
    "stop": ("stop", "refund", "halt", "abort the run", "kill", "end the run"),
    "skip": ("skip", "flag", "for a human", "analyst"),
    "more": ("give", "more", "top up", "top-up", "retry", "deeper", "keep going", "continue"),
    "cancel": ("cancel", "never mind", "nevermind", "don't", "do not", "no thanks"),
    "approve": ("approve", "approved", "yes", "start", "go ahead", "confirm", "run it", "do it", "sounds good",
                "proceed", "let's go", "lets go", "okay", "ok", "sure", "hire"),
    "status": ("status", "progress", "how is it going", "how's it going", "update", "where are we"),
    "bill": ("bill", "report", "receipt", "invoice", "summary"),
    "help": ("help", "hello", "hi", "hey", "what can you do", "who are you", "start over"),
}
# Said together with a job, these skip the plan card and start right away (one less ASI:One round trip).
_GO = ("and start", "start now", "start right away", "start it", "go ahead", "run it", "run now", "right away",
       "approve", "approved", "pre-approve", "pre-approved", "no need to ask", "just do it", "do it now")
_SECURITY = ("security", "alert", "siem", "soc", "triage", "threat", "intrusion", "ip address", "firewall")


@dataclass(frozen=True, slots=True)
class Intent:
    action: Action
    budget_nanos: int | None = None
    playbook: str | None = None
    go: bool = False


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<![a-z]){re.escape(p)}(?![a-z])", text) for p in phrases)


def parse_intent(text: str, state: str) -> Intent:
    """Understand one user message, given what Guardian is waiting for."""
    raw = text.strip()
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("action"), str):
        action = data["action"]
        if action in ("pick", "approve", "cancel", "more", "skip", "stop"):
            return Intent(action, playbook=data.get("playbook"))

    lower = raw.lower()
    budget = None
    if match := _MONEY.search(lower):
        budget = dollars_to_nanos((match[1] or match[2]).replace(",", ""))
    playbook = "security_triage" if _has(lower, _SECURITY) else None

    if lower in ("1", "2", "3"):
        numbered = {"quoted": {"1": "approve", "2": "cancel"},
                    "paused": {"1": "more", "2": "skip", "3": "stop"},
                    "idle": {"1": "pick"}, "done": {"1": "pick"}}.get(state, {})
        if lower in numbered:
            return Intent(numbered[lower], playbook="security_triage" if lower == "1" else None)
    if lower == "whoami":
        return Intent("whoami")

    if state == "paused":
        for action in ("stop", "skip", "more"):
            if _has(lower, _WORDS[action]):
                return Intent(action)
    if state == "quoted":
        if budget is not None and not _has(lower, _WORDS["approve"]):
            return Intent("budget", budget)
        if _has(lower, _WORDS["cancel"]):
            return Intent("cancel")
        if _has(lower, _WORDS["approve"]):
            return Intent("approve", budget)
    if playbook:
        return Intent("pick", budget, playbook, go=_has(lower, _GO))
    for action in ("status", "bill", "help"):
        if _has(lower, _WORDS[action]):
            return Intent(action)
    if budget is not None and state in ("quoted", "idle", "done"):
        return Intent("budget", budget)
    return Intent("unknown")


@dataclass
class Session:
    state: Literal["idle", "quoted", "running", "paused", "done"] = "idle"
    quote: Quote | None = None
    cap_nanos: int = 0
    run_id: str = ""
    engine: RunEngine | None = None
    task: asyncio.Task[RunOutcome] | None = None
    decision: asyncio.Future[Decision] | None = None
    paused: list[dict[str, Any]] = field(default_factory=list)
    runs_started: int = 0
    outcome: RunOutcome | None = None


@dataclass(frozen=True, slots=True)
class AccessPolicy:
    """Who may spend money, and how much, when Guardian is public."""

    allowed_senders: frozenset[str] | None = None
    demo_mode: bool = False
    demo_max_budget_nanos: int = dollars_to_nanos("100")
    demo_max_runs: int = 5

    def can_run(self, sender: str) -> bool:
        return self.allowed_senders is None or self.demo_mode or sender in self.allowed_senders

    def limited(self, sender: str) -> bool:
        return self.demo_mode and not (self.allowed_senders and sender in self.allowed_senders)


class GuardianChat:
    def __init__(self, transport: Callable[[], Transport], *, policy: AccessPolicy | None = None,
                 more_per_case_nanos: int = dollars_to_nanos("1.00"),
                 quote_fn: Callable[[], Quote] = quote_security_triage) -> None:
        self.transport = transport
        self.policy = policy or AccessPolicy()
        self.more_per_case_nanos = more_per_case_nanos
        self.quote_fn = quote_fn
        self.sessions: dict[str, Session] = {}
        self._engines: dict[str, RunEngine] = {}

    async def on_budget_event(self, event: BudgetEvent) -> None:
        engine = self._engines.get(event.run_id)
        if engine is not None:
            await engine.on_event(event)

    async def on_message(self, sender: str, text: str, say: Say) -> None:
        session = self.sessions.setdefault(sender, Session())
        intent = parse_intent(text, session.state)
        match intent.action:
            case "whoami":
                await say(cards.Reply(f"Your agent address is {sender}."))
            case "help" | "unknown" if session.state in ("idle", "done", "quoted"):
                await say(self._intro(intent.action == "unknown"))
            case "pick":
                if await self._plan(sender, session, intent.budget_nanos, say, quiet=intent.go) and intent.go:
                    await self._start(sender, session, say)
            case "budget":
                if session.state in ("idle", "done"):
                    await self._plan(sender, session, intent.budget_nanos, say)
                elif session.state == "quoted":
                    await self._plan(sender, session, intent.budget_nanos, say, requote=True)
                else:
                    await say(self._busy(session))
            case "approve" if session.state == "quoted":
                if intent.budget_nanos is not None:
                    error = self._check_cap(sender, intent.budget_nanos)
                    if error:
                        await say(cards.Reply(error))
                        return
                    session.cap_nanos = intent.budget_nanos
                await self._start(sender, session, say)
            case "cancel" if session.state == "quoted":
                session.state, session.quote = "idle", None
                await say(cards.Reply("Cancelled. Nothing was spent. Tell me whenever you want to try again."))
            case "more" | "skip" | "stop" if session.state == "paused":
                await self._decide(sender, session, intent.action, say)
            case "status":
                await say(self._status(session))
            case "bill":
                if session.engine and session.outcome:
                    await say(session.engine.bill_reply(session.outcome))
                else:
                    await say(self._status(session))
            case _:
                if session.state == "paused":
                    await say(session.engine.pause_reply(session.paused) if session.engine else self._busy(session))
                elif session.state == "running":
                    await say(self._busy(session))
                else:
                    await say(self._intro(True))

    def _intro(self, confused: bool) -> cards.Reply:
        opener = "I didn't quite get that. " if confused else ""
        items = [(p.key, p.title, p.pitch) for p in PLAYBOOKS.values()]
        text = (
            f"{opener}Hi, I'm Guardian, the CFO for AI agent teams. You give me a job and a budget; I hire a "
            "team of agents, pay them only while they make progress, cut off any agent that gets stuck, "
            "and refund whatever is not spent.\n\n"
            "Try: \"Triage today's security alerts\" or \"Check our SIEM alerts, keep it under $30\".\n"
            "Add \"and start now\" to skip the plan check and run right away.\n"
            "1. Security alert triage (4 agents)"
        )
        return cards.Reply(text, cards.playbook_picker(items))

    def _busy(self, session: Session) -> cards.Reply:
        spent = usd(session.engine.spent_so_far) if session.engine else "$0.00"
        return cards.Reply(f"Your team is working on run {session.run_id} ({spent} spent so far). "
                           "I'll post updates as they come. Say \"status\" any time.")

    def _status(self, session: Session) -> cards.Reply:
        match session.state:
            case "running":
                return self._busy(session)
            case "paused":
                return cards.Reply(f"Run {session.run_id} is paused and waiting for your decision "
                                   "(1 = more money, 2 = skip, 3 = stop).")
            case "quoted":
                return cards.Reply(f"Your plan is ready with a {usd(session.cap_nanos)} cap. Say \"approve\" to start.")
            case "done" if session.outcome:
                spent = session.outcome.statement.get("spent_nanos", 0)
                return cards.Reply(f"Run {session.run_id} is finished. It spent {usd(spent)}. Say \"bill\" to see it again.")
        return cards.Reply("Nothing is running. Tell me what you'd like your agent team to do.")

    def _check_cap(self, sender: str, cap_nanos: int) -> str | None:
        if cap_nanos <= 0:
            return "The budget must be more than $0."
        if self.policy.limited(sender) and cap_nanos > self.policy.demo_max_budget_nanos:
            return (f"In demo mode the most one run can spend is {usd(self.policy.demo_max_budget_nanos)}. "
                    "Pick a smaller budget.")
        return None

    async def _plan(self, sender: str, session: Session, budget: int | None, say: Say,
                    requote: bool = False, quiet: bool = False) -> bool:
        """Quote the job. Returns True when the plan is ready to start as asked."""
        if session.state in ("running", "paused"):
            await say(self._busy(session))
            return False
        if not requote or session.quote is None:
            session.quote = self.quote_fn()
            session.run_id = uuid.uuid4().hex[:8]
        quote = session.quote
        cap = budget if budget is not None else quote.suggested_cap_nanos
        ready = True
        if error := self._check_cap(sender, cap):
            await say(cards.Reply(error))
            cap = min(quote.suggested_cap_nanos, self.policy.demo_max_budget_nanos)
            ready = False
        session.cap_nanos = cap
        session.state = "quoted"
        if not (quiet and ready):
            await say(self.plan_reply(session))
        return ready

    def plan_reply(self, session: Session) -> cards.Reply:
        quote = session.quote
        assert quote is not None
        playbook = quote.playbook
        cap = session.cap_nanos
        team = "\n".join(f"- {m.name}: {m.job}" for m in playbook.team)
        warning = ""
        if cap < quote.estimate_nanos:
            warning = (f"\nHeads up: {usd(cap)} is below the {usd(quote.estimate_nanos)} estimate. The team will do "
                       "the most important work first and I will ask before anything goes over.")
        text = (
            f"Plan: {playbook.title}\n{playbook.pitch}\n\n"
            f"Input: {quote.facts['alerts']} alerts from your SIEM export "
            f"(about {quote.facts['expected_cases']} cases and {quote.facts['unique_ips']} outside IP addresses).\n"
            f"Team I'll hire:\n{team}\n\n"
            f"Estimated cost: {usd(quote.estimate_nanos)} ({PRICING_LABEL}).\n"
            f"Budget cap: {usd(cap)}. It can never go over this without asking you. "
            f"Each {playbook.item_label} is capped at {usd(playbook.item_cap_nanos)}.\n"
            f"Rules: {playbook.budget_pattern}{warning}\n\n"
            f"1. Approve {usd(cap)} and start\n2. Cancel\n(Or name a different budget, like \"make it $30\".)"
        )
        rows = [
            ("Job", playbook.title),
            ("Input", f"{quote.facts['alerts']} alerts, ~{quote.facts['expected_cases']} cases"),
            ("Team", ", ".join(m.name for m in playbook.team)),
            ("Estimated cost", usd(quote.estimate_nanos)),
            ("Budget cap", usd(cap)),
            (f"Cap per {playbook.item_label}", usd(playbook.item_cap_nanos)),
            ("Pricing", "enterprise model rates"),
        ]
        card = cards.plan_review(f"Plan: {playbook.title}", rows, session.run_id, usd(cap))
        return cards.Reply(text, card)

    async def _start(self, sender: str, session: Session, say: Say) -> None:
        if not self.policy.can_run(sender):
            await say(cards.Reply(
                f"Your agent address is {sender}. Running paid jobs is limited to approved addresses right now."))
            return
        if self.policy.limited(sender) and session.runs_started >= self.policy.demo_max_runs:
            await say(cards.Reply(f"This demo allows {self.policy.demo_max_runs} runs per person. Thanks for trying Guardian!"))
            return
        assert session.quote is not None
        session.runs_started += 1
        session.state = "running"

        async def decide(paused: list[dict[str, Any]]) -> Decision:
            session.paused = paused
            session.decision = asyncio.get_running_loop().create_future()
            session.state = "paused"
            await say(engine.pause_reply(paused))
            try:
                return await session.decision
            finally:
                session.state = "running"
                session.decision = None

        engine = RunEngine(self.transport(), session.run_id, session.quote, session.cap_nanos,
                           say=say, decide=decide, more_nanos=self.more_per_case_nanos)
        session.engine = engine
        self._engines[session.run_id] = engine

        async def run() -> RunOutcome:
            try:
                outcome = await engine.execute()
                session.outcome = outcome
                return outcome
            finally:
                session.state = "done"
                self._engines.pop(session.run_id, None)

        session.task = asyncio.create_task(run())

    async def _decide(self, sender: str, session: Session, action: str, say: Say) -> None:
        if session.decision is None or session.decision.done():
            return
        extra = 0
        if action == "more":
            extra = self.more_per_case_nanos
            total = session.cap_nanos + extra * len(session.paused)
            if self.policy.limited(sender) and total > self.policy.demo_max_budget_nanos:
                await say(cards.Reply(
                    f"That would take this run past the demo limit of {usd(self.policy.demo_max_budget_nanos)}. "
                    "Reply 2 to skip those cases or 3 to stop."))
                return
            session.cap_nanos = total
        labels = {"more": f"Approved {usd(extra)} more per case. Resuming {len(session.paused)} case(s) now...",
                  "skip": "Skipping those cases.", "stop": "Stopping the run."}
        session.decision.set_result(Decision(action, extra))
        session.state = "running"
        await say(cards.Reply(labels[action]))
