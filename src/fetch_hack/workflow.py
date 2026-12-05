"""Budget review, guarded CI work, and structured Run History."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import asdict
import re
from subprocess import TimeoutExpired
from typing import Any

from .fixture import TASK, deliver, evidence
from .history import History, Run
from .metered import (
    MAX_RESERVATION_NANOS,
    BudgetError,
    MeteredService,
    format_nanos_usd,
    parse_usd_to_nanos,
)
from .repo_demo import (
    RepoConfig,
    auto_context_for_issue,
    execute_repo_run,
    tracked_python_files,
)

TICKET = "OPS-42"
ACTION_BOUND = MAX_RESERVATION_NANOS
PLAN_ROLES = {
    "full": ("budget_review", "research", "code", "delivery_review"),
    "focused": ("budget_review", "delivery_review"),
    "verified": ("budget_review",),
}
CANDIDATES = {
    "retry-once": "Retry exactly once after HTTP 503 and return the last status.",
    "always-ok": "Send once and always return 200.",
    "unchanged": "Send once and return the first status.",
}


def _remaining_roles(run: Run, plan: str) -> list[str]:
    roles = [role for role in PLAN_ROLES[plan] if role not in run.data["completed_roles"]]
    if run.data["stall"]:
        roles = [role for role in roles if role == "budget_review"]
        roles.extend(["research_stall"] * (2 - run.data["stall_attempts"]))
    return roles


def _render(run: Run) -> str:
    data = run.data
    lines = [f"Work Run {run.id} — {run.ticket} — {run.state}."]
    if data.get("request"):
        lines.append(f"Budget Request ({data['plan']}): {data['request']}")
    for field in ("decision", "recommendation", "note"):
        if data.get(field):
            lines.append(data[field])
    if data.get("baseline"):
        lines.append(f"Research evidence: {data['baseline']}")
    if data.get("research_advisory"):
        lines.append(f"Research agent: {data['research_advisory']}")
    if data.get("delivery"):
        lines.append(f"Delivery Review: {data['delivery']}")
    if data.get("delivery_advisory"):
        lines.append(f"Delivery agent: {data['delivery_advisory']}")
    if data.get("diff"):
        lines.append(f"```diff\n{data['diff'].rstrip()}\n```")
    worker, supervision = data["worker_nanos"], data["supervision_nanos"]
    lines.append(
        f"Worker spend {format_nanos_usd(worker)} | "
        f"Budget supervision {format_nanos_usd(supervision)} | "
        f"Measured total {format_nanos_usd(worker + supervision)}"
    )
    return "\n".join(lines)


def _render_repo_run(run: Run) -> str:
    data = run.data
    number = data.get("number")
    label = f"{run.ticket} (#{number})" if number else run.ticket
    lines = [f"Work Run {run.id} — {label} — {run.state}."]
    if data.get("source_url"):
        lines.append(f"Issue: {data['source_url']}")
    if data.get("recommendation"):
        lines.append(data["recommendation"])
    if data.get("asi_research"):
        lines.append(f"Research: {str(data['asi_research']).strip()[:400]}")
    if data.get("changed_files"):
        lines.append(f"Changed files: {', '.join(data['changed_files'])}")
    if data.get("test_counts"):
        lines.append(f"Verification: {data['test_counts']}")
    if data.get("pr_url"):
        lines.append(f"Draft PR: {data['pr_url']}")
    if data.get("error"):
        lines.append(f"Error: {data['error']}")
    if data.get("diff"):
        lines.append(f"```diff\n{str(data['diff']).rstrip()[:2500]}\n```")
    spent = format_nanos_usd(int(data.get("spent_nanos", 0)))
    reserved = format_nanos_usd(int(data.get("reserved_nanos", 0)))
    lines.append(f"ASI:One spend {spent} | Reserved {reserved} | Hydrogen quota: separate (no USD)")
    return "\n".join(lines)


def _already_done_reply(run: Run, *, repo_mode: bool) -> str:
    rendered = _render_repo_run(run) if repo_mode else _render(run)
    return f"Ticket {run.ticket} is already done; no need to implement it again.\n{rendered}"


class Workflow:
    def __init__(
        self,
        service: MeteredService,
        repo_config: RepoConfig | None = None,
        repo_issues: Mapping[str, dict[str, Any]] | None = None,
    ) -> None:
        self.service = service
        self.history = History(service.ledger.path)
        self.repo_config = repo_config
        self.repo_issues: dict[str, dict[str, Any]] = dict(repo_issues or {})

    async def command(
        self, sender: str, ticket_id: str, msg_id: str, command: str, arg: str,
    ) -> str:
        owner = self.service.namespaced_issue(sender, ticket_id).split("_", 1)[0]
        issue = self.repo_issues.get(ticket_id)
        if ticket_id == TICKET and command != "recommend":
            self.history.recover_stale(owner, ticket_id)
        if command == "history":
            run = self.history.latest(owner, ticket_id)
            if run is None:
                return f"No Work Runs for {ticket_id}."
            return _render_repo_run(run) if issue is not None else _render(run)
        if command == "recommend":
            if issue is not None and self.repo_config is not None:
                canonical_repo = self.repo_config.repo.strip().lower()
                task = f"Resolve {canonical_repo}#{issue['number']}: {issue['title']}"
                rec = self.history.recommendation(owner, task)
                if rec:
                    return (
                        f"{rec} Note: settled spend above excludes the up-front reservation floor "
                        f"({format_nanos_usd(2 * MAX_RESERVATION_NANOS)} for 2 ASI:One calls, e.g. 'budget 0.20')."
                    )
                return "No historical Budget Recommendation yet. Five comparable, measured Work Runs are required."
            task = TASK if ticket_id == TICKET else self.service.get_ticket(ticket_id).prompt
            return self.history.recommendation(owner, task) or (
                "No historical Budget Recommendation yet. Five comparable, measured Work Runs are required."
            )
        if issue is not None and self.repo_config is not None:
            if command != "work":
                return f"GitHub issue {ticket_id} supports 'budget <USD>', 'work', 'history', 'recommend', 'status', and 'run'."
            if arg:
                return "Usage: work (no extra arguments for GitHub issue tickets)."
            if (replayed := self.history.by_message(owner, msg_id)) is not None:
                return _render_repo_run(replayed)
            if (completed := self.history.latest_succeeded(owner, ticket_id)) is not None:
                return _already_done_reply(completed, repo_mode=True)
            status = self.service.get_status(sender, ticket_id)
            if status["available_nanos"] < 2 * MAX_RESERVATION_NANOS:
                raise BudgetError(
                    f"Available {format_nanos_usd(status['available_nanos'])} < "
                    f"2x reservation {format_nanos_usd(2 * MAX_RESERVATION_NANOS)}. "
                    "Set at least 'budget 0.10' (recommended: 'budget 0.20')."
                )
            num = int(issue["number"])
            artifacts = self.repo_config.artifacts_dir
            repro_candidate = artifacts / f"repro_{num}.py"
            repro_path = repro_candidate if repro_candidate.is_file() else None
            allowlist = (
                set(self.repo_config.allowlist)
                if self.repo_config.allowlist
                else await asyncio.to_thread(tracked_python_files, self.repo_config.checkout)
            )
            ctx_candidate = artifacts / f"context_{num}.txt"
            if ctx_candidate.is_file():
                context_text = await asyncio.to_thread(ctx_candidate.read_text, encoding="utf-8")
            else:
                context_text = await asyncio.to_thread(
                    auto_context_for_issue,
                    self.repo_config.checkout,
                    issue["title"],
                    issue.get("body", ""),
                    allowlist,
                )
            patch_out = artifacts / f"solution_{num}_{owner[:12]}.diff"
            run, _ = await execute_repo_run(
                service=self.service,
                history=self.history,
                owner=owner,
                sender=sender,
                repo=self.repo_config.repo,
                issue=issue,
                msg_id=msg_id,
                checkout=self.repo_config.checkout,
                repro_path=repro_path,
                context_text=context_text,
                allowlist=allowlist,
                patch_out=patch_out,
                agy_bin=self.repo_config.agy_bin,
                budget_text=None,
                publish_dest=self.repo_config.publish_to,
                pythonpath=self.repo_config.pythonpath,
                test_args=self.repo_config.test_args,
                allow_tools=self.repo_config.allow_tools,
            )
            if run is None:
                return f"Could not start Work Run for {ticket_id}."
            return _render_repo_run(run)
        if ticket_id != TICKET:
            return f"The CI workflow is available for {TICKET}. Use 'run' for a single metered action."
        if command == "work":
            if arg not in {"", "stall"}:
                return "Usage: work [stall]."
            self.service.get_status(sender, ticket_id)
            if (replayed := self.history.by_message(owner, msg_id)) is not None:
                return _render(replayed)
            if (completed := self.history.latest_succeeded(owner, ticket_id)) is not None:
                return _already_done_reply(completed, repo_mode=False)
            run, claimed = self.history.begin(
                owner, ticket_id, TASK, msg_id,
                {
                    "plan": "full", "stall": arg == "stall", "stall_attempts": 0,
                    "completed_roles": [], "sequence": 0, "worker_nanos": 0,
                    "supervision_nanos": 0, "replan_count": 0,
                    "recommendation": self.history.recommendation(owner, TASK),
                },
            )
            return await self._advance(sender, run) if claimed else _render(run)
        return await self._respond(sender, owner, ticket_id, msg_id, command, arg)

    async def _respond(
        self, sender: str, owner: str, ticket: str, msg_id: str, command: str, arg: str,
    ) -> str:
        paused = self.history.latest(owner, ticket)
        if paused is None or paused.state != "paused":
            return "There is no paused Work Run for this ticket."
        if paused.data.get("charge_pending") and command not in {"decline", "cancel"}:
            return _render(paused)
        plan, _, reason = arg.partition(" ")
        if command == "approve":
            proposed_limit = parse_usd_to_nanos(arg)
            current = self.service.get_status(sender, ticket)
            needed = ACTION_BOUND * len(_remaining_roles(paused, paused.data["plan"]))
            minimum = current["spent_nanos"] + current["reserved_nanos"] + needed
            if proposed_limit < max(current["limit_nanos"], minimum):
                return f"Approve a new total limit of at least {format_nanos_usd(max(minimum, current['limit_nanos']))}."
        elif command == "plan" and plan not in {"focused", "verified"}:
            return "Use 'plan focused [reason]' to retain the paid Delivery Review, or 'plan verified [reason]' to verify locally."
        elif command in {"decline", "cancel"} and arg:
            return f"Usage: {command}."
        run, claimed = self.history.resume(owner, ticket, msg_id, paused.id)
        if not claimed or run is None:
            return _render(run or paused)
        if command == "decline":
            return self._pause(run, "declined", "Budget escalation declined. The Work Run remains paused.")
        if command == "cancel":
            run.state = "failed"
            run.data["note"] = "Work Run cancelled. Ledger spending and any unverified reservations still apply."
            self.history.save(run, "cancelled", {"charge_pending": bool(run.data.get("charge_pending"))})
            return _render(run)
        if command == "plan":
            run.data["plan"] = plan
            run.data["stall"] = False
            self.history.save(run, "lesson", {
                "text": f"User chose the {plan} plan for this fixture. {reason[:400]}",
                "user_plan": plan, "reason": reason[:400],
            })
        else:
            try:
                self.service.set_budget(sender, ticket, arg)
            except BudgetError as exc:
                return self._pause(run, "limit_changed", str(exc))
            self.history.save(run, "limit_approved", {"limit_nanos": proposed_limit})
        return await self._advance(sender, run)

    async def _advance(self, sender: str, run: Run) -> str:
        run.data.pop("note", None)
        try:
            if not self._review_request(sender, run):
                return _render(run)
            if "budget_review" in _remaining_roles(run, run.data["plan"]):
                await self._paid(
                    sender, run, "budget_review",
                    "You are the Budget Reviewer. Check whether the itemized worker request "
                    f"covers the work and fits the cap. {run.data['request']} {run.data['decision']}",
                )
            if "baseline" not in run.data:
                run.data["baseline"] = await asyncio.to_thread(evidence)
                self.history.save(run, "research_evidence", {"text": run.data["baseline"]})
            if run.data["stall"]:
                return await self._simulate_stall(sender, run)
            if "research" in _remaining_roles(run, run.data["plan"]):
                run.data["research_advisory"] = await self._paid(
                    sender, run, "research",
                    f"Diagnose the failing CI test and suggest a focused change. {TASK}\n{run.data['baseline']}",
                )
            if "code" in _remaining_roles(run, run.data["plan"]):
                selection = await self._paid(
                    sender, run, "code",
                    "Choose a patch to satisfy the ticket. Respond with only its exact name. "
                    f"{CANDIDATES}\n{TASK}\n{run.data.get('research_advisory', '')}",
                )
                pattern = r"(?<![\w-])(?:retry-once|always-ok|unchanged)(?![\w-])"
                choices = set(re.findall(pattern, selection.lower()))
                if len(choices) == 1:
                    run.data["candidate"] = choices.pop()
                else:
                    run.data["note"] = "The code agent did not identify one patch. Applied the local fixture strategy and checked its behavior."
                    self.history.save(run, "code_fallback", {"reason": "ambiguous patch choice"})
            candidate = run.data.get("candidate", "retry-once")
            if run.data["plan"] != "full":
                candidate = "retry-once"
            accepted, diff, tests = await asyncio.to_thread(deliver, candidate)
            run.data["delivery"] = tests
            run.data["diff"] = diff
            self.history.save(run, "delivery_evidence", {"candidate": candidate, "accepted": accepted, "diff": diff, "tests": tests})
            if "delivery_review" in _remaining_roles(run, run.data["plan"]):
                run.data["delivery_advisory"] = await self._paid(
                    sender, run, "delivery_review",
                    f"Check whether the patch and tests satisfy the ticket. Be concise. {TASK}\n{diff}\n{tests}",
                )
            run.state = "succeeded" if accepted else "failed"
            lesson = (
                "Retry only after HTTP 503. Check call counts and final status as well as the CI regression."
                if accepted else "The candidate failed acceptance. A green narrow CI test alone is insufficient."
            )
            self.history.save(run, "lesson", {"text": lesson, "plan": run.data["plan"]})
        except _UnverifiedCharge as exc:
            run.data["charge_pending"] = True
            return self._pause(run, "unverified_charge", str(exc))
        except BudgetError as exc:
            return self._pause(run, "action_blocked", f"{exc} Check the ticket limit with 'status'.")
        except (OSError, TimeoutExpired) as exc:
            run.state = "failed"
            run.data["note"] = f"The fixture could not run ({type(exc).__name__})."
            self.history.save(run, "lesson", {"text": run.data["note"]})
        return _render(run)

    def _review_request(self, sender: str, run: Run) -> bool:
        status = self.service.get_status(sender, run.ticket)
        plan = run.data["plan"]
        available = status["available_nanos"]
        roles = _remaining_roles(run, plan)
        required = ACTION_BOUND * len(roles)
        run.data["request"] = "; ".join(
            f"{role} ≤ {format_nanos_usd(ACTION_BOUND)}" for role in roles
        ) or "No additional paid actions."
        if required <= available:
            run.data["decision"] = (
                f"Budget Review approved up to {format_nanos_usd(required)} "
                f"against {format_nanos_usd(available)} available."
            )
            self.history.save(run, "budget_review", {"roles": roles, "required_nanos": required, "available_nanos": available})
            return True

        run.data["decision"] = (
            f"Budget Review rejected {format_nanos_usd(required)} in proposed reservations "
            f"with {format_nanos_usd(available)} available."
        )
        self.history.save(run, "budget_review", {"roles": roles, "required_nanos": required, "available_nanos": available})
        if not run.data["stall"]:
            for alternative in ("focused", "verified"):
                if len(PLAN_ROLES[alternative]) >= len(PLAN_ROLES[plan]):
                    continue
                if run.data["replan_count"] == 3:
                    break
                revised = _remaining_roles(run, alternative)
                fits = ACTION_BOUND * len(revised) <= available
                self._record_replan(run, alternative, revised, fits)
                if fits:
                    run.data["plan"] = alternative
                    return self._review_request(sender, run)
            # Ask for the least expensive plan that still verifies the ticket.
            run.data["plan"] = "verified"
            roles = _remaining_roles(run, "verified")
            required = ACTION_BOUND * len(roles)
            run.data["request"] = f"Budget Review ≤ {format_nanos_usd(required)}, with local research, patch and Delivery Review."
        minimum = status["spent_nanos"] + status["reserved_nanos"] + required
        self._pause(
            run, "budget_exceeded",
            f"Approve a total limit of {format_nanos_usd(minimum)} with "
            f"'approve {format_nanos_usd(minimum)}' to fund the {run.data['plan']} plan, "
            "or propose a lower-cost plan with 'plan verified'.",
        )
        return False

    def _record_replan(self, run: Run, plan: str, roles: list[str], fits: bool) -> None:
        run.data["replan_count"] += 1
        self.history.save(
            run, "replan", {"plan": plan, "required_nanos": ACTION_BOUND * len(roles), "fits": fits},
        )

    async def _simulate_stall(self, sender: str, run: Run) -> str:
        while run.data["stall_attempts"] < 2:
            await self._paid(
                sender, run, "research_stall",
                f"Investigate the upstream outage from this same fixture evidence only. {run.data['baseline']}",
            )
            run.data["stall_attempts"] += 1
            self.history.save(
                run, "no_progress", {"attempt": run.data["stall_attempts"], "evidence": run.data["baseline"]},
            )
        run.data["stall"] = False
        status = self.service.get_status(sender, run.ticket)
        options = []
        for alternative in ("focused", "verified"):
            if run.data["replan_count"] == 3:
                break
            roles = _remaining_roles(run, alternative)
            fits = len(roles) * ACTION_BOUND <= status["available_nanos"]
            self._record_replan(run, alternative, roles, fits)
            if fits:
                options.append(alternative)
        note = "Two research attempts returned the same fixture evidence. Paused before the next paid action. "
        if options:
            note += f"Reserve less by choosing 'plan {options[0]}' or decline."
        else:
            total = status["spent_nanos"] + status["reserved_nanos"] + ACTION_BOUND * len(_remaining_roles(run, run.data["plan"]))
            note += f"The proposed actions need a total cap of {format_nanos_usd(total)}. Approve it or decline."
        return self._pause(run, "no_progress", note)

    async def _paid(self, sender: str, run: Run, role: str, prompt: str) -> str:
        run.data["sequence"] += 1
        operation = f"work:{run.id}:{run.data['sequence']}"
        detail = {"role": role, "operation_id": operation}
        self.history.save(run, "intent", detail)
        try:
            result = await self.service.run_action(sender, run.ticket, operation, prompt)
        except BudgetError as exc:
            self.history.save(run, "action_refused", {**detail, "reason": str(exc)})
            raise
        usage = result.usage
        if usage is not None:
            group = "supervision_nanos" if role == "budget_review" else "worker_nanos"
            run.data[group] += usage.actual_nanos
            if role != "research_stall":
                run.data["completed_roles"].append(role)
        self.history.save(
            run, "action",
            {
                **detail, "model": result.model, "outcome": result.outcome,
                "actual_nanos": usage.actual_nanos if usage else None,
                "usage": asdict(usage) if usage else None,
                "response": result.response_text[:400],
            },
        )
        if result.outcome != "settled" or usage is None:
            raise _UnverifiedCharge(result.message)
        return result.response_text.strip()[:400]

    def _pause(self, run: Run, reason: str, note: str) -> str:
        run.state = "paused"
        run.data["note"] = note
        self.history.save(run, "paused", {"reason": reason, "note": note})
        return _render(run)


class _UnverifiedCharge(RuntimeError):
    pass
