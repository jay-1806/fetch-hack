"""Register Guardian's agents on Agentverse without the browser Inspector.

Follows the Fetch.ai programmatic registration flow: each agent runs with a
mailbox, and `register_chat_agent` / `register_agent` prove ownership with the
agent's seed and an Agentverse API key. After that, ASI:One can reach
Guardian through its Agentverse mailbox from anywhere.
"""

from __future__ import annotations

import logging
import os

from uagents import Agent
from uagents_core.config import AgentverseConfig
from uagents_core.contrib.protocols.chat import chat_protocol_spec
from uagents_core.protocol import ProtocolSpecification
from uagents_core.utils.registration import (
    AgentverseRegistrationRequest,
    AgentverseRequestError,
    RegistrationRequestCredentials,
    register_agent,
)

from .team import AGENT_NAMES

logger = logging.getLogger(__name__)

GUARDIAN_DESCRIPTION = (
    "The CFO for AI agent teams. Give Guardian a job and a budget in plain English; it hires a team "
    "of agents, pays them only while they make progress, cuts off stuck agents, and refunds what is "
    "not spent."
)

GUARDIAN_README = """# Guardian: the CFO for AI agent teams

![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

Hire a team of AI agents with a hard budget. Money follows progress: stuck agents
get cut off, productive ones get funded, and you get back what wasn't spent.

## What you can ask
- "Triage today's security alerts"
- "Check our SIEM alerts, keep it under $30"
- "Triage today's security alerts under $40 and start now" (skips the plan check)

Guardian shows you a plan and a budget, runs the team when you approve, posts
progress, asks you when a case gets stuck, and ends with a report and a final bill.

## The team
- **Treasury**: holds the money; hard cap, stage budgets, per-case cap, loop breaker, free repeat lookups.
- **Triage Lead**: reads every alert, drops known noise, groups the rest into cases.
- **Enricher**: looks up who owns each outside IP (live lookups).
- **Investigator**: gathers evidence and decides if each case is a real threat (asi1-mini).
- **Reporter**: writes a one-minute report with the most urgent actions first (asi1-mini).

Costs are priced at enterprise model rates ($15 / $75 per million input / output tokens).
"""

BADGES = """![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)"""

WORKER_READMES = {
    "treasury": ("Treasury", """Holds the money for every Guardian run and enforces five rules before any
agent may spend:

- **Hard cap**: a run can never spend more than the budget the person approved.
- **Stage budgets**: each stage gets a slice; leftovers flow to the next stage, and a reserve tops up stages that run short.
- **Per-case cap**: no single case may cost more than $1.50 without asking a human.
- **Loop breaker**: after 2 paid tries in a row with no new evidence, the case is paused and the person decides.
- **Free repeat lookups**: the same lookup is never paid for twice.

Workers send a spend request before every paid step and settle the real cost afterwards."""),
    "triage_lead": ("Triage Lead", """Reads every SIEM alert in batches, drops known noise (our own vulnerability
scanner, known software telemetry domains), and groups the rest into cases by rule and
source. Asks the Treasury before reading each batch."""),
    "enricher": ("Enricher", """Looks up who owns every outside IP address in the cases, using live ip-api.com
batch lookups (with a built-in fallback). Repeat lookups are refused by the Treasury and
answered from cache for free."""),
    "investigator": ("Investigator", """Works each security case: reviews the alerts, checks the IP owner, checks
the user's other open cases, and decides whether it is a real threat, a false alarm, or needs a
human. The most severe cases get a plain-language explanation written with asi1-mini. If a
case stops making progress, the Treasury cuts off its funding and Guardian asks the person."""),
    "reporter": ("Reporter", """Writes the final report a manager can read in a minute: the most urgent action
first (summary by asi1-mini), then real threats, cases for a human, and false alarms closed."""),
}

HANDLES = {
    "guardian": "guardian-cfo",
    "treasury": "guardian-treasury",
    "triage_lead": "guardian-triage-lead",
    "enricher": "guardian-enricher",
    "investigator": "guardian-investigator",
    "reporter": "guardian-reporter",
}

METADATA = {"categories": ["finance", "security"], "is_public": "True"}


def asset_base() -> str:
    """Where the avatar and banner images live (raw files from this GitHub repo)."""
    if base := os.environ.get("GUARDIAN_ASSET_BASE", "").strip():
        return base.rstrip("/")
    repo = os.environ.get("RENDER_GIT_REPO_SLUG", "").strip() or "jay-1806/fetch-hack"
    return f"https://raw.githubusercontent.com/{repo}/main/assets/agents"


def worker_readme(role: str) -> str:
    name, body = WORKER_READMES[role]
    return (f"# Guardian {name}\n\n{BADGES}\n\n{body}\n\n"
            "Part of **Guardian**, the CFO for AI agent teams. You do not talk to this agent directly: "
            "chat with Guardian in ASI:One and it hires this agent as part of a budgeted team.\n")


def profile_request(role: str, agent: Agent, *, handle: bool = True) -> AgentverseRegistrationRequest:
    base = asset_base()
    if role == "guardian":
        name, description, readme = "Guardian", GUARDIAN_DESCRIPTION, GUARDIAN_README
        protocols = [ProtocolSpecification.compute_digest(chat_protocol_spec.manifest())]
        prompts: list[str] | None = STARTER_PROMPTS
    else:
        name, description, readme = f"Guardian {AGENT_NAMES[role]}", agent._description or "", worker_readme(role)
        protocols = list(agent.protocols) or [agent._protocol.digest]
        prompts = None
    return AgentverseRegistrationRequest(
        name=name,
        endpoint=endpoint_for(agent),
        protocols=protocols,
        active=True,
        description=description,
        readme=readme,
        avatar_url=f"{base}/{role}.png",
        banner_url=f"{base}/{role}-banner.png",
        starter_prompts=prompts,
        handle=HANDLES[role] if handle else None,
        metadata=METADATA,
    )


STARTER_PROMPTS = [
    "Triage today's security alerts",
    "Triage today's security alerts under $40 and start now",
    "Check our SIEM alerts, keep it under $30",
    "What can you do?",
]


def endpoint_for(agent: Agent) -> str:
    if agent._endpoints:
        return agent._endpoints[0].url
    return AgentverseConfig().mailbox_endpoint


def register_team(agents: dict[str, Agent], seed: str, api_key: str) -> dict[str, bool]:
    """Register every agent; returns which ones succeeded. Never raises."""
    results: dict[str, bool] = {}
    for role, agent in agents.items():
        credentials = RegistrationRequestCredentials(agentverse_api_key=api_key, agent_seed_phrase=f"{seed}/{role}")
        try:
            try:
                register_agent(profile_request(role, agent), AgentverseConfig(), credentials)
            except AgentverseRequestError as exc:
                # Most often the handle is taken or not allowed; the profile still matters more.
                logger.warning("Registering %s with handle %s failed (%s); retrying without a handle.",
                               AGENT_NAMES[role], HANDLES[role], exc)
                register_agent(profile_request(role, agent, handle=False), AgentverseConfig(), credentials)
            results[role] = True
            logger.info("Registered %s on Agentverse (%s)", AGENT_NAMES[role], agent.address)
        except (AgentverseRequestError, ValueError) as exc:
            results[role] = False
            logger.error("Could not register %s on Agentverse: %s", AGENT_NAMES[role], exc)
    return results
