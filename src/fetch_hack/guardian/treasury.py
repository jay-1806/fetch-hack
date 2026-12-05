"""Treasury: the agent that holds the money for every Guardian run.

Workers must ask the Treasury before every paid step and report what the step
actually cost afterwards. The Treasury enforces five plain rules:

1. Hard cap: a run can never spend more than the budget the user approved.
   The SQLite ledger (``BudgetLedger``) reserves money before each step and
   settles the real cost after it.
2. Stage budgets: each stage of a playbook gets its own slice. When a stage
   finishes early, its leftover money moves to the stage that needs it most.
   A small reserve tops up any stage that runs short.
3. Per-item cap: one alert (or case) cannot eat the budget. Going over the cap
   pauses that item and asks a human.
4. Loop breaker: two paid attempts in a row that find nothing new pause the
   item and ask a human, instead of letting the agent burn money.
5. Free repeats: the same lookup with the same inputs is never paid for twice.
   The worker is told to use its cache.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from ..budget import BudgetError, BudgetLedger
from .messages import (
    Ack,
    BudgetEvent,
    CloseRun,
    CloseStage,
    GuardianMessage,
    OpenRun,
    PauseForHuman,
    ResumeItem,
    Settled,
    SpendDenied,
    SpendGrant,
    SpendRequest,
    SpendSettle,
    StopRun,
)
from .pricing import usd

RESERVE = "reserve"
STALE_ATTEMPTS_BEFORE_PAUSE = 2
BASELINE_MAX_STEPS = 20

Notify = Callable[[BudgetEvent], Awaitable[None]]


@dataclass
class StageAccount:
    allocated: int
    spent: int = 0
    reserved: int = 0
    closed: bool = False

    @property
    def available(self) -> int:
        return self.allocated - self.spent - self.reserved


@dataclass
class ItemAccount:
    stage: str
    spent: int = 0
    reserved: int = 0
    extra_cap: int = 0
    attempts: int = 0
    stale_attempts: int = 0
    last_hash: str = ""
    status: str = "active"
    pause: PauseForHuman | None = None


@dataclass
class OpenOp:
    worker: str
    stage: str
    item: str
    reserved: int


@dataclass
class RunAccount:
    issue: str
    cap: int
    item_cap: int
    leftover_to: str
    capped_stages: frozenset[str]
    stages: dict[str, StageAccount]
    items: dict[str, ItemAccount] = field(default_factory=dict)
    ops: dict[str, OpenOp] = field(default_factory=dict)
    worker_spend: dict[str, int] = field(default_factory=dict)
    seen_lookups: set[tuple[str, str]] = field(default_factory=set)
    cache_saved: int = 0
    loop_saved: int = 0
    cache_hits: int = 0
    loops_stopped: int = 0
    stopped: bool = False
    extra_approved: int = 0


def ledger_issue(run_id: str) -> str:
    return f"RUN_{run_id.upper()}-1"


class Treasury:
    """Pure Treasury logic. The uagents wrapper calls `handle` for each message."""

    def __init__(self, ledger: BudgetLedger, notify: Notify | None = None) -> None:
        self.ledger = ledger
        self.notify = notify
        self.runs: dict[str, RunAccount] = {}

    async def _event(self, run_id: str, kind: str, message: str, *, amount: int = 0,
                     source: str = "", stage: str = "", item: str = "") -> None:
        if self.notify is None:
            return
        await self.notify(BudgetEvent(
            request_id=uuid.uuid4().hex, run_id=run_id, kind=kind, amount_nanos=amount,
            source=source, stage=stage, item=item, message=message,
        ))

    async def handle(self, msg: GuardianMessage) -> GuardianMessage:
        match msg:
            case OpenRun():
                return self._open(msg)
            case SpendRequest():
                return await self._spend(msg)
            case SpendSettle():
                return self._settle(msg)
            case CloseStage():
                return await self._close_stage(msg)
            case ResumeItem():
                return await self._resume(msg)
            case StopRun():
                return self._stop(msg)
            case CloseRun():
                return await self._close_run(msg)
        return Ack(request_id=msg.request_id, run_id=msg.run_id, ok=False,
                   detail=f"Treasury does not handle {type(msg).__name__}.")

    def _run(self, run_id: str) -> RunAccount:
        run = self.runs.get(run_id)
        if run is None:
            raise BudgetError(f"Unknown run {run_id}.")
        return run

    def _open(self, msg: OpenRun) -> Ack:
        plan = json.loads(msg.allocations)
        stages = {name: StageAccount(int(amount)) for name, amount in plan["stages"].items()}
        stages[RESERVE] = StageAccount(int(plan.get(RESERVE, 0)))
        if sum(s.allocated for s in stages.values()) > msg.cap_nanos:
            return Ack(request_id=msg.request_id, run_id=msg.run_id, ok=False,
                       detail="Stage budgets add up to more than the cap.")
        issue = ledger_issue(msg.run_id)
        self.ledger.set_limit_nanos(issue, msg.cap_nanos)
        self.runs[msg.run_id] = RunAccount(
            issue=issue, cap=msg.cap_nanos, item_cap=msg.item_cap_nanos,
            leftover_to=msg.leftover_to, capped_stages=frozenset(plan.get("capped_stages", [])),
            stages=stages,
        )
        return Ack(request_id=msg.request_id, run_id=msg.run_id, detail="Run opened.")

    async def _spend(self, msg: SpendRequest) -> GuardianMessage:
        base = {"request_id": msg.request_id, "run_id": msg.run_id}
        run = self._run(msg.run_id)
        if run.stopped:
            return SpendDenied(**base, kind="stopped", reason="The run was stopped.")

        if msg.cacheable:
            key = (msg.tool, msg.args_digest)
            if key in run.seen_lookups:
                run.cache_saved += msg.estimate_nanos
                run.cache_hits += 1
                return SpendDenied(**base, kind="duplicate",
                                   reason="Already paid for this exact lookup. Use the cached answer.")

        item = None
        if msg.item:
            item = run.items.setdefault(msg.item, ItemAccount(stage=msg.stage))
            if item.status == "skipped":
                return SpendDenied(**base, kind="skipped", reason="A human chose to skip this item.")
            if item.status == "paused" and item.pause is not None:
                return PauseForHuman(**{**item.pause.dict(), **base})
            if item.stale_attempts >= STALE_ATTEMPTS_BEFORE_PAUSE:
                wasted = max(BASELINE_MAX_STEPS - item.attempts, 0) * msg.estimate_nanos
                run.loop_saved += wasted
                run.loops_stopped += 1
                return await self._pause(run, msg, item, "loop",
                    f"{item.stale_attempts} paid attempts in a row found nothing new.")
            if msg.stage in run.capped_stages:
                limit = run.item_cap + item.extra_cap
                if item.spent + item.reserved + msg.estimate_nanos > limit:
                    return await self._pause(run, msg, item, "item_cap",
                        f"The next step would push this item past its {usd(limit)} cap.")

        stage = run.stages.get(msg.stage)
        if stage is None:
            return SpendDenied(**base, kind="no_funds", reason=f"No budget for stage {msg.stage}.")
        if stage.available < msg.estimate_nanos:
            shortfall = msg.estimate_nanos - stage.available
            donor_name = next(
                (name for name in (RESERVE, run.leftover_to)
                 if name != msg.stage and name in run.stages and not run.stages[name].closed
                 and run.stages[name].available >= shortfall),
                None,
            )
            if donor_name is not None:
                donor = run.stages[donor_name]
                donor.allocated -= shortfall
                stage.allocated += shortfall
                await self._event(msg.run_id, "topup",
                    f"Moved {usd(shortfall)} from {donor_name} to {msg.stage}.",
                    amount=shortfall, source=donor_name, stage=msg.stage)
            elif item is not None:
                return await self._pause(run, msg, item, "stage_budget",
                    f"The {msg.stage} budget and the reserve are used up.")
            else:
                return SpendDenied(**base, kind="no_funds",
                                   reason=f"The {msg.stage} budget and the reserve are used up.")

        op_id = f"{msg.worker}:{msg.request_id}"
        try:
            self.ledger.reserve_nanos(run.issue, op_id, msg.estimate_nanos)
        except BudgetError as exc:
            return SpendDenied(**base, kind="no_funds", reason=str(exc).replace(run.issue, "this run"))
        stage.reserved += msg.estimate_nanos
        if item is not None:
            item.reserved += msg.estimate_nanos
            item.attempts += 1
        if msg.cacheable:
            run.seen_lookups.add((msg.tool, msg.args_digest))
        run.ops[op_id] = OpenOp(msg.worker, msg.stage, msg.item, msg.estimate_nanos)
        return SpendGrant(**base, op_id=op_id, granted_nanos=msg.estimate_nanos)

    async def _pause(self, run: RunAccount, msg: SpendRequest, item: ItemAccount,
                     kind: str, reason: str) -> PauseForHuman:
        pause = PauseForHuman(request_id=msg.request_id, run_id=msg.run_id, kind=kind,
                              item=msg.item, reason=reason, spent_on_item_nanos=item.spent)
        item.status = "paused"
        item.pause = pause
        await self._event(msg.run_id, "escalate", f"Paused {msg.item}: {reason}",
                          stage=msg.stage, item=msg.item)
        return pause

    def _settle(self, msg: SpendSettle) -> Settled:
        run = self._run(msg.run_id)
        op = run.ops.pop(msg.op_id, None)
        if op is None:
            raise BudgetError(f"Unknown or already settled operation {msg.op_id}.")
        status = self.ledger.settle_nanos(run.issue, msg.op_id, msg.actual_nanos)
        stage = run.stages[op.stage]
        stage.reserved -= op.reserved
        stage.spent += msg.actual_nanos
        run.worker_spend[op.worker] = run.worker_spend.get(op.worker, 0) + msg.actual_nanos
        if op.item:
            item = run.items[op.item]
            item.reserved -= op.reserved
            item.spent += msg.actual_nanos
            new_hash = msg.progress.new_evidence_hash
            if new_hash and new_hash != item.last_hash:
                item.last_hash = new_hash
                item.stale_attempts = 0
            else:
                item.stale_attempts += 1
        return Settled(request_id=msg.request_id, run_id=msg.run_id, op_id=msg.op_id,
                       available_nanos=status["available_nanos"])

    async def _close_stage(self, msg: CloseStage) -> Ack:
        run = self._run(msg.run_id)
        stage = run.stages[msg.stage]
        stage.closed = True
        leftover = stage.available
        moved_to = ""
        if leftover > 0:
            target_name = run.leftover_to
            target = run.stages.get(target_name)
            if target is None or target.closed or target_name == msg.stage:
                target_name, target = RESERVE, run.stages[RESERVE]
            stage.allocated -= leftover
            target.allocated += leftover
            moved_to = target_name
            await self._event(msg.run_id, "rebalance",
                f"{msg.stage} finished {usd(leftover)} under budget; moved it to {target_name}.",
                amount=leftover, source=msg.stage, stage=target_name)
        data = {"stage": msg.stage, "spent_nanos": stage.spent, "leftover_nanos": max(leftover, 0),
                "moved_to": moved_to}
        return Ack(request_id=msg.request_id, run_id=msg.run_id, data=json.dumps(data))

    async def _resume(self, msg: ResumeItem) -> Ack:
        run = self._run(msg.run_id)
        item = run.items.get(msg.item)
        if item is None:
            return Ack(request_id=msg.request_id, run_id=msg.run_id, ok=False,
                       detail=f"Nothing is paused for {msg.item}.")
        item.pause = None
        if msg.decision == "skip":
            item.status = "skipped"
            await self._event(msg.run_id, "defund", f"Stopped funding {msg.item}; flagged for a human.",
                              stage=item.stage, item=msg.item)
            return Ack(request_id=msg.request_id, run_id=msg.run_id, detail="Skipped.")
        if msg.extra_nanos > 0:
            run.cap += msg.extra_nanos
            run.extra_approved += msg.extra_nanos
            self.ledger.set_limit_nanos(run.issue, run.cap)
            run.stages[item.stage].allocated += msg.extra_nanos
            item.extra_cap += msg.extra_nanos
        item.status = "active"
        item.stale_attempts = 0
        await self._event(msg.run_id, "topup",
            f"A human approved {usd(msg.extra_nanos)} more for {msg.item}.",
            amount=msg.extra_nanos, source="human", stage=item.stage, item=msg.item)
        return Ack(request_id=msg.request_id, run_id=msg.run_id, detail="Resumed.")

    def _stop(self, msg: StopRun) -> Ack:
        self._run(msg.run_id).stopped = True
        return Ack(request_id=msg.request_id, run_id=msg.run_id, detail="Stopped.")

    async def _close_run(self, msg: CloseRun) -> Ack:
        run = self._run(msg.run_id)
        status = self.ledger.status(run.issue)
        refund = status["limit_nanos"] - status["spent_nanos"] - status["reserved_nanos"]
        if refund > 0:
            await self._event(msg.run_id, "refund", f"{usd(refund)} was not needed and goes back to you.",
                              amount=refund)
        statement = {
            "cap_nanos": status["limit_nanos"],
            "extra_approved_nanos": run.extra_approved,
            "spent_nanos": status["spent_nanos"],
            "pending_nanos": status["reserved_nanos"],
            "refund_nanos": max(refund, 0),
            "stages": {
                name: {"allocated_nanos": s.allocated, "spent_nanos": s.spent}
                for name, s in run.stages.items()
            },
            "workers": dict(run.worker_spend),
            "cache_hits": run.cache_hits,
            "cache_saved_nanos": run.cache_saved,
            "loops_stopped": run.loops_stopped,
            "loop_saved_nanos": run.loop_saved,
        }
        return Ack(request_id=msg.request_id, run_id=msg.run_id, data=json.dumps(statement))
