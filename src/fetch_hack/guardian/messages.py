"""Typed messages that Guardian's agents send each other.

Every message carries the run it belongs to and a `request_id`. A reply reuses
the `request_id` of the request it answers, so an agent can have many requests
in flight at once and still match each answer to its question.
"""

from __future__ import annotations

from typing import Literal

from uagents import Model


class GuardianMessage(Model):
    request_id: str
    run_id: str


# Guardian -> workers


class TaskAssign(GuardianMessage):
    task_id: str
    role: str
    stage: str
    payload: str


class TaskResult(GuardianMessage):
    task_id: str
    role: str
    status: Literal["done", "paused", "failed", "stopped"]
    output: str = "{}"
    spent_nanos: int = 0
    steps: int = 0
    note: str = ""


# Workers -> Treasury


class SpendRequest(GuardianMessage):
    worker: str
    stage: str
    item: str
    tool: str
    args_digest: str
    estimate_nanos: int
    cacheable: bool = False


class SpendGrant(GuardianMessage):
    op_id: str
    granted_nanos: int


class SpendDenied(GuardianMessage):
    kind: Literal["duplicate", "no_funds", "stopped", "skipped"]
    reason: str


class PauseForHuman(GuardianMessage):
    kind: Literal["loop", "item_cap", "stage_budget"]
    item: str
    reason: str
    spent_on_item_nanos: int


class ProgressReport(Model):
    items_done: int = 0
    new_evidence_hash: str = ""
    confidence: float = 0.0


class SpendSettle(GuardianMessage):
    op_id: str
    actual_nanos: int
    progress: ProgressReport


class Settled(GuardianMessage):
    op_id: str
    available_nanos: int


# Treasury -> Guardian (also returned from control requests)


class BudgetEvent(GuardianMessage):
    kind: Literal["rebalance", "topup", "defund", "refund", "escalate"]
    amount_nanos: int = 0
    source: str = ""
    stage: str = ""
    item: str = ""
    message: str = ""


# Guardian -> Treasury control


class OpenRun(GuardianMessage):
    cap_nanos: int
    allocations: str
    item_cap_nanos: int
    leftover_to: str


class CloseStage(GuardianMessage):
    stage: str


class ResumeItem(GuardianMessage):
    item: str
    decision: Literal["more", "skip"]
    extra_nanos: int = 0


class StopRun(GuardianMessage):
    reason: str = ""


class CloseRun(GuardianMessage):
    pass


class Ack(GuardianMessage):
    ok: bool = True
    detail: str = ""
    data: str = "{}"


REQUEST_TYPES: tuple[type[GuardianMessage], ...] = (
    TaskAssign, SpendRequest, SpendSettle, OpenRun, CloseStage, ResumeItem, StopRun, CloseRun,
)
REPLY_TYPES: tuple[type[GuardianMessage], ...] = (
    TaskResult, SpendGrant, SpendDenied, PauseForHuman, Settled, Ack,
)
NOTICE_TYPES: tuple[type[GuardianMessage], ...] = (BudgetEvent,)
