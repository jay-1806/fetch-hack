# Guardian: submission details (SJSU Fetch-a-thon 2026)

Everything the [HackPack](https://www.fetch.ai/events/hackathons/sjsu-fetch-a-thon-2026-lwmhcc0qbwrsaef/hackpack)
asks for, ready to copy into the ASI:One submission agent.

## Project

**Name:** Guardian

**One line:** The CFO for AI agent teams. Hire a team of AI agents with a hard
budget; money follows progress, stuck agents get cut off, and you get back what
wasn't spent.

**Track / challenge:** Build an AI Agent That Gets Hired (ASI:One Agent Challenge)

**GitHub (public):** https://github.com/jay-1806/fetch-hack

**Guardian on Agentverse:** https://agentverse.ai/agents/details/agent1q0wqncuzq4g2wujmtsmuclt0cf50y56w3yhggmcm0ekyh5mucuff2xr5ffj/profile
(handle `guardian-cfo`)

**Guardian address:** `agent1q0wqncuzq4g2wujmtsmuclt0cf50y56w3yhggmcm0ekyh5mucuff2xr5ffj`

**Demo video (3:26):** _paste the YouTube or Drive link here_

**Shared ASI:One conversation:** _paste the share link of your ASI:One chat with Guardian here_

## The problem

Companies are starting to hire teams of AI agents to do real work, such as
sorting security alerts, investigating incidents, or fixing tickets. Nobody
manages the money those agents spend. An agent that gets stuck keeps paying for
the same failed attempt. Agents pay again and again for lookups they already
did. The bill grows with no one in charge, so teams either cap usage so tightly
the work doesn't get done, or they overspend.

## Why someone would hire Guardian

- **A hard budget you can trust.** Every paid step reserves money first and
  settles at the real cost. A run can never spend more than you approved
  without asking you.
- **Money follows progress.** Stages that finish under budget pass the
  leftover money to the work that needs it. Agents that stop making progress
  (2 paid tries in a row with nothing new) lose their funding, and Guardian asks
  you whether to add money, hand the case to a human, or stop and refund.
- **You get the unspent money back** and a clear bill: who spent what, what
  was refunded, and what Guardian saved.
- **It does the job, not just the chat.** For security triage, a team of four
  agents reads 400 SIEM alerts, drops the noise, groups them into 42 cases,
  looks up every outside IP live, decides which cases are real threats, and
  writes a one-minute report with the most urgent actions first.

On the sample data, one run costs $28.92 of a $44 budget, refunds $15.08, and
saves $23.47 compared with the same work without Guardian: 274 repeat lookups
are free, and 4 stuck agents are cut off. At 50 runs a day, that is about
$35,000 a month. Costs are priced at enterprise model rates ($15 / $75 per
million input / output tokens) from real token counts.

## How to use it in ASI:One

1. Open [ASI:One](https://asi1.ai) and search for **Guardian**, or mention its address.
2. Say *"Triage today's security alerts, keep it under $40"*.
3. Approve the plan on the card (or say "make it $30").
4. When some cases get stuck, choose on the pause card: **Add $1.00 each**,
   **Flag for a human**, or **Stop & refund** (or reply 1, 2 or 3).
5. Read the report and the final bill card.

Faster version: *"Triage today's security alerts under $40 and start now"*
skips the plan step. A whole run takes about 15 seconds.

## Agents

All six are registered on Agentverse, each with a profile, avatar, banner and
README. They run together as one service on Render and talk to each other with
typed uagents messages.

| Agent | Handle | Address | Job |
| --- | --- | --- | --- |
| Guardian | `guardian-cfo` | `agent1q0wqncuzq4g2wujmtsmuclt0cf50y56w3yhggmcm0ekyh5mucuff2xr5ffj` | Talks to you in ASI:One, plans, hires the team, shows the cards, sends the report and bill |
| Guardian Treasury | `guardian-treasury` | `agent1qgjkez8jlaj202m7vkxap39376du264hkq9clftkf0eytv04rpn3v2x4ych` | Holds the money and enforces the five rules; every worker asks it before spending |
| Guardian Triage Lead | `guardian-triage-lead` | `agent1qwac4tvp0t33jnr9ekwm4s5700f4wrw2ueuk3q9umd5a4djwdnhxuv937xj` | Reads every alert, drops known noise, groups the rest into cases |
| Guardian Enricher | `guardian-enricher` | `agent1qv52j4d87r299qk88aj2qy2zu488fh5w9r5k66r2qwzeuqt54eupzuut348` | Looks up who owns each outside IP (live ip-api.com) |
| Guardian Investigator | `guardian-investigator` | `agent1qwee88n6x0534lmakhw55xks8xpcsuj40hy6tedww6w8xfdpq8835qsprww` | Decides whether each case is a real threat; asi1-mini explains the most severe ones |
| Guardian Reporter | `guardian-reporter` | `agent1qf9yjt67ykpvqw47va6y0yhpkn7s3lttl5kmer6984st6hmcr37a6afghzw` | Writes the one-minute report (asi1-mini) |

## Fetch.ai technology used

- **Agentverse:** six registered agents with public profiles, registered from
  code at startup (no Inspector clicks), connected through mailboxes.
- **Agent Chat Protocol:** Guardian handles chat messages and acknowledgements
  from ASI:One, and the whole workflow works in plain English.
- **ASI:One Interactive Cards:** a review card to approve the plan, a detail
  card with three choices when cases get stuck, and a custom final bill card.
  Numbered replies work as a fallback.
- **Multi-agent orchestration:** Guardian hires four specialist workers;
  the Treasury agent approves or refuses every spend request.
- **asi1-mini:** writes the case explanations and the manager report, billed
  from the real token usage.

## Real-world integrations and reliability

- Live IP owner lookups from ip-api.com (with a built-in fallback if the service is down).
- SQLite ledger that reserves money before each step and settles after it, so
  money is never spent twice, even on retries.
- If an asi1-mini call fails, the agent uses a written fallback and the run continues.
- Guardian asks before going over budget, and when cases stop making progress.
- Always on: hosted on Render with a keep-alive, and 55 automated tests
  (`uv run --locked python -m unittest discover -s tests`).

## What's next

Security alert triage is the first job (the first "playbook"). The same Treasury can guard
any agent team. Planned next: Stripe payments and refunds through the Fetch.ai
Payment Protocol, an incident root-cause playbook that funds the hypotheses
that are working, a refund-queue playbook, and the original Fetch Hack ticket
workflow (also in this repository) as a playbook.

## Checklist before you submit

- [x] Agents registered on Agentverse (6 of 6, with profiles)
- [x] Agent Chat Protocol, usable in ASI:One without a custom frontend
- [x] Public GitHub repo with run and test instructions
- [x] README with agent names, addresses, and the innovationlab and hackathon badges
- [x] Demo video, 3–5 minutes (3:26, AI voice, subtitles): `guardian-demo.mp4` and `guardian-demo.srt`
- [ ] Optional but recommended: record your own ASI:One run and rebuild the video with it (`video/README.md`)
- [ ] Upload the video (YouTube "unlisted" works) and paste the link above
- [ ] Share your ASI:One conversation with Guardian and paste the link above
- [ ] Submit through the ASI:One submission agent on the
      [festival dashboard](https://asi1.ai/festival/sjsu-fetchathon/dashboard)
