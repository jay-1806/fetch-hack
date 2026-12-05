# Ticket budgeting

Estimate the cost of agent work, track spending during execution, and use completed runs to inform future estimates.

## Language

**Work Ticket**:
A request that describes a task and its acceptance criteria for a worker team. The demo uses simulated Jira issues.

**Budget Request**:
The amount a worker team asks to spend on its plan for a **Work Ticket**. The review agent validates the request before execution.

**Budget Recommendation**:
The budget reviewer's suggested spending amount for a **Work Ticket**, available after five comparable, measured **Work Runs**.

**Budget Review**:
The budget reviewer's check that a **Budget Request** fits the planned work, expected costs, and any user-set spending limit.

**Delivery Review**:
The worker-side reviewer's check that the delivered diagnosis, code, or feature satisfies the **Work Ticket** and that the evidence supports the result.

**Work Run**:
One attempt by a worker team to carry out a **Work Ticket**.

**Run History**:
Records of prior **Work Runs**, including usage, outcomes, problems, lessons, and any lower-cost plan adopted from the user.

## Guardian

**Guardian**:
The only agent the user talks to. It quotes a **Playbook** with a budget cap, runs the team, asks the user to decide when the **Treasury** pauses work, and delivers the report and final bill.

**Treasury**:
The agent that holds a run's money. Workers ask it before every paid step and settle the real cost afterwards. It enforces the hard cap, stage budgets, per-item caps, the loop breaker, and free repeat lookups.

**Playbook**:
A team of worker agents, the order of their stages, and how the budget is split between them. Security alert triage is the first playbook.

**Case**:
A group of related alerts (same rule, same outside IP or user) that the Investigator works as one item with its own spending cap.

**Pause**:
The Treasury's refusal to fund an item further until a human decides: when it found nothing new twice in a row, would pass its cap, or its stage ran out of money.
