"""Playbooks: a team of agents, the order they work in, and how money is split.

Guardian quotes a playbook before it runs: it looks at the actual input (for
security triage, the alert export), estimates every paid step at enterprise
model rates, and suggests a budget cap with some headroom.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from ..metered import NANOS_PER_DOLLAR
from .alerts import SAMPLE_DATASET, load_alerts
from .pricing import bill_for, dollars_to_nanos
from .workers import TRIAGE_BATCH_SIZE, TriageLead, external_ip

RESERVE_SHARE = 0.10
CAP_HEADROOM = 1.15
INVESTIGATION_STEPS_PER_CASE = 4


@dataclass(frozen=True, slots=True)
class TeamMember:
    role: str
    name: str
    job: str


@dataclass(frozen=True, slots=True)
class Stage:
    name: str
    role: str
    label: str


@dataclass(frozen=True, slots=True)
class Playbook:
    key: str
    title: str
    pitch: str
    team: tuple[TeamMember, ...]
    stages: tuple[Stage, ...]
    item_label: str
    item_cap_nanos: int
    leftover_to: str
    capped_stages: tuple[str, ...]
    budget_pattern: str


SECURITY_TRIAGE = Playbook(
    key="security_triage",
    title="Security alert triage",
    pitch="Sort a day of SIEM alerts, check every outside IP, investigate real cases, and get a short report.",
    team=(
        TeamMember("triage_lead", "Triage Lead", "reads every alert, drops known noise, groups the rest into cases"),
        TeamMember("enricher", "Enricher", "looks up who owns each outside IP (live lookups)"),
        TeamMember("investigator", "Investigator", "gathers evidence on each case and decides if it is real"),
        TeamMember("reporter", "Reporter", "writes a one-minute report with the actions to take"),
    ),
    stages=(
        Stage("triage", "triage_lead", "Triage"),
        Stage("enrichment", "enricher", "Enrichment"),
        Stage("investigation", "investigator", "Investigation"),
        Stage("reporting", "reporter", "Reporting"),
    ),
    item_label="case",
    item_cap_nanos=dollars_to_nanos("1.50"),
    leftover_to="investigation",
    capped_stages=("investigation",),
    budget_pattern="Shared pool with a cap per case; leftover money flows to Investigation; repeat lookups are free.",
)

PLAYBOOKS = {SECURITY_TRIAGE.key: SECURITY_TRIAGE}


@dataclass
class Quote:
    playbook: Playbook
    dataset: str
    stage_estimates: dict[str, int]
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def estimate_nanos(self) -> int:
        return sum(self.stage_estimates.values())

    @property
    def suggested_cap_nanos(self) -> int:
        dollars = math.ceil(self.estimate_nanos * CAP_HEADROOM / NANOS_PER_DOLLAR)
        return max(dollars, 1) * NANOS_PER_DOLLAR

    def allocations(self, cap_nanos: int) -> dict[str, Any]:
        reserve = int(cap_nanos * RESERVE_SHARE)
        spendable = cap_nanos - reserve
        total = self.estimate_nanos or 1
        stages = {name: spendable * est // total for name, est in self.stage_estimates.items()}
        return {"stages": stages, "reserve": cap_nanos - sum(stages.values()),
                "capped_stages": list(self.playbook.capped_stages)}


def quote_security_triage(dataset: str = SAMPLE_DATASET) -> Quote:
    alerts = load_alerts(dataset)
    triage = 0
    for start in range(0, len(alerts), TRIAGE_BATCH_SIZE):
        triage += bill_for("triage_lead", prompt_text=json.dumps(alerts[start:start + TRIAGE_BATCH_SIZE])).nanos
    kept = [a for a in alerts if TriageLead.classify(a)["keep"] == "yes"]
    cases = TriageLead.group(kept)
    unique_ips = {ip for a in kept if (ip := external_ip(a))}
    enrichment = len(unique_ips) * bill_for("enricher", prompt_text="Look up 255.255.255.255").nanos
    case_prompt = "x" * 1600
    investigation = len(cases) * INVESTIGATION_STEPS_PER_CASE * bill_for("investigator", prompt_text=case_prompt).nanos
    reporting = bill_for("reporter", prompt_text="x" * 6000).nanos
    return Quote(
        playbook=SECURITY_TRIAGE,
        dataset=dataset,
        stage_estimates={"triage": triage, "enrichment": enrichment,
                         "investigation": investigation, "reporting": reporting},
        facts={"alerts": len(alerts), "expected_cases": len(cases), "unique_ips": len(unique_ips)},
    )
