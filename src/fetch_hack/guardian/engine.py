"""Guardian's run engine: carries out a playbook with a hired team.

The engine opens the run at the Treasury, hands each stage to its worker
agent, posts readable progress, asks the human when the Treasury pauses an
item, and finishes with a final bill and report.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from . import cards
from .messages import (
    Ack,
    BudgetEvent,
    CloseRun,
    CloseStage,
    GuardianMessage,
    OpenRun,
    ResumeItem,
    StopRun,
    TaskAssign,
    TaskResult,
)
from .playbooks import Quote
from .pricing import PRICING_LABEL, usd
from .transport import Transport
from .workers import FALSE_ALARM, NEEDS_HUMAN, REAL_THREAT, new_id

RUNS_PER_DAY_AT_SCALE = 50
# Cases mostly wait on the model API, so all of them run at once.
INVESTIGATION_CONCURRENCY = 48
# Only the most severe cases get a model-written explanation; the rest use the written rules.
# The asi1 key allows about 200 requests per window, so this keeps many demo runs possible.
MODEL_EXPLAINED_CASES = 6

log = logging.getLogger(__name__)

Say = Callable[[cards.Reply], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Decision:
    action: Literal["more", "skip", "stop"]
    extra_nanos: int = 0


Decide = Callable[[list[dict[str, Any]]], Awaitable[Decision]]


@dataclass
class RunOutcome:
    status: Literal["done", "stopped", "failed"]
    statement: dict[str, Any] = field(default_factory=dict)
    report: str = ""
    summary: str = ""
    cases: list[dict[str, Any]] = field(default_factory=list)
    needs_human: list[dict[str, Any]] = field(default_factory=list)


class RunEngine:
    def __init__(self, transport: Transport, run_id: str, quote: Quote, cap_nanos: int, *,
                 say: Say, decide: Decide, more_nanos: int) -> None:
        self.transport = transport
        self.run_id = run_id
        self.quote = quote
        self.playbook = quote.playbook
        self.cap_nanos = cap_nanos
        self.say = say
        self.decide = decide
        self.more_nanos = more_nanos
        self.events: list[BudgetEvent] = []
        self._unreported: list[BudgetEvent] = []
        self.spent_so_far = 0
        self.stopped = False
        self._clock = time.perf_counter()

    def _lap(self, what: str) -> float:
        now = time.perf_counter()
        took, self._clock = now - self._clock, now
        log.info("Run %s: %s took %.1fs", self.run_id, what, took)
        return took

    async def on_event(self, event: BudgetEvent) -> None:
        self.events.append(event)
        if event.kind in ("rebalance", "topup"):
            self._unreported.append(event)

    def _money_moves(self) -> str:
        moves, self._unreported = self._unreported, []
        totals: dict[tuple[str, str, str], list[int]] = {}
        for event in moves:
            entry = totals.setdefault((event.kind, event.source, event.stage), [0, 0])
            entry[0] += event.amount_nanos
            entry[1] += 1
        lines = []
        for (kind, source, stage), (amount, count) in totals.items():
            if kind == "rebalance":
                lines.append(f"{source} finished {usd(amount)} under budget; moved it to {stage}.")
            elif source == "human":
                lines.append(f"You approved {usd(amount)} more for {count} case(s).")
            else:
                times = f" ({count} top-ups)" if count > 1 else ""
                lines.append(f"Moved {usd(amount)} from {source} to {stage}{times}.")
        return "".join(f"\nMoney move: {line}" for line in lines)

    async def _control(self, msg: GuardianMessage) -> Ack:
        reply = await self.transport.request("treasury", msg)
        if not isinstance(reply, Ack) or not reply.ok:
            raise RuntimeError(getattr(reply, "detail", "") or f"Treasury refused {type(msg).__name__}.")
        return reply

    async def _assign(self, role: str, stage: str, payload: dict[str, Any]) -> TaskResult:
        reply = await self.transport.request(role, TaskAssign(
            request_id=new_id(), run_id=self.run_id, task_id=new_id(), role=role, stage=stage,
            payload=json.dumps(payload),
        ))
        if not isinstance(reply, TaskResult):
            raise RuntimeError(f"{role} sent {type(reply).__name__} instead of a result.")
        self.spent_so_far += reply.spent_nanos
        return reply

    async def _close_stage(self, stage: str) -> None:
        await self._control(CloseStage(request_id=new_id(), run_id=self.run_id, stage=stage))

    async def execute(self) -> RunOutcome:
        try:
            return await self._execute()
        except Exception as exc:  # noqa: BLE001 - report any failure to the user, then close the books
            await self.say(cards.Reply(f"The run hit a problem and stopped: {exc}"))
            try:
                await self._control(StopRun(request_id=new_id(), run_id=self.run_id, reason=str(exc)))
                statement = json.loads((await self._control(CloseRun(request_id=new_id(), run_id=self.run_id))).data)
            except Exception:  # noqa: BLE001
                statement = {}
            return RunOutcome("failed", statement=statement)

    async def _execute(self) -> RunOutcome:
        started = time.perf_counter()
        allocations = self.quote.allocations(self.cap_nanos)
        await self._control(OpenRun(
            request_id=new_id(), run_id=self.run_id, cap_nanos=self.cap_nanos,
            allocations=json.dumps(allocations), item_cap_nanos=self.playbook.item_cap_nanos,
            leftover_to=self.playbook.leftover_to,
        ))
        split = ", ".join(f"{name} {usd(amount)}" for name, amount in allocations["stages"].items())
        team = ", ".join(m.name for m in self.playbook.team)
        # Few, larger messages: every chat message is a round trip through the Agentverse mailbox.
        await self.say(cards.Reply(
            f"Approved. I hired {team}. Run {self.run_id} started with a hard cap of {usd(self.cap_nanos)}.\n"
            f"Budget split: {split}, reserve {usd(allocations['reserve'])}.\n"
            "Steps 1-2 of 4: the Triage Lead is reading every alert and the Enricher is checking every outside IP. "
            "The whole run takes about 10-20 seconds."
        ))
        self._lap("opening the run")

        triage = await self._assign("triage_lead", "triage", {"dataset": self.quote.dataset})
        if triage.status != "done":
            return await self._finish_early(f"Triage stopped: {triage.note}")
        tri = json.loads(triage.output)
        await self._close_stage("triage")
        self._lap(f"triage of {tri['total_alerts']} alerts")
        triage_line = (
            f"Triage Lead read {tri['total_alerts']} alerts for {usd(triage.spent_nanos)}: dropped {tri['dropped']} "
            f"as known noise and grouped the other {tri['kept']} into {len(tri['cases'])} cases."
            f"{self._money_moves()}"
        )

        enrich = await self._assign("enricher", "enrichment", {"ip_refs": tri["ip_refs"]})
        intel: dict[str, Any] = json.loads(enrich.output).get("intel", {})
        enr = json.loads(enrich.output)
        await self._close_stage("enrichment")
        self._lap(f"enrichment of {enr.get('lookups', 0)} IPs")
        sources = ", ".join(f"{n} from {src}" for src, n in enr.get("sources", {}).items()) or "none"
        await self.say(cards.Reply(
            f"{triage_line}\n"
            f"Enricher checked {enr.get('lookups', 0)} unique IP addresses for {usd(enrich.spent_nanos)} ({sources}). "
            f"{enr.get('repeats', 0)} repeat lookups were blocked by the Treasury and answered from cache for free."
            f"{self._money_moves()}\nStep 3 of 4: the Investigator is working all {len(tri['cases'])} cases at once..."
        ))

        results, needs_human = await self._investigate(tri["cases"], intel)
        self._lap(f"investigation of {len(tri['cases'])} cases")
        if self.stopped:
            return await self._finish_early("You stopped the run.", results, needs_human, tri)
        await self._close_stage("investigation")
        threats = sum(1 for r in results if r["verdict"] == REAL_THREAT)
        investigation_line = (
            f"Investigation done: {threats} real threats, "
            f"{sum(1 for r in results if r['verdict'] == FALSE_ALARM)} false alarms, "
            f"{len(needs_human)} flagged for a human.{self._money_moves()}"
        )

        report_payload = self._report_payload(tri, results, needs_human)
        report = await self._assign("reporter", "reporting", report_payload)
        rep = json.loads(report.output)
        await self._close_stage("reporting")
        statement = json.loads((await self._control(CloseRun(request_id=new_id(), run_id=self.run_id))).data)
        self._lap("report and final bill")
        log.info("Run %s: finished in %.1fs", self.run_id, time.perf_counter() - started)
        outcome = RunOutcome("done", statement, rep.get("report", ""), rep.get("summary", ""),
                             results, needs_human)
        bill = self.bill_reply(outcome)
        await self.say(cards.Reply(
            f"{investigation_line}\n\nReport\n\n{rep.get('summary', '')}\n\n{rep.get('report', '')}\n\n{bill.text}",
            bill.card,
        ))
        return outcome

    async def _investigate(self, cases: list[dict[str, Any]], intel: dict[str, Any]
                           ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        by_person: dict[str, list[str]] = {}
        for case in cases:
            for key in case["users"] + case["hosts"]:
                by_person.setdefault(key, []).append(case["case_id"])
        semaphore = asyncio.Semaphore(INVESTIGATION_CONCURRENCY)
        explained = {case["case_id"] for case in cases[:MODEL_EXPLAINED_CASES]}

        async def work(case: dict[str, Any], extra: dict[str, Any] | None = None) -> TaskResult:
            related = sorted({cid for key in case["users"] + case["hosts"] for cid in by_person.get(key, [])
                              if cid != case["case_id"]})
            payload = {"case": case, "intel": intel.get(case.get("ip") or ""), "related_cases": related,
                       "use_model": case["case_id"] in explained, **(extra or {})}
            async with semaphore:
                return await self._assign("investigator", "investigation", payload)

        task_results = list(await asyncio.gather(*(work(case) for case in cases)))
        finished: list[dict[str, Any]] = []
        needs_human: list[dict[str, Any]] = []
        while True:
            paused: list[dict[str, Any]] = []
            for result in task_results:
                out = json.loads(result.output)
                case = out["case"]
                if result.status == "done":
                    entry = {"case_id": case["case_id"], "rule": case["rule"], "subject": case["subject"],
                             "verdict": out["verdict"], "confidence": out["confidence"], "action": out["action"],
                             "summary": out["summary"], "spent_nanos": result.spent_nanos}
                    if out["verdict"] == NEEDS_HUMAN:
                        needs_human.append({**entry, "reason": out["action"]})
                    else:
                        finished.append(entry)
                elif result.status == "paused":
                    paused.append(out)
                else:
                    needs_human.append({"case_id": case["case_id"], "rule": case["rule"],
                                        "subject": case["subject"], "reason": result.note or "Stopped."})
            if not paused:
                break
            self._lap(f"investigation until {len(paused)} case(s) paused")
            decision = await self.decide(paused)
            self._lap("waiting for your decision")
            if decision.action == "stop":
                self.stopped = True
                await self._control(StopRun(request_id=new_id(), run_id=self.run_id, reason="Stopped by user."))
                needs_human += [{"case_id": p["case"]["case_id"], "rule": p["case"]["rule"],
                                 "subject": p["case"]["subject"], "reason": p["pause"]["reason"]} for p in paused]
                break
            for p in paused:
                await self._control(ResumeItem(request_id=new_id(), run_id=self.run_id, item=p["case"]["case_id"],
                                               decision=decision.action, extra_nanos=decision.extra_nanos))
            if decision.action == "skip":
                needs_human += [{"case_id": p["case"]["case_id"], "rule": p["case"]["rule"],
                                 "subject": p["case"]["subject"],
                                 "reason": f"Skipped by you after: {p['pause']['reason']}"} for p in paused]
                break
            task_results = list(await asyncio.gather(*(
                work(p["case"], {"resume": p["pause"]["kind"] == "loop", "evidence": p["evidence"]})
                for p in paused
            )))
        finished.sort(key=lambda r: r["case_id"])
        needs_human.sort(key=lambda r: r["case_id"])
        return finished, needs_human

    @staticmethod
    def _report_payload(tri: dict[str, Any], results: list[dict[str, Any]],
                        needs_human: list[dict[str, Any]]) -> dict[str, Any]:
        rank = {REAL_THREAT: 0, FALSE_ALARM: 1}
        ordered = sorted(results, key=lambda r: (rank.get(r["verdict"], 2), -r["confidence"], r["case_id"]))
        return {
            "total_alerts": tri["total_alerts"], "dropped": tri["dropped"],
            "cases": [{k: r[k] for k in ("case_id", "rule", "subject", "verdict", "action", "summary")} for r in ordered],
            "false_alarms": sum(1 for r in results if r["verdict"] == FALSE_ALARM),
            "needs_human": [{k: r[k] for k in ("case_id", "rule", "subject", "reason")} for r in needs_human],
        }

    async def _finish_early(self, why: str, results: list[dict[str, Any]] | None = None,
                            needs_human: list[dict[str, Any]] | None = None,
                            tri: dict[str, Any] | None = None) -> RunOutcome:
        statement = json.loads((await self._control(CloseRun(request_id=new_id(), run_id=self.run_id))).data)
        outcome = RunOutcome("stopped", statement, cases=results or [], needs_human=needs_human or [])
        done = f" {len(results)} cases were finished before the stop." if results else ""
        await self.say(cards.Reply(f"{why}{done}"))
        await self.say(self.bill_reply(outcome))
        return outcome

    def pause_reply(self, paused: list[dict[str, Any]]) -> cards.Reply:
        rows = []
        for p in paused[:8]:
            case = p["case"]
            why = "stuck" if p["pause"]["kind"] == "loop" else "over its cap"
            rows.append((f"{case['case_id']} · {case['rule']}",
                         f"{case['subject']} · {why} · spent {usd(p['pause']['spent_on_item_nanos'])}"))
        if len(paused) > 8:
            rows.append(("More", f"...and {len(paused) - 8} more case(s)"))
        stuck = sum(1 for p in paused if p["pause"]["kind"] == "loop")
        reasons = []
        if stuck:
            reasons.append(f"{stuck} case(s) stopped making progress, so the Treasury cut off their funding "
                           "before they wasted more money")
            rows.append(("Why stuck", "2 paid tries in a row found nothing new"))
        if len(paused) - stuck:
            reasons.append(f"{len(paused) - stuck} case(s) need more money than the budget allows")
        more_total = usd(self.more_nanos * len(paused))
        rows.append(("Adding more costs", f"{usd(self.more_nanos)} per case ({more_total} total)"))
        spent = sum(p["pause"]["spent_on_item_nanos"] for p in paused)
        ids = ", ".join(p["case"]["case_id"] for p in paused[:8]) + (", ..." if len(paused) > 8 else "")
        # The card lists each case; the text stays short so ASI:One does not show everything twice.
        text = (
            f"Paused: {'; '.join(reasons)}.\nCases: {ids} ({usd(spent)} spent on them so far).\n\n"
            f"Choose on the card, or reply with a number:\n1. Add {usd(self.more_nanos)} each and keep going"
            f"{' (stuck cases get a deeper search)' if stuck else ''}\n"
            "2. Skip them and flag them for a human analyst\n3. Stop the run and refund what is left"
        )
        card = cards.pause_decision(f"{len(paused)} case(s) need your decision", rows, self.run_id, usd(self.more_nanos))
        return cards.Reply(text, card)

    def bill_reply(self, outcome: RunOutcome) -> cards.Reply:
        s = outcome.statement
        if not s:
            return cards.Reply("No money was spent.")
        spent = s["spent_nanos"]
        saved = s["cache_saved_nanos"] + s["loop_saved_nanos"]
        without = spent + saved
        monthly = saved * RUNS_PER_DAY_AT_SCALE * 30
        workers = {m.role: m.name for m in self.playbook.team}
        money = [
            ("Budget approved", usd(s["cap_nanos"]) + (f" (incl. {usd(s['extra_approved_nanos'])} you added)"
                                                      if s["extra_approved_nanos"] else "")),
            ("Actually spent", usd(spent)),
            ("Refunded to you", usd(s["refund_nanos"])),
        ]
        if s.get("pending_nanos"):
            money.append(("Unverified charges held", usd(s["pending_nanos"])))
        team = [(workers.get(role, role), usd(amount)) for role, amount in s["workers"].items()]
        savings = [
            ("Free repeat lookups", f"{s['cache_hits']} (saved {usd(s['cache_saved_nanos'])})"),
            ("Stuck agents cut off", f"{s['loops_stopped']} (saved about {usd(s['loop_saved_nanos'])})"),
            ("Same work without Guardian", f"about {usd(without)}"),
            (f"At {RUNS_PER_DAY_AT_SCALE} runs a day", f"about {usd(monthly)} saved a month"),
        ]
        notes = [f"Costs are {PRICING_LABEL}."]
        headline = f"Spent {usd(spent)} of {usd(s['cap_nanos'])}"
        badges = [(f"{usd(s['refund_nanos'])} refunded", "success")]
        if saved:
            badges.append((f"{usd(saved)} saved", "info"))
        if outcome.needs_human:
            badges.append((f"{len(outcome.needs_human)} for a human", "warning"))
        # A short text version; the card carries the full breakdown.
        text = (
            f"Final bill: spent {usd(spent)} of {usd(s['cap_nanos'])}, refunded {usd(s['refund_nanos'])} to you.\n"
            "Team: " + ", ".join(f"{name} {amount}" for name, amount in team) + ".\n"
            f"Saved {usd(saved)}: {s['cache_hits']} free repeat lookups and {s['loops_stopped']} stuck agents cut off "
            f"(about {usd(monthly)} a month at {RUNS_PER_DAY_AT_SCALE} runs a day). Costs are {PRICING_LABEL}."
        )
        sections = [("Money", money), ("Who spent it", team), ("What Guardian saved", savings)]
        card = cards.final_bill(f"Final bill · run {self.run_id}", headline, sections, badges, notes)
        return cards.Reply(text, card)
