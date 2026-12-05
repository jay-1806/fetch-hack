# Fetch Hack

Track how much agent work can spend on each ticket in a simulated Jira workflow.
The demo uses sample Jira issue keys and keeps budgets in a local SQLite database.
Use GitHub Issues to track development of this project.

```sh
uv run --locked fetch-hack set OPS-42 500
uv run --locked fetch-hack reserve OPS-42 review-1 200
uv run --locked fetch-hack settle OPS-42 review-1 125
uv run --locked fetch-hack status OPS-42
```

Amounts are integer USD cents. The example leaves 375 cents available.
Reserve the maximum expected cost before starting paid work. A reserve response
with `"reservation": "created"` authorizes a new operation. The values
`"existing"` and `"settled"` identify retries, so callers should check the
earlier operation before deciding how to recover. Settle with the actual cost
or use zero if the operation incurred no charge. If the actual cost exceeds
the reservation, the ledger records the full cost and reduces available funds
accordingly.

Use `--db PATH` before the subcommand to select a different ledger.

## Metered ASI:One chat

Set `ASI1_API_KEY` in the environment and run `uv run --locked python -m fetch_hack.chat`.
This starts a local uAgent with the Agent Chat Protocol. For an Agentverse mailbox,
also set `FETCH_HACK_MAILBOX=1` and a stable `FETCH_HACK_SEED`, connect the agent's
mailbox in Agentverse, and set `FETCH_HACK_ALLOWED_SENDERS` to the permitted sender
addresses, separated by commas. `FETCH_HACK_DB` overrides the default ledger path.

In the same chat session, send these commands:

```text
list
select OPS-42
budget 0.05
run
status
```

Budgets are in USD and persist by sender and ticket. Selecting a ticket is
session-local. Each action reserves up to $0.04722192 before sending its fixed
ticket prompt to `asi1-mini`. The reservation uses the published token bounds
and uncached rates. The ledger then records the actual provider-reported cost in
integer nanodollars, accounting for cached input tokens. A charge with missing
usage stays pending under its operation ID so a retry cannot silently spend
the same funds twice. An operator should check provider usage before reconciling
a pending charge.

```sh
uv run --locked python -m unittest discover -s tests
```
