"""Narration for the Guardian demo video. {marker} tags are not spoken; they mark when visuals appear."""

VOICE = "en-US-AndrewMultilingualNeural"
RATE = "+4%"

SEGMENTS = [
    ("hook", """{s1} AI agents can now do real work, and companies are starting to hire whole teams of them.
{s1b} But nobody is watching the money. {p1} One agent gets stuck and keeps trying the same thing.
{p2} Another pays for the same lookup again and again. {p3} And the bill keeps growing, with no one to say stop."""),

    ("meet", """{m0} Meet Guardian, the CFO for AI agent teams.
{m1} You tell it the job and your budget in plain English, right inside ASI:One.
{m2} Guardian hires a team of specialist agents and holds the money.
{m3} Money follows progress. Agents that make progress get funded, stuck agents get cut off,
and {m4} you get back whatever was not spent."""),

    ("team", """{t0} Under the hood, Guardian is six agents, each registered on Agentverse with its own address.
{t1} Guardian talks to you. {t2} The Treasury holds the wallet, and every worker has to ask the Treasury before it spends a single cent.
{r0} The Treasury enforces five rules: {r1} a hard cap, {r2} a budget for each stage, {r3} a limit per case,
{r4} a loop breaker, {r5} and free repeat lookups.
{w0} Our first job is security alert triage, done by four workers: a Triage Lead, an Enricher, an Investigator, and a Reporter."""),

    ("demo1", """{d0} Let's hire it. {d1} I ask Guardian to triage today's security alerts and keep it under [[$40.|forty dollars.]]
{d2} Guardian replies with a plan card: the team it will hire, an estimated cost of about [[$33,|thirty-three dollars,]] and a hard cap.
{d3} I approve it with one click.
{d4} The Triage Lead reads [[400|four hundred]] alerts, drops the known noise, and groups the rest into [[42|forty-two]] cases.
{d5} The Enricher checks every outside IP address with live lookups.
{d6} [[274|Two hundred seventy-four]] repeat lookups are blocked by the Treasury and answered from cache, for free.
{d7} And money left over from the early steps moves to the investigation."""),

    ("demo2", """{e0} Now the interesting part. {e1} Four cases stop making progress. Two paid tries in a row found nothing new.
{e2} Instead of letting them burn money, the Treasury cuts off their funding, and Guardian asks me what to do.
{e3} I can add a dollar each, flag them for a human analyst, or stop and get a refund.
{e4} I'll give them one more dollar each, for a deeper search."""),

    ("demo3", """{f0} A few seconds later, the job is done. {f1} [[22|Twenty-two]] real threats, with the most urgent action first:
isolate the infected laptops, and block the attacking IP addresses. {f2} [[20|Twenty]] false alarms are closed.
{f3} Then the final bill. {f4} [[$28.92|Twenty-eight dollars]] spent out of [[$44,|forty-four,]] and [[$15.08|fifteen dollars]] refunded to me.
{f5} Guardian saved over [[$23|twenty-three dollars]] on this run alone. {f6} At [[50|fifty]] runs a day, that is about [[$35,000|thirty-five thousand dollars]] a month."""),

    ("tech", """{k0} Everything you just saw runs on Fetch.ai.
{k1} The agents live on Agentverse {k2} and talk over the Agent Chat Protocol.
{k3} The whole workflow happens inside ASI:One, with interactive cards for the plan, the pause, and the bill.
{k4} The [[asi1-mini|A-S-I-one mini]] model writes the explanations and the report, {k5} and the IP lookups are live.
{k6} Guardian is hosted around the clock, and covered by [[55|fifty-five]] automated tests."""),

    ("close", """{c0} Security alert triage is just the first job.
{c1} The same Treasury can guard any agent team: incident investigations, refund queues, or ticket fixing, {c2} with Stripe payments coming next.
{c3} Guardian. Hire AI agents with a hard budget. Money follows progress.
{c4} Find it on ASI:One today."""),
]
