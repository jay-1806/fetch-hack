"""Register Guardian's agents on Agentverse without the browser Inspector.

Follows the Fetch.ai programmatic registration flow: each agent runs with a
mailbox, and `register_chat_agent` / `register_agent` prove ownership with the
agent's seed and an Agentverse API key. After that, ASI:One can reach
Guardian through its Agentverse mailbox from anywhere.
"""

from __future__ import annotations

import logging

from uagents import Agent
from uagents_core.config import AgentverseConfig
from uagents_core.utils.registration import (
    AgentverseRegistrationRequest,
    AgentverseRequestError,
    RegistrationRequestCredentials,
    register_agent,
    register_chat_agent,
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
            if role == "guardian":
                register_chat_agent(
                    "Guardian",
                    endpoint_for(agent),
                    active=True,
                    credentials=credentials,
                    description=GUARDIAN_DESCRIPTION,
                    readme=GUARDIAN_README,
                    starter_prompts=STARTER_PROMPTS,
                    metadata={"categories": ["finance", "security"], "is_public": "True"},
                )
            else:
                protocols = list(agent.protocols) or [agent._protocol.digest]
                register_agent(
                    AgentverseRegistrationRequest(
                        name=f"Guardian {AGENT_NAMES[role]}",
                        endpoint=endpoint_for(agent),
                        protocols=protocols,
                        active=True,
                        description=agent._description or "",
                    ),
                    AgentverseConfig(),
                    credentials,
                )
            results[role] = True
            logger.info("Registered %s on Agentverse (%s)", AGENT_NAMES[role], agent.address)
        except (AgentverseRequestError, ValueError) as exc:
            results[role] = False
            logger.error("Could not register %s on Agentverse: %s", AGENT_NAMES[role], exc)
    return results
