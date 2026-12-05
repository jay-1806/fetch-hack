# Guardian: the CFO for AI agent teams

![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

Hire a team of AI agents with a hard budget. Guardian pays agents only while
they make progress. It cuts off agents that get stuck, moves money to the work
that needs it, and refunds whatever is left.

You talk to Guardian in plain English in [ASI:One](https://asi1.ai). You don't
need commands or a custom app.

> **You:** Triage today's security alerts, keep it under $40.
>
> **Guardian:** Here's the plan: 4 agents, 400 alerts, an estimated cost of
> $33.35, and a $40.00 cap. *[Approve / Cancel card]*
>
> ... progress messages as each agent finishes ...
>
> **Guardian:** Paused: 4 cases stopped making progress, so I cut off their
> funding. Give them $1 more each, skip them, or stop? *[decision card]*
>
> **Guardian:** 22 real threats (most urgent first), 20 false alarms closed.
> Final bill: spent $28.92 of $44.00, refunded $15.08. The same work without
> Guardian would have cost about $52.39. *[bill card]*

**Try it now:** open [ASI:One](https://asi1.ai), search for **Guardian** (Agentverse
handle `guardian-cfo`), and say *"Triage today's security alerts under $40 and
start now"*. See [the project writeup](docs/writeup.md), the [submission form answers](docs/submission.md), the [demo video](docs/media/guardian-demo.mp4), and the
[demo video tooling](video/README.md).

### The agents

Each agent is a separate uagent with its own address. They talk to each other
with typed messages.

| Agent | What it does |
| --- | --- |
| **Guardian** | The only agent you talk to. It turns your request into a plan and a budget, runs the team, asks you when a decision is needed, and sends the report and bill. |
| **Treasury** | Holds the money. Workers must ask it before every paid step and report the real cost afterwards. |
| **Triage Lead** | Reads every SIEM alert, drops known noise, and groups the rest into cases. |
| **Enricher** | Looks up who owns each outside IP address, using live [ip-api.com](https://ip-api.com) lookups. |
| **Investigator** | Gathers evidence on each case and decides whether it is a real threat. |
| **Reporter** | Writes a one-minute report that lists the most urgent actions first. |

### Live agents on Agentverse

All six agents are registered on Agentverse, each with its own profile, avatar,
and README. Only Guardian accepts chat from people; the others are hired by Guardian.

| Agent | Handle | Address |
| --- | --- | --- |
| Guardian | `guardian-cfo` | [`agent1q0wqncuzq4g2wujmtsmuclt0cf50y56w3yhggmcm0ekyh5mucuff2xr5ffj`](https://agentverse.ai/agents/details/agent1q0wqncuzq4g2wujmtsmuclt0cf50y56w3yhggmcm0ekyh5mucuff2xr5ffj/profile) |
| Guardian Treasury | `guardian-treasury` | `agent1qgjkez8jlaj202m7vkxap39376du264hkq9clftkf0eytv04rpn3v2x4ych` |
| Guardian Triage Lead | `guardian-triage-lead` | `agent1qwac4tvp0t33jnr9ekwm4s5700f4wrw2ueuk3q9umd5a4djwdnhxuv937xj` |
| Guardian Enricher | `guardian-enricher` | `agent1qv52j4d87r299qk88aj2qy2zu488fh5w9r5k66r2qwzeuqt54eupzuut348` |
| Guardian Investigator | `guardian-investigator` | `agent1qwee88n6x0534lmakhw55xks8xpcsuj40hy6tedww6w8xfdpq8835qsprww` |
| Guardian Reporter | `guardian-reporter` | `agent1qf9yjt67ykpvqw47va6y0yhpkn7s3lttl5kmer6984st6hmcr37a6afghzw` |

These addresses come from the `GUARDIAN_SEED` used on Render. If you run the
agents with a different seed, they get different addresses, which are printed
when the agents start.

### The Treasury's five money rules

1. **Hard cap.** A run never spends more than you approved. Every step reserves
   money in a SQLite ledger first, then settles at the real cost.
2. **Stage budgets.** Each stage gets its own slice of the budget. Leftover
   money from a stage moves to Investigation, where it is needed most. A 10%
   reserve tops up any stage that runs short.
3. **Cap per case.** One case can't spend more than $1.50 without asking you.
4. **Loop breaker.** If two paid attempts in a row find nothing new, the case
   is paused and Guardian asks you what to do.
5. **Free repeats.** The Treasury refuses to pay twice for the same lookup and
   tells the worker to use its cache. On the sample data, this blocks 274
   repeat IP lookups.

Costs come from real token counts: the provider's usage numbers when ASI:One
writes text, and otherwise the actual text each agent reads and writes. These
counts are **priced at enterprise model rates** ($15 / $75 per million input /
output tokens). Each call also includes the standing context an enterprise
agent carries (runbooks, tool definitions, and case history). A typical run on
the sample data costs about $29.

### Run it

Python 3.14 and [uv](https://docs.astral.sh/uv/) are required.

```sh
uv run --locked python -m unittest discover -s tests -v

# Watch a whole conversation in your terminal, no ASI:One needed
uv run --locked python -m fetch_hack.guardian.demo
uv run --locked python -m fetch_hack.guardian.demo --budget 30 --decision skip
uv run --locked python -m fetch_hack.guardian.demo --interactive

# Start all six agents (Guardian, Treasury, and the four workers)
uv run --locked python -m fetch_hack.guardian.agents
```

If `ASI1_API_KEY` is set, the Investigator and Reporter use `asi1-mini` to
write their explanations, and the real token counts are billed. Without it,
they use written rules. Add `--offline` to the demo, or set
`GUARDIAN_OFFLINE_INTEL=1`, to use built-in IP data instead of live lookups. To
triage your own SIEM export, set `GUARDIAN_ALERTS_FILE` to a JSON list of
alerts. Run `python -m fetch_hack.guardian.alerts out.json` to see the
expected format.

### Deploy to Agentverse (always on, via Render)

The agents run as one free Render web service. They connect to Agentverse
through mailboxes and register themselves at startup with your Agentverse API
key, following Fetch.ai's [programmatic registration](https://innovationlab.fetch.ai/resources/docs/agent-creation/uagent-creation)
and [Render](https://innovationlab.fetch.ai/resources/docs/agentverse/deploy-agent-on-agentverse-via-render)
guides. No Inspector clicks are needed.

1. Create an [Agentverse API key](https://innovationlab.fetch.ai/resources/docs/agentverse/agentverse-api-key)
   with write access to agents.
2. In Render, choose **New → Blueprint** and pick this repository. Render
   reads `render.yaml` and builds the `Dockerfile`.
3. When Render asks, paste your `AGENTVERSE_API_KEY` and `ASI1_API_KEY`.
   Render generates `GUARDIAN_SEED` for you; keep it so the addresses never
   change.
4. Open the worker's logs. You should see the six agent addresses and
   `Agentverse registration: 6 of 6 agents registered.`
5. Free services sleep after 15 idle minutes, and ASI:One messages go to the
   mailbox, not to Render, so they won't wake it. The app pings its own
   Render URL every 10 minutes to stay awake (the log shows `Keep-alive:`).
   As a backup, set the repository variable `RENDER_URL` to the service URL;
   the `Keep render awake` GitHub Action then pings it too, once this is on
   the default branch.
6. In ASI:One, search for **Guardian** or @mention its address, then say
   *"Triage today's security alerts"*. For a faster demo, add *"and start now"*
   to skip the plan check; the run then takes about 15 seconds on Render's free
   plan, including one pause for your decision.

The blueprint sets `GUARDIAN_OPEN_ACCESS=1`, so every sender can run jobs
with no limits. To limit usage instead, remove it and set
`GUARDIAN_DEMO_MODE=1`, which allows $100 per run and 5 runs per person
(`GUARDIAN_DEMO_MAX_BUDGET`, `GUARDIAN_DEMO_MAX_RUNS`), or set
`GUARDIAN_ALLOWED_SENDERS`. Say `whoami` to Guardian to see your address.

To run the agents on your own machine instead (free; they stay reachable
while the command runs):

```sh
GUARDIAN_SEED=<private seed> GUARDIAN_MAILBOX=1 GUARDIAN_OPEN_ACCESS=1 \
AGENTVERSE_API_KEY=<key> uv run --locked python -m fetch_hack.guardian.agents
```

Without `AGENTVERSE_API_KEY`, open each agent's Inspector link from the
terminal and choose **Connect → Mailbox**.

Things to try: *"Check our SIEM alerts with a $15 budget"* (Guardian does the
most important work first and asks before going over), then answer the pause
card with *"skip them"* or *"stop and refund"*.

---

## Fetch Hack ticket workflow (the original project)

Guardian is built on Fetch Hack, which is described below. Fetch Hack lets you
set a spending limit on a simulated Jira ticket, review the cost of an agent team's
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

## Real GitHub issue demo

Import real open GitHub issues into `demo.sqlite3` and run a multi-agent workflow to produce an approved patch or open a draft PR in your fork. You supply a standalone repro script (`repro_1336.py`) that prints `REPRODUCED:` and exits nonzero on the baseline, then prints `ACCEPTED:` and exits zero after the fix, plus focused context excerpts (`context_1336.txt`).

Prerequisites include `bwrap`, `ASI1_API_KEY`, and a signed-in `gh` CLI for publishing. You also need a GitHub fork of the target repository before publishing, and `checkout` must be a clean clone whose `HEAD` matches your fork base.

During `work`, two ASI calls share the `--budget` dollar cap, while Hydrogen writes and reviews the fix in separate quota-backed sessions. The workflow runs your repro script and offline upstream unit tests in an isolated copy of `checkout`, writes `solution.diff` and SQLite state in `demo.sqlite3`, and opens a draft PR in your fork only after `PASS`. Omitting `--publish-to` leaves the approved `solution.diff` locally.

```bash
git clone https://github.com/more-itertools/more-itertools.git checkout
gh api "repos/more-itertools/more-itertools/issues?state=open&per_page=100" --paginate --slurp \
  | jq '[.[][] | select(.pull_request | not)]' > issues.json

uv run --locked python -m fetch_hack.repo_demo \
  --repo more-itertools/more-itertools --issues issues.json --db demo.sqlite3 list

uv run --locked python -m fetch_hack.repo_demo \
  --repo more-itertools/more-itertools --issues issues.json --db demo.sqlite3 \
  work 1336 --checkout checkout --budget 0.20 --repro repro_1336.py \
  --context context_1336.txt --file more_itertools/more.py --file tests/test_more.py \
  --patch-out solution.diff --agy "$(command -v agy)" --publish-to YOUR_LOGIN/more-itertools
```

## Agentverse mailbox

Set `ASI1_API_KEY` in the environment and run `uv run --locked python -m fetch_hack.chat`.
For first-time registration, run with a stable private `FETCH_HACK_SEED`,
`FETCH_HACK_ALLOWED_SENDERS=setup`, and mailbox mode off. Open the Inspector
link from the terminal, sign in to Agentverse, and choose **Connect → Mailbox**.
Restart with the same seed and `FETCH_HACK_MAILBOX=1`. Keep the agent running
while using it in ASI:One.

Use `whoami` in ASI:One to identify the signed sender address. Restart with
`FETCH_HACK_ALLOWED_SENDERS` set to the permitted addresses, separated by
commas, before running paid commands. `FETCH_HACK_DB` overrides the default
ledger path. To expose imported GitHub issues inside ASI:One (`list`, `select <N>`,
`budget`, `work`, `history`, `recommend`), also set `FETCH_HACK_REPO_SLUG`,
`FETCH_HACK_REPO_ISSUES`, `FETCH_HACK_REPO_CHECKOUT`, and optionally
`FETCH_HACK_REPO_PUBLISH_TO` and `FETCH_HACK_REPO_ARTIFACTS_DIR`. [Agentverse mailbox setup](https://innovationlab.fetch.ai/resources/docs/agent-creation/uagent-creation#create-a-mailbox-in-agentverse)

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
