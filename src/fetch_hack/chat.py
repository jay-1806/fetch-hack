"""ASI:One chat agent exposing metered Work Ticket actions."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import os
from pathlib import Path
from typing import Any

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    TextContent,
    chat_protocol_spec,
)

from .budget import BudgetLedger, BudgetStatus
from .metered import (
    MAX_RESERVATION_NANOS,
    WORK_TICKETS,
    MeteredService,
    RunResult,
    format_nanos_usd,
)
from .repo_demo import RepoConfig, load_repo_config_from_env, load_repo_tickets
from .workflow import Workflow

MAX_ACTIVE_CHATS = 256
DEFAULT_DB_PATH = Path("ticket-budgets.sqlite3")
_TRUTHY = {"1", "true", "yes", "on"}


def _is_truthy(value: str | None) -> bool:
    return bool(value and value.strip().lower() in _TRUTHY)


def _extract_text(msg: ChatMessage) -> str:
    parts = [
        item.text.strip()
        for item in msg.content
        if isinstance(item, TextContent) and item.text.strip()
    ]
    return " ".join(parts).strip()


def _strip_self_mention(text: str, agent_address: str | None) -> str:
    address = agent_address.strip() if agent_address else ""
    if not address:
        return text
    parts = text.split(None, 1)
    if len(parts) == 2 and parts[0] in (address, f"@{address}"):
        return parts[1]
    return text


def _format_budget_summary(ticket_id: str, status: BudgetStatus) -> str:
    return (
        f"Ticket {ticket_id} budget: "
        f"limit {format_nanos_usd(status['limit_nanos'])}, "
        f"spent {format_nanos_usd(status['spent_nanos'])}, "
        f"reserved {format_nanos_usd(status['reserved_nanos'])}, "
        f"available {format_nanos_usd(status['available_nanos'])}."
    )


def _format_run_summary(result: RunResult) -> str:
    if result.outcome != "settled" or result.usage is None or result.budget is None:
        return result.message
    body = result.response_text if result.response_text else "(no response text)"
    return (
        f"Ticket: {result.ticket_id}\n"
        f"Operation: {result.operation_id}\n"
        f"Model: {result.model}\n"
        f"Tokens: prompt={result.usage.prompt_tokens}, "
        f"completion={result.usage.completion_tokens}, "
        f"cached={result.usage.cached_tokens}\n"
        f"Actual cost: {format_nanos_usd(result.usage.actual_nanos)}\n"
        f"Remaining budget: {format_nanos_usd(result.budget['available_nanos'])}\n"
        f"Response: {body}"
    )


class ChatHandler:
    """Stateful command router with per-(sender, session) ticket selection."""

    def __init__(
        self,
        service: MeteredService,
        allowed_senders: frozenset[str] | None = None,
        repo_config: RepoConfig | None = None,
        repo_issues: Mapping[str, dict[str, Any]] | None = None,
    ) -> None:
        self.service = service
        self.allowed_senders = allowed_senders
        self.workflow = Workflow(service, repo_config=repo_config, repo_issues=repo_issues)
        self._selections: dict[tuple[str, str], str] = {}

    def selected_ticket(self, sender: str, session_id: str) -> str | None:
        return self._selections.get((sender, session_id))

    def end_session(self, sender: str, session_id: str) -> None:
        self._selections.pop((sender, session_id), None)

    def _require_selection(self, sender: str, session_id: str) -> str:
        ticket_id = self.selected_ticket(sender, session_id)
        if ticket_id is None:
            raise ValueError("No ticket selected. Run 'list' then 'select OPS-42'.")
        return ticket_id

    @staticmethod
    def _help_text() -> str:
        return (
            "Commands: list | select <TICKET> | budget <USD> | run | status\n"
            "OPS-42 workflow: work | work stall | history | recommend\n"
            "Escalations: approve <new total USD> | plan <focused or verified> | decline | cancel\n"
            f"Maximum reservation per paid action: {format_nanos_usd(MAX_RESERVATION_NANOS)}."
        )

    async def handle_command(
        self,
        sender: str,
        session_id: str,
        msg_id: str,
        text: str,
    ) -> str:
        if text.strip().lower() == "whoami":
            return f"Your ACP sender address is {sender}."
        if self.allowed_senders is not None and sender not in self.allowed_senders:
            return (
                f"Your ACP sender address is {sender}. "
                "Paid commands are restricted to configured sender addresses."
            )
        stripped = text.strip()
        if not stripped:
            return self._help_text()

        parts = stripped.split()
        cmd = parts[0].lower()

        if cmd == "help":
            return self._help_text()

        if cmd == "list":
            current = self.selected_ticket(sender, session_id)
            query = stripped[len(parts[0]):].strip().lower()
            tickets = self.service.list_tickets()
            done_tickets: set[str] = set()
            if tickets:
                owner = self.service.namespaced_issue(sender, tickets[0].ticket_id).split("_", 1)[0]
                done_tickets = self.workflow.history.succeeded_tickets(owner)
            if query:
                tickets = [
                    t for t in tickets
                    if query in t.ticket_id.lower() or query in t.title.lower()
                ]
            lines = ["Available Work Tickets:"]
            shown = 0
            limit = 20
            for ticket in tickets:
                if ticket.ticket_id != current and shown >= limit:
                    continue
                tags: list[str] = []
                if ticket.ticket_id == current:
                    tags.append("selected")
                if ticket.ticket_id in done_tickets:
                    tags.append("done")
                marker = f" ({', '.join(tags)})" if tags else ""
                lines.append(f"- {ticket.ticket_id}: {ticket.title}{marker}")
                if ticket.ticket_id != current:
                    shown += 1
            if len(tickets) > shown + (1 if current and any(t.ticket_id == current for t in tickets) else 0):
                lines.append(
                    f"... showing {limit} of {len(tickets)} matches. Use 'list <keyword>' or 'select <number>'."
                )
            return "\n".join(lines)

        if cmd == "select":
            if len(parts) != 2:
                return "Usage: select <TICKET> (for example: select OPS-42)."
            raw_key = parts[1].strip()
            try:
                ticket = self.service.get_ticket(raw_key)
            except ValueError as exc:
                num = raw_key.lstrip("#")
                matches = (
                    [t for t in self.service.list_tickets() if t.ticket_id.endswith(f"-{num}")]
                    if num.isdigit()
                    else []
                )
                if len(matches) == 1:
                    ticket = matches[0]
                else:
                    return str(exc)
            self.end_session(sender, session_id)
            if len(self._selections) >= MAX_ACTIVE_CHATS:
                del self._selections[next(iter(self._selections))]
            self._selections[(sender, session_id)] = ticket.ticket_id
            owner = self.service.namespaced_issue(sender, ticket.ticket_id).split("_", 1)[0]
            completed = self.workflow.history.latest_succeeded(owner, ticket.ticket_id)
            if completed is not None:
                return (
                    f"Selected {ticket.ticket_id}: {ticket.title}. "
                    f"Already done (Work Run {completed.id}); 'work' will reuse that result."
                )
            return f"Selected {ticket.ticket_id}: {ticket.title}."

        if cmd == "budget":
            if len(parts) != 2:
                return "Usage: budget <USD> (for example: budget 0.05)."
            try:
                ticket_id = self._require_selection(sender, session_id)
                status = self.service.set_budget(sender, ticket_id, parts[1])
            except ValueError as exc:
                return str(exc)
            return _format_budget_summary(ticket_id, status)

        if cmd == "status":
            try:
                ticket_id = self._require_selection(sender, session_id)
                status = self.service.get_status(sender, ticket_id)
            except ValueError as exc:
                return str(exc)
            return _format_budget_summary(ticket_id, status)

        if cmd == "run":
            try:
                ticket_id = self._require_selection(sender, session_id)
                result = await self.service.run_ticket(sender, ticket_id, msg_id)
            except ValueError as exc:
                return str(exc)
            return _format_run_summary(result)

        if cmd in {"work", "history", "recommend", "approve", "plan", "decline", "cancel"}:
            try:
                ticket_id = self._require_selection(sender, session_id)
                return await self.workflow.command(
                    sender, ticket_id, msg_id, cmd, stripped[len(parts[0]):].strip()
                )
            except ValueError as exc:
                return str(exc)

        return self._help_text()


def build_chat_protocol(handler: ChatHandler, agent_address: str | None = None) -> Protocol:
    """Create the ASI:One chat protocol bound to a ChatHandler."""
    protocol = Protocol(spec=chat_protocol_spec)

    @protocol.on_message(ChatMessage)
    async def on_chat_message(ctx: Context, sender: str, msg: ChatMessage) -> None:
        await ctx.send(sender, ChatAcknowledgement(acknowledged_msg_id=msg.msg_id))
        text = _strip_self_mention(_extract_text(msg), agent_address)
        if any(isinstance(item, EndSessionContent) for item in msg.content):
            handler.end_session(sender, str(ctx.session))
        if not text:
            return
        reply = await handler.handle_command(
            sender=sender,
            session_id=str(ctx.session),
            msg_id=str(msg.msg_id),
            text=text,
        )
        await ctx.send(sender, ChatMessage(content=[TextContent(text=reply)]))

    @protocol.on_message(ChatAcknowledgement)
    async def on_chat_ack(ctx: Context, sender: str, msg: ChatAcknowledgement) -> None:
        ctx.logger.debug("Acknowledged message %s from %s", msg.acknowledged_msg_id, sender)

    return protocol


def build_agent(
    *,
    service: MeteredService | None = None,
    db_path: Path | None = None,
    api_key: str | None = None,
    seed: str | None = None,
    mailbox: bool = False,
    allowed_senders: frozenset[str] | None = None,
    repo_config: RepoConfig | None = None,
) -> Agent:
    """Construct the uAgent with the metered chat protocol."""
    if mailbox and not (seed and seed.strip()):
        raise ValueError("FETCH_HACK_SEED is required when FETCH_HACK_MAILBOX is enabled.")

    if mailbox and not allowed_senders:
        raise ValueError("FETCH_HACK_ALLOWED_SENDERS is required when using a mailbox.")

    resolved_db = db_path or DEFAULT_DB_PATH
    repo_issues: dict[str, dict[str, Any]] = {}
    resolved_service = service
    if resolved_service is None:
        ledger = BudgetLedger(resolved_db)
        tickets = dict(WORK_TICKETS)
        if repo_config is not None:
            gh_tickets, repo_issues = load_repo_tickets(
                resolved_db, repo_config.repo, repo_config.issues_path
            )
            tickets.update(gh_tickets)
        resolved_service = MeteredService(ledger=ledger, api_key=api_key, tickets=tickets)
    elif repo_config is not None:
        _, repo_issues = load_repo_tickets(
            resolved_service.ledger.path, repo_config.repo, repo_config.issues_path
        )

    handler = ChatHandler(
        resolved_service,
        allowed_senders,
        repo_config=repo_config,
        repo_issues=repo_issues,
    )

    agent = Agent(
        name="fetch_hack_metered",
        description="Review agent budgets, fix simulated Jira or imported GitHub issues, and see audited spending. "
        "Commands: list, select OPS-42, budget 0.20, work, history, recommend.",
        mailbox=mailbox,
        seed=seed,
        publish_agent_details=mailbox,
    )
    protocol = build_chat_protocol(handler, agent_address=agent.address)
    agent.include(protocol, publish_manifest=mailbox)
    return agent


def main() -> None:
    db_env = os.environ.get("FETCH_HACK_DB", "").strip()
    db_path = Path(db_env) if db_env else DEFAULT_DB_PATH
    api_key = os.environ.get("ASI1_API_KEY", "").strip() or None
    seed = os.environ.get("FETCH_HACK_SEED", "").strip() or None
    mailbox = _is_truthy(os.environ.get("FETCH_HACK_MAILBOX"))
    repo_config = load_repo_config_from_env()

    allowed_senders = frozenset(
        os.environ.get("FETCH_HACK_ALLOWED_SENDERS", "").replace(",", " ").split()
    )
    async def _run() -> None:
        agent = build_agent(
            allowed_senders=allowed_senders or None,
            db_path=db_path,
            api_key=api_key,
            seed=seed,
            mailbox=mailbox,
            repo_config=repo_config,
        )
        await agent.run_async()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
