# Use one spending limit per ticket

Parallel agents can independently plan actions that exceed the balance when combined. Route paid worker and budget-control actions through a shared runner that reserves funds against the ticket before dispatch and records actual costs afterward. This also accounts for the cost of supervising the work.

Pause for replanning after two repeated attempts make no progress. When a budget request is too high or execution stalls, the worker gets up to three chances to propose a revised plan. If no feasible plan remains, ask the user for a specific increase and explain why it is needed. Use a feasible cheaper plan supplied by the user and capture it in run history for future tickets.

Report worker and budget-supervision costs separately within the ticket total. The demo uses ASI:One for ticket selection, spending limits, escalation responses, and final results.
