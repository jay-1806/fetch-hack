"""Metered ASI:One action runner backed by BudgetLedger."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from openai import AsyncOpenAI, OpenAIError
from openai.types.chat import ChatCompletion

from .budget import BudgetError, BudgetLedger, BudgetStatus, MAX_NANOS

DEFAULT_MODEL = "asi1-mini"
ASI1_BASE_URL = "https://api.asi1.ai/v1"
MAX_PROMPT_TOKENS = 262_144
MAX_COMPLETION_TOKENS = 80
UNCACHED_PROMPT_TOKEN_NANOS = 180
CACHED_PROMPT_TOKEN_NANOS = 18
COMPLETION_TOKEN_NANOS = 450
MAX_RESERVATION_NANOS = (
    MAX_PROMPT_TOKENS * UNCACHED_PROMPT_TOKEN_NANOS
    + MAX_COMPLETION_TOKENS * COMPLETION_TOKEN_NANOS
)
NANOS_PER_DOLLAR = 1_000_000_000

_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class WorkTicket:
    ticket_id: str
    title: str
    prompt: str


WORK_TICKETS: dict[str, WorkTicket] = {
    "OPS-42": WorkTicket(
        ticket_id="OPS-42",
        title="Failing CI test in webhook retry handler",
        prompt=(
            "Triage failing CI test test_webhook_retry: "
            "AssertionError expected HTTP 200 but got 503. "
            "Give the likely root cause and a one-line fix."
        ),
    ),
    "OPS-43": WorkTicket(
        ticket_id="OPS-43",
        title="Slow orders query on customer dashboard",
        prompt=(
            "Analyze a slow SQL query filtering orders by customer_id "
            "and sorting by created_at DESC on 120k rows, and suggest one index."
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class UsageBreakdown:
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    uncached_prompt_tokens: int
    actual_nanos: int


@dataclass(frozen=True, slots=True)
class RunResult:
    outcome: Literal["settled", "pending", "already_settled"]
    ticket_id: str
    operation_id: str
    model: str
    message: str
    usage: UsageBreakdown | None = None
    budget: BudgetStatus | None = None
    response_text: str = ""


def format_nanos_usd(nanos: int) -> str:
    """Format nanodollars as an exact dollar string without floating point."""
    sign = "-" if nanos < 0 else ""
    whole, frac = divmod(abs(nanos), NANOS_PER_DOLLAR)
    padded = f"{frac:09d}"
    trimmed = padded.rstrip("0")
    if len(trimmed) < 2:
        trimmed = padded[:2]
    return f"{sign}${whole}.{trimmed}"


def parse_usd_to_nanos(raw: str) -> int:
    match = re.fullmatch(r"\$?([0-9]{1,10})(?:\.([0-9]{1,9}))?", raw.strip())
    if match is None:
        raise BudgetError("Provide a positive USD amount with up to 9 decimal places, such as 0.05.")
    nanos = int(match[1]) * NANOS_PER_DOLLAR + int((match[2] or "").ljust(9, "0"))
    if not 0 < nanos <= MAX_NANOS:
        raise BudgetError("The budget is outside the supported range.")
    return nanos


def _sanitize_budget_error(exc: BudgetError, internal_issue: str, public_issue: str) -> str:
    return str(exc).replace(internal_issue, public_issue)


def create_asi1_client(api_key: str) -> AsyncOpenAI:
    """Build the default AsyncOpenAI client configured for ASI:One."""
    if not api_key.strip():
        raise ValueError("ASI1_API_KEY is required.")
    return AsyncOpenAI(
        api_key=api_key,
        base_url=ASI1_BASE_URL,
        max_retries=0,
        timeout=20.0,
    )


class MeteredService:
    """Coordinates metered ASI:One actions against BudgetLedger."""

    def __init__(
        self,
        ledger: BudgetLedger,
        client: AsyncOpenAI | None = None,
        *,
        api_key: str | None = None,
        tickets: Mapping[str, WorkTicket] | None = None,
    ) -> None:
        self.ledger = ledger
        self._client = client
        self._api_key = (api_key or "").strip()
        source = WORK_TICKETS if tickets is None else tickets
        self._tickets: dict[str, WorkTicket] = {
            key.strip().upper(): ticket for key, ticket in source.items()
        }

    def list_tickets(self) -> list[WorkTicket]:
        return list(self._tickets.values())

    def get_ticket(self, ticket_id: str) -> WorkTicket:
        normalized = ticket_id.strip().upper()
        ticket = self._tickets.get(normalized)
        if ticket is None:
            available = ", ".join(self._tickets)
            raise ValueError(f"Unknown ticket '{ticket_id.strip()}'. Available: {available}.")
        return ticket

    def namespaced_issue(self, sender: str, ticket_id: str) -> str:
        ticket = self.get_ticket(ticket_id)
        digest = hashlib.sha256(sender.encode("utf-8")).hexdigest().upper()
        return f"U{digest}_{ticket.ticket_id}"

    def set_budget(self, sender: str, ticket_id: str, amount_text: str) -> BudgetStatus:
        ticket = self.get_ticket(ticket_id)
        issue = self.namespaced_issue(sender, ticket.ticket_id)
        nanos = parse_usd_to_nanos(amount_text)
        try:
            return self.ledger.set_limit_nanos(issue, nanos)
        except BudgetError as exc:
            raise BudgetError(_sanitize_budget_error(exc, issue, ticket.ticket_id)) from exc

    def get_status(self, sender: str, ticket_id: str) -> BudgetStatus:
        ticket = self.get_ticket(ticket_id)
        issue = self.namespaced_issue(sender, ticket.ticket_id)
        try:
            return self.ledger.status(issue)
        except BudgetError as exc:
            raise BudgetError(_sanitize_budget_error(exc, issue, ticket.ticket_id)) from exc

    @staticmethod
    def _extract_usage(response: ChatCompletion) -> UsageBreakdown | None:
        usage = response.usage
        if usage is None:
            return None
        prompt = usage.prompt_tokens
        completion = usage.completion_tokens
        details = usage.prompt_tokens_details
        cached = (details.cached_tokens or 0) if details else 0
        if not all(type(count) is int for count in (prompt, completion, cached)):
            return None
        if not (0 <= cached <= prompt and completion >= 0):
            return None
        if usage.total_tokens != prompt + completion:
            return None
        uncached = prompt - cached
        cost = (
            uncached * UNCACHED_PROMPT_TOKEN_NANOS
            + cached * CACHED_PROMPT_TOKEN_NANOS
            + completion * COMPLETION_TOKEN_NANOS
        )
        return UsageBreakdown(prompt, completion, cached, uncached, cost)

    async def run_ticket(self, sender: str, ticket_id: str, operation_id: str) -> RunResult:
        ticket = self.get_ticket(ticket_id)
        return await self.run_action(sender, ticket_id, operation_id, ticket.prompt)

    async def run_action(
        self, sender: str, ticket_id: str, operation_id: str, prompt: str
    ) -> RunResult:
        ticket = self.get_ticket(ticket_id)
        issue = self.namespaced_issue(sender, ticket.ticket_id)
        if not operation_id.strip():
            raise BudgetError("Missing operation identifier.")
        if self._client is None:
            if not self._api_key:
                raise BudgetError("ASI1_API_KEY is not configured.")
            self._client = create_asi1_client(self._api_key)

        sender_namespace = issue.split("_", 1)[0]
        operation = f"acp:{sender_namespace}:{operation_id}"
        try:
            reservation = self.ledger.reserve_nanos(issue, operation, MAX_RESERVATION_NANOS)
        except BudgetError as exc:
            detail = _sanitize_budget_error(exc, issue, ticket.ticket_id)
            raise BudgetError(
                f"{detail} Minimum reservation: {format_nanos_usd(MAX_RESERVATION_NANOS)}."
            ) from exc

        match reservation["reservation"]:
            case "settled":
                return RunResult(
                    "already_settled", ticket.ticket_id, operation_id, DEFAULT_MODEL,
                    f"Operation {operation_id} was already settled.", budget=reservation,
                )
            case "existing":
                return self._pending(ticket, operation_id, reservation)

        try:
            response = await self._client.chat.completions.create(
                model=DEFAULT_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=MAX_COMPLETION_TOKENS,
                extra_body={"enable_thinking": False},
            )
        except OpenAIError:
            return self._pending(ticket, operation_id, reservation)

        if not isinstance(response, ChatCompletion):
            return self._pending(ticket, operation_id, reservation)
        usage = self._extract_usage(response)
        if usage is None or usage.actual_nanos > MAX_NANOS:
            return self._pending(ticket, operation_id, reservation)

        try:
            settled = self.ledger.settle_nanos(issue, operation, usage.actual_nanos)
        except sqlite3.Error:
            return self._pending(ticket, operation_id, reservation)
        text = response.choices[0].message.content if response.choices else None
        return RunResult(
            "settled", ticket.ticket_id, operation_id, self._redact(response.model or DEFAULT_MODEL),
            "Completed metered action.", usage, settled, self._redact(text or ""),
        )

    def _redact(self, text: str) -> str:
        sanitized = _BEARER_RE.sub("Bearer [REDACTED]", text)
        if self._api_key:
            sanitized = sanitized.replace(self._api_key, "[REDACTED]")
        return sanitized

    @staticmethod
    def _pending(ticket: WorkTicket, operation: str, budget: BudgetStatus) -> RunResult:
        return RunResult(
            "pending", ticket.ticket_id, operation, DEFAULT_MODEL,
            f"Operation {operation} is pending with "
            f"{format_nanos_usd(MAX_RESERVATION_NANOS)} reserved. "
            "The provider charge could not be verified.",
            budget=budget,
        )
