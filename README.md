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
