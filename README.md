# Fetch Hack

![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

Set a spending limit on a simulated Jira ticket, review the cost of an agent team's
plan, and verify the work and the bill. The **Fetch Hack** agent uses ASI:One
for paid roles and Agent Chat Protocol (ACP) for chat. SQLite stores the budget
ledger and Run History. [GitHub Issues](https://github.com/yash-kalathiya/fetch-hack/issues)
tracks project development.

## Try the workflow

Python 3.14 and [uv](https://docs.astral.sh/uv/) are required. Set `ASI1_API_KEY`
locally to run the live CLI demo with the same command handler as the ACP agent.

```sh
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m fetch_hack.demo
```

In ACP chat, send one command per message.

| Command | What happens |
| --- | --- |
| `list`, then `select OPS-42` | Choose the failing webhook CI ticket. |
| `budget 0.20`, then `work` | Approve a USD ticket cap. Run the itemized Budget Review, research, code, and Delivery Review. |
| `history` | Inspect the latest Work Run, including evidence, patch, and spend. |
| `work stall` | Repeat the same research evidence twice and pause before the next paid action. |
| `plan focused Use the fixture retry contract` | Resume the same Work Run with local research and patch selection, keeping the paid Delivery Review. |
| `plan verified` | Use local patch selection and acceptance checks, with a paid Budget Review if it is still needed. |
| `approve 0.05`, `decline`, or `cancel` | Approve a new total cap when sufficient, stay paused, or end the paused Work Run. |
| `recommend` | Show the measured historical recommendation once five comparable records exist. |
| `run`, then `status` | Run one metered action and inspect the cumulative ticket balance. |

Each paid call reserves up to $0.04722192 and settles in exact USD nanodollars
from provider-reported usage. Worker and budget-supervision roles share the cap.
Unverified charges retain their reservation, even if the Work Run is cancelled.
The coding role selects from bundled candidate patches for the disposable CI
fixture. Delivery Review checks the diff, CI regression, and acceptance tests.
The recommendation uses a local synonym-normalized vector index and cites
structured run costs. It reports typical settled spend separately from the
conservative amount the runner needs to reserve.

See the [submission writeup and demo outline](docs/hackathon-demo.md).

## Local budget ledger CLI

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

## Agentverse mailbox

Set `ASI1_API_KEY` in the environment and run `uv run --locked python -m fetch_hack.chat`.
For an Agentverse mailbox, also set `FETCH_HACK_MAILBOX=1`, a stable private
`FETCH_HACK_SEED`, and `FETCH_HACK_ALLOWED_SENDERS` with permitted ACP sender
addresses separated by commas. Open the local agent's Inspector link, sign in
to Agentverse, and choose **Connect → Mailbox**. Keep the agent running.
Use `whoami` in ASI:One to identify the signed sender address. For initial
registration without an approved sender, use `FETCH_HACK_ALLOWED_SENDERS=setup`.
Restart with the approved addresses before running paid commands. `FETCH_HACK_DB`
overrides the default ledger path. [Agentverse mailbox setup](https://innovationlab.fetch.ai/resources/docs/agent-creation/uagent-creation#create-a-mailbox-in-agentverse)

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
