"""The security triage team: Triage Lead, Enricher, Investigator, Reporter.

Each worker is its own agent. Before every paid step it asks the Treasury for
money (`SpendRequest`) and afterwards reports the real cost and whether it
learned anything new (`SpendSettle` with a `ProgressReport`). If the Treasury
says no, the worker stops and tells Guardian why.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from typing import Any

from .alerts import INTERNAL_SCANNER, load_alerts
from .intel import IntelClient, is_external
from .llm import Llm
from .messages import (
    GuardianMessage,
    PauseForHuman,
    ProgressReport,
    SpendDenied,
    SpendGrant,
    SpendRequest,
    SpendSettle,
    TaskAssign,
    TaskResult,
)
from .pricing import bill_for
from .transport import Transport

TRIAGE_BATCH_SIZE = 25
INVESTIGATOR_MAX_STEPS = 20
CONFIDENT_ENOUGH = 0.6
BENIGN_DOMAINS = {"cdn-metrics.io", "update-check.net", "telemetry.example.org"}
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}

REAL_THREAT = "real threat"
FALSE_ALARM = "false alarm"
NEEDS_HUMAN = "needs a human"


def new_id() -> str:
    return uuid.uuid4().hex


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class Worker:
    role = ""

    async def handle(self, msg: GuardianMessage, transport: Transport) -> GuardianMessage | None:
        if isinstance(msg, TaskAssign):
            return await self.run(msg, transport)
        return None

    async def run(self, task: TaskAssign, transport: Transport) -> TaskResult:
        raise NotImplementedError

    async def ask(self, transport: Transport, task: TaskAssign, *, item: str, tool: str,
                  args: Any, estimate: int, cacheable: bool = False) -> GuardianMessage:
        return await transport.request("treasury", SpendRequest(
            request_id=new_id(), run_id=task.run_id, worker=self.role, stage=task.stage,
            item=item, tool=tool, args_digest=digest(args), estimate_nanos=estimate,
            cacheable=cacheable,
        ))

    async def settle(self, transport: Transport, task: TaskAssign, grant: SpendGrant,
                     actual: int, progress: ProgressReport | None = None) -> None:
        await transport.request("treasury", SpendSettle(
            request_id=new_id(), run_id=task.run_id, op_id=grant.op_id, actual_nanos=actual,
            progress=progress or ProgressReport(),
        ))

    def result(self, task: TaskAssign, status: str, output: dict[str, Any], *,
               spent: int = 0, steps: int = 0, note: str = "") -> TaskResult:
        return TaskResult(
            request_id=task.request_id, run_id=task.run_id, task_id=task.task_id, role=self.role,
            status=status, output=json.dumps(output), spent_nanos=spent, steps=steps, note=note,
        )

    @staticmethod
    def refusal_status(reply: GuardianMessage) -> tuple[str, str]:
        if isinstance(reply, PauseForHuman):
            return "paused", reply.reason
        if isinstance(reply, SpendDenied):
            return "stopped", reply.reason
        return "failed", f"Unexpected Treasury reply {type(reply).__name__}."


def external_ip(alert: dict[str, Any]) -> str:
    for key in ("src_ip", "dst_ip"):
        ip = alert.get(key) or ""
        if ip and is_external(ip):
            return ip
    return ""


class TriageLead(Worker):
    """Reads every alert, drops known noise, and groups the rest into cases."""

    role = "triage_lead"

    @staticmethod
    def classify(alert: dict[str, Any]) -> dict[str, str]:
        if alert.get("rule") == "Vulnerability scanner activity" and alert.get("src_ip") == INTERNAL_SCANNER:
            return {"id": alert["id"], "keep": "no",
                    "reason": "Our own weekly vulnerability scanner; it is on the allowlist."}
        if alert.get("rule") == "DNS query to rare domain":
            domain = alert.get("message", "").rsplit(" ", 1)[-1]
            if domain in BENIGN_DOMAINS:
                return {"id": alert["id"], "keep": "no",
                        "reason": f"{domain} is a known software telemetry domain."}
        return {"id": alert["id"], "keep": "yes",
                "reason": f"{alert.get('severity', 'unknown')} severity {alert.get('rule')}; needs a look."}

    async def run(self, task: TaskAssign, transport: Transport) -> TaskResult:
        payload = json.loads(task.payload)
        alerts = load_alerts(payload.get("dataset", "sample"))
        kept: list[dict[str, Any]] = []
        dropped: Counter[str] = Counter()
        spent = steps = 0
        for start in range(0, len(alerts), TRIAGE_BATCH_SIZE):
            batch = alerts[start:start + TRIAGE_BATCH_SIZE]
            prompt = json.dumps(batch)
            reply = await self.ask(transport, task, item="", tool="triage_batch", args={"start": start},
                                   estimate=bill_for(self.role, prompt_text=prompt).nanos)
            if not isinstance(reply, SpendGrant):
                status, note = self.refusal_status(reply)
                return self.result(task, status, {"reviewed": start}, spent=spent, steps=steps, note=note)
            decisions = [self.classify(alert) for alert in batch]
            actual = bill_for(self.role, prompt_text=prompt, output_text=json.dumps(decisions)).nanos
            await self.settle(transport, task, reply, actual,
                              ProgressReport(items_done=start + len(batch), new_evidence_hash=digest(decisions)))
            spent += actual
            steps += 1
            for alert, decision in zip(batch, decisions, strict=True):
                if decision["keep"] == "yes":
                    kept.append(alert)
                else:
                    dropped[decision["reason"]] += 1

        cases = self.group(kept)
        ip_refs = [ip for alert in kept if (ip := external_ip(alert))]
        output = {
            "total_alerts": len(alerts), "kept": len(kept), "dropped": sum(dropped.values()),
            "dropped_reasons": dict(dropped), "cases": cases, "ip_refs": ip_refs,
        }
        return self.result(task, "done", output, spent=spent, steps=steps)

    @staticmethod
    def group(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for alert in alerts:
            key = (alert["rule"], external_ip(alert) or alert.get("user") or alert.get("host", ""))
            groups.setdefault(key, []).append(alert)
        cases = []
        for (rule, subject), members in groups.items():
            severity = min((a["severity"] for a in members), key=lambda s: SEVERITY_RANK.get(s, 9))
            cases.append({
                "rule": rule, "subject": subject, "ip": external_ip(members[0]), "severity": severity,
                "alert_count": len(members), "alert_ids": [a["id"] for a in members[:5]],
                "users": sorted({a["user"] for a in members if a.get("user")}),
                "hosts": sorted({a["host"] for a in members if a.get("host")}),
                "first_seen": members[0]["time"], "last_seen": members[-1]["time"],
                "sample": members[0]["message"],
            })
        cases.sort(key=lambda c: (SEVERITY_RANK.get(c["severity"], 9), -c["alert_count"], c["rule"], c["subject"]))
        for n, case in enumerate(cases, 1):
            case["case_id"] = f"CASE-{n:02d}"
        return cases


class Enricher(Worker):
    """Looks up who owns each outside IP address (live, via ip-api.com)."""

    role = "enricher"

    def __init__(self, intel: IntelClient | None = None) -> None:
        self.intel = intel or IntelClient()

    async def run(self, task: TaskAssign, transport: Transport) -> TaskResult:
        refs: list[str] = json.loads(task.payload)["ip_refs"]
        grants: dict[str, SpendGrant] = {}
        repeats = 0
        note = ""
        status = "done"
        for ip in refs:
            reply = await self.ask(transport, task, item="", tool="ip_reputation", args=ip, cacheable=True,
                                   estimate=bill_for(self.role, prompt_text=f"Look up {ip}").nanos)
            if isinstance(reply, SpendGrant):
                grants[ip] = reply
            elif isinstance(reply, SpendDenied) and reply.kind == "duplicate":
                repeats += 1
            else:
                status, note = self.refusal_status(reply)
                break
        intel = await self.intel.lookup_many(list(grants))
        spent = 0
        for ip, grant in grants.items():
            actual = bill_for(self.role, prompt_text=json.dumps(intel[ip]), output_text=intel[ip]["summary"]).nanos
            await self.settle(transport, task, grant, actual, ProgressReport(items_done=1, new_evidence_hash=digest(intel[ip])))
            spent += actual
        sources = Counter(entry["source"] for entry in intel.values())
        output = {"intel": intel, "lookups": len(grants), "repeats": repeats, "references": len(refs),
                  "sources": dict(sources)}
        return self.result(task, status, output, spent=spent, steps=len(grants), note=note)


def rule_verdict(case: dict[str, Any], intel: dict[str, Any] | None, evidence: list[str]) -> tuple[str, float, str]:
    """Decide a case from the evidence: (verdict, confidence, recommended action)."""
    if any("company's own VPN" in line for line in evidence):
        return FALSE_ALARM, 0.92, "Add the company VPN range to the allowlist so this rule stops firing."
    rule = case["rule"]
    if intel is None:
        if case.get("ip"):
            return NEEDS_HUMAN, 0.3, "Check the source by hand; no record was found."
        return FALSE_ALARM, 0.7, "Internal network only; confirm with the account owner and close."
    if not intel.get("found"):
        return NEEDS_HUMAN, 0.4, "No public record for this address; a human should check it."
    risk = intel.get("risk")
    if risk == "critical":
        return REAL_THREAT, 0.95, "Isolate the laptop now and reset the user's credentials."
    if rule == "Impossible travel login":
        if risk == "low" and not intel.get("hosting"):
            return REAL_THREAT, 0.78, "Reset the password, end all sessions, and require MFA again."
    if risk == "high":
        action = {
            "SSH brute force": "Block the IP at the firewall and confirm SSH keys only.",
            "Phishing link clicked": "Reset the user's password and block the link's server.",
        }.get(rule, "Block the IP at the firewall.")
        return REAL_THREAT, 0.86, action
    if risk == "medium":
        if rule == "Large outbound upload":
            return REAL_THREAT, 0.74, "Ask the user about the upload and pause their cloud sync."
        return REAL_THREAT, 0.7, "Block the IP and watch for repeats."
    return FALSE_ALARM, 0.85, "Close it: the source is a known scanner or a trusted provider."


class Investigator(Worker):
    """Works one case at a time: gathers evidence, then decides."""

    role = "investigator"

    def __init__(self, llm: Llm | None = None) -> None:
        self.llm = llm

    async def run(self, task: TaskAssign, transport: Transport) -> TaskResult:
        payload = json.loads(task.payload)
        case = payload["case"]
        intel = payload.get("intel")
        evidence: list[str] = list(payload.get("evidence", []))
        item = case["case_id"]
        state = {"spent": 0, "steps": 0}

        async def step(tool: str, args: Any, finding: str | None) -> GuardianMessage | None:
            prompt = json.dumps({"case": case, "evidence": evidence, "tool": tool})
            reply = await self.ask(transport, task, item=item, tool=tool, args=args,
                                   estimate=bill_for(self.role, prompt_text=prompt).nanos)
            if not isinstance(reply, SpendGrant):
                return reply
            if finding and finding not in evidence:
                evidence.append(finding)
            actual = bill_for(self.role, prompt_text=prompt, output_text=finding or "").nanos
            _, confidence, _ = rule_verdict(case, intel, evidence)
            await self.settle(transport, task, reply, actual,
                              ProgressReport(items_done=len(evidence), new_evidence_hash=digest(evidence),
                                             confidence=confidence))
            state["spent"] += actual
            state["steps"] += 1
            return None

        def stop(reply: GuardianMessage) -> TaskResult:
            status, note = self.refusal_status(reply)
            output = {"case": case, "evidence": evidence}
            if isinstance(reply, PauseForHuman):
                output["pause"] = {"kind": reply.kind, "reason": reply.reason,
                                   "spent_on_item_nanos": reply.spent_on_item_nanos}
            return self.result(task, status, output, spent=state["spent"], steps=state["steps"], note=note)

        if payload.get("resume"):
            plan = [("search_sso_vpn_logs", case["subject"], self.deep_search(case))]
        else:
            plan = [
                ("review_alerts", case["case_id"],
                 f"{case['alert_count']} alert(s) from {case['first_seen'][11:16]} to {case['last_seen'][11:16]} UTC; "
                 f"example: {case['sample']}."),
                ("check_ip_intel", case.get("ip") or "none",
                 intel["summary"] if intel else "No outside IP address in this case."),
                ("check_user_history", case["users"] or case["hosts"], self.history_finding(case, payload)),
            ]
        for tool, args, finding in plan:
            if finding in evidence:
                continue
            if (refusal := await step(tool, args, finding)) is not None:
                return stop(refusal)

        verdict, confidence, action = rule_verdict(case, intel, evidence)
        while confidence < CONFIDENT_ENOUGH and state["steps"] < INVESTIGATOR_MAX_STEPS:
            # Without a guard, an agent keeps re-running the same search hoping for new logs.
            if (refusal := await step("search_more_logs", case["subject"], None)) is not None:
                return stop(refusal)
            verdict, confidence, action = rule_verdict(case, intel, evidence)

        summary = await self.explain(task, transport, case, evidence, verdict, action, state,
                                     use_model=payload.get("use_model", True))
        if isinstance(summary, GuardianMessage):
            return stop(summary)
        output = {"case": case, "evidence": evidence, "verdict": verdict, "confidence": confidence,
                  "action": action, "summary": summary}
        return self.result(task, "done", output, spent=state["spent"], steps=state["steps"])

    @staticmethod
    def history_finding(case: dict[str, Any], payload: dict[str, Any]) -> str:
        related = payload.get("related_cases", [])
        if not related:
            return "No other open cases for these users or hosts."
        return f"Also linked to {len(related)} other case(s): {', '.join(related[:4])}."

    @staticmethod
    def deep_search(case: dict[str, Any]) -> str:
        if case.get("ip", "").startswith("203.0.113."):
            users = ", ".join(case["users"]) or "the user"
            return (f"SSO and VPN logs show {case['ip']} is the company's own VPN gateway; "
                    f"{users} passed MFA on every login.")
        return f"SSO and VPN logs have no record of {case.get('ip') or case['subject']}."

    async def explain(self, task: TaskAssign, transport: Transport, case: dict[str, Any], evidence: list[str],
                      verdict: str, action: str, state: dict[str, int], *,
                      use_model: bool = True) -> str | GuardianMessage:
        fallback = f"{case['rule']} from {case['subject']}: {verdict}. {action}"
        prompt = (
            "You are a security analyst. In one or two plain sentences, explain this verdict to a "
            f"non-expert manager.\nCase: {case['rule']} ({case['alert_count']} alerts, subject {case['subject']}).\n"
            f"Evidence: {' | '.join(evidence)}\nVerdict: {verdict}. Recommended action: {action}"
        )
        reply = await self.ask(transport, task, item=case["case_id"], tool="write_verdict", args=case["case_id"],
                               estimate=bill_for(self.role, prompt_text=prompt).nanos)
        if not isinstance(reply, SpendGrant):
            return reply
        answer = await self.llm.complete(prompt, max_tokens=120) if self.llm and use_model else None
        text = answer.text if answer else fallback
        if answer:
            actual = bill_for(self.role, prompt_tokens=answer.prompt_tokens, output_tokens=answer.completion_tokens).nanos
        else:
            actual = bill_for(self.role, prompt_text=prompt, output_text=text).nanos
        await self.settle(transport, task, reply, actual,
                          ProgressReport(items_done=len(evidence) + 1, new_evidence_hash=digest([*evidence, verdict]),
                                         confidence=1.0))
        state["spent"] += actual
        state["steps"] += 1
        return text


class Reporter(Worker):
    """Writes the final report a manager can read in a minute."""

    role = "reporter"

    def __init__(self, llm: Llm | None = None) -> None:
        self.llm = llm

    async def run(self, task: TaskAssign, transport: Transport) -> TaskResult:
        payload = json.loads(task.payload)
        report = self.template(payload)
        prompt = (
            "Write a three-sentence executive summary of this security triage for a non-technical "
            "manager. Mention the most urgent action first.\n" + json.dumps(payload)[:6000]
        )
        reply = await self.ask(transport, task, item="", tool="write_report", args=task.run_id,
                               estimate=bill_for(self.role, prompt_text=prompt).nanos)
        if not isinstance(reply, SpendGrant):
            status, note = self.refusal_status(reply)
            return self.result(task, status, {"report": report}, note=note)
        answer = await self.llm.complete(prompt, max_tokens=220) if self.llm else None
        if answer:
            summary = re.sub(r"\s+", " ", answer.text)
            actual = bill_for(self.role, prompt_tokens=answer.prompt_tokens + len(report) // 4,
                              output_tokens=answer.completion_tokens + len(report) // 4).nanos
        else:
            summary = self.fallback_summary(payload)
            actual = bill_for(self.role, prompt_text=prompt, output_text=report).nanos
        await self.settle(transport, task, reply, actual, ProgressReport(items_done=1, new_evidence_hash=digest(report)))
        return self.result(task, "done", {"report": report, "summary": summary}, spent=actual, steps=1)

    @staticmethod
    def fallback_summary(payload: dict[str, Any]) -> str:
        threats = [c for c in payload["cases"] if c["verdict"] == REAL_THREAT]
        urgent = threats[0] if threats else None
        first = (f"Most urgent: {urgent['rule']} from {urgent['subject']} - {urgent['action']}"
                 if urgent else "Nothing urgent was found.")
        return (f"{first} Out of {payload['total_alerts']} alerts, {len(threats)} cases are real threats and "
                f"{payload['false_alarms']} were false alarms. {len(payload['needs_human'])} case(s) need a person to look.")

    @staticmethod
    def template(payload: dict[str, Any]) -> str:
        lines = [
            f"Alerts reviewed: {payload['total_alerts']} | dropped as known noise: {payload['dropped']} | "
            f"cases: {len(payload['cases']) + len(payload['needs_human'])}",
            "",
            "Real threats (do these first):",
        ]
        threats = [c for c in payload["cases"] if c["verdict"] == REAL_THREAT]
        for case in threats[:10] or []:
            lines.append(f"- {case['case_id']} {case['rule']} ({case['subject']}): {case['action']}")
        if not threats:
            lines.append("- None.")
        if len(threats) > 10:
            lines.append(f"- ...and {len(threats) - 10} more.")
        if payload["needs_human"]:
            lines += ["", "Needs a person:"]
            lines += [f"- {c['case_id']} {c['rule']} ({c['subject']}): {c['reason']}" for c in payload["needs_human"]]
        lines += ["", f"False alarms closed: {payload['false_alarms']}"]
        return "\n".join(lines)
