import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from uuid import uuid4

import httpx
from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    MetadataContent,
    TextContent,
    chat_protocol_spec,
)

from uagents_core.contrib.protocols.chat.cards import validate_card_payload

from fetch_hack.budget import BudgetLedger
from fetch_hack.guardian.agents import _NoRegistration, build_system
from fetch_hack.guardian.alerts import generate_sample_alerts
from fetch_hack.guardian.cards import Reply
from fetch_hack.guardian.chat import AccessPolicy, GuardianChat, parse_intent
from fetch_hack.guardian.engine import MODEL_EXPLAINED_CASES
from fetch_hack.guardian.intel import IntelClient, assess
from fetch_hack.guardian.llm import Llm, LlmReply
from fetch_hack.guardian.messages import (
    BudgetEvent,
    CloseRun,
    CloseStage,
    OpenRun,
    PauseForHuman,
    ProgressReport,
    ResumeItem,
    SpendDenied,
    SpendGrant,
    SpendRequest,
    SpendSettle,
)
from fetch_hack.guardian.pricing import bill_for, dollars_to_nanos, usd
from fetch_hack.guardian.team import build_local_team
from fetch_hack.guardian.treasury import Treasury

D = dollars_to_nanos


class TreasuryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.events: list[BudgetEvent] = []

        async def notify(event: BudgetEvent) -> None:
            self.events.append(event)

        self.treasury = Treasury(BudgetLedger(Path(directory.name) / "ledger.db"), notify)
        self.n = 0
        reply = await self.treasury.handle(OpenRun(
            request_id="open", run_id="r1", cap_nanos=D("10"), item_cap_nanos=D("1"),
            leftover_to="work",
            allocations=json.dumps({"stages": {"prep": D("2"), "work": D("6"), "end": D("1")},
                                    "reserve": D("1"), "capped_stages": ["work"]}),
        ))
        self.assertTrue(reply.ok)

    async def ask(self, stage: str = "work", item: str = "C1", estimate: int = D("0.20"),
                  tool: str = "search", args: str = "a", cacheable: bool = False):
        self.n += 1
        return await self.treasury.handle(SpendRequest(
            request_id=f"q{self.n}", run_id="r1", worker="w", stage=stage, item=item, tool=tool,
            args_digest=args, estimate_nanos=estimate, cacheable=cacheable,
        ))

    async def settle(self, grant: SpendGrant, actual: int, evidence: str = "") -> None:
        await self.treasury.handle(SpendSettle(
            request_id=f"s{grant.op_id}", run_id="r1", op_id=grant.op_id, actual_nanos=actual,
            progress=ProgressReport(new_evidence_hash=evidence),
        ))

    async def test_loop_breaker_pauses_after_two_attempts_with_nothing_new(self) -> None:
        await self.settle(await self.ask(), D("0.10"), "e1")
        await self.settle(await self.ask(), D("0.10"), "e1")
        await self.settle(await self.ask(), D("0.10"), "e1")
        paused = await self.ask()
        self.assertIsInstance(paused, PauseForHuman)
        self.assertEqual(paused.kind, "loop")
        self.assertEqual(paused.spent_on_item_nanos, D("0.30"))
        self.assertIsInstance(await self.ask(), PauseForHuman)
        self.assertEqual(self.events[-1].kind, "escalate")

    async def test_new_evidence_keeps_an_item_funded(self) -> None:
        for n in range(4):
            reply = await self.ask(estimate=D("0.10"))
            self.assertIsInstance(reply, SpendGrant)
            await self.settle(reply, D("0.10"), f"e{n}")

    async def test_item_cap_pauses_and_more_money_resumes(self) -> None:
        for n in range(4):
            await self.settle(await self.ask(), D("0.20"), f"e{n}")
        capped = await self.ask(estimate=D("0.30"))
        self.assertIsInstance(capped, PauseForHuman)
        self.assertEqual(capped.kind, "item_cap")
        await self.treasury.handle(ResumeItem(request_id="r", run_id="r1", item="C1", decision="more",
                                              extra_nanos=D("1")))
        self.assertIsInstance(await self.ask(estimate=D("0.30")), SpendGrant)
        self.assertEqual(self.treasury.ledger.status(self.treasury.runs["r1"].issue)["limit_nanos"], D("11"))

    async def test_skip_defunds_the_item(self) -> None:
        for _ in range(3):
            await self.settle(await self.ask(), D("0.10"), "same")
        await self.ask()
        await self.treasury.handle(ResumeItem(request_id="r", run_id="r1", item="C1", decision="skip"))
        denied = await self.ask()
        self.assertIsInstance(denied, SpendDenied)
        self.assertEqual(denied.kind, "skipped")
        self.assertEqual(self.events[-1].kind, "defund")

    async def test_repeat_lookups_are_free(self) -> None:
        first = await self.ask(stage="prep", item="", tool="ip", args="1.2.3.4", cacheable=True)
        self.assertIsInstance(first, SpendGrant)
        repeat = await self.ask(stage="prep", item="", tool="ip", args="1.2.3.4", cacheable=True)
        self.assertIsInstance(repeat, SpendDenied)
        self.assertEqual(repeat.kind, "duplicate")
        self.assertEqual(self.treasury.runs["r1"].cache_saved, D("0.20"))

    async def test_leftover_moves_forward_and_reserve_tops_up(self) -> None:
        await self.settle(await self.ask(stage="prep", item=""), D("0.50"))
        await self.treasury.handle(CloseStage(request_id="c", run_id="r1", stage="prep"))
        self.assertEqual(self.events[-1].kind, "rebalance")
        self.assertEqual(self.treasury.runs["r1"].stages["work"].allocated, D("7.50"))
        topped = await self.ask(stage="end", item="", estimate=D("1.50"))
        self.assertIsInstance(topped, SpendGrant)
        self.assertEqual(self.events[-1].kind, "topup")

    async def test_hard_cap_is_never_exceeded(self) -> None:
        denied = await self.ask(stage="end", item="", estimate=D("50"))
        self.assertIsInstance(denied, SpendDenied)
        statement = json.loads((await self.treasury.handle(CloseRun(request_id="x", run_id="r1"))).data)
        self.assertEqual(statement["spent_nanos"], 0)
        self.assertEqual(statement["refund_nanos"], D("10"))
        self.assertEqual(self.events[-1].kind, "refund")


class PricingAndIntelTests(TestCase):
    def test_enterprise_pricing_adds_standing_context(self) -> None:
        bill = bill_for("investigator", prompt_text="x" * 400, output_text="y" * 40)
        self.assertEqual((bill.input_tokens, bill.output_tokens), (9_100, 10))
        self.assertEqual(usd(bill.nanos), "$0.14")

    def test_documentation_range_has_no_public_owner(self) -> None:
        live = {"status": "success", "countryCode": "US", "isp": "TEST-NET-3"}
        self.assertFalse(assess("203.0.113.10", live, "ip-api.com (live)")["found"])
        tor = assess("185.220.101.4", {"status": "success", "isp": "Relay", "proxy": True}, "x")
        self.assertEqual(tor["risk"], "high")

    def test_sample_export_is_stable(self) -> None:
        alerts = generate_sample_alerts()
        self.assertEqual(len(alerts), 400)
        self.assertEqual(alerts, generate_sample_alerts())


class IntelClientTests(IsolatedAsyncioTestCase):
    async def test_live_batch_lookup_and_fallback(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            ips = json.loads(request.content)
            return httpx.Response(200, json=[{"status": "success", "countryCode": "US", "isp": "Google LLC",
                                              "hosting": True, "query": ip} for ip in ips])

        live = await IntelClient(transport=httpx.MockTransport(handler)).lookup_many(["8.8.8.8"])
        self.assertEqual(live["8.8.8.8"]["source"], "ip-api.com (live)")
        self.assertEqual(live["8.8.8.8"]["risk"], "low")

        broken = IntelClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
        fallback = await broken.lookup_many(["5.188.10.176"])
        self.assertEqual(fallback["5.188.10.176"]["source"], "offline sample data")
        self.assertEqual(fallback["5.188.10.176"]["risk"], "critical")


class IntentTests(TestCase):
    def test_plain_english_requests(self) -> None:
        intent = parse_intent("Triage today's security alerts, keep it under $30", "idle")
        self.assertEqual((intent.action, intent.playbook, intent.budget_nanos), ("pick", "security_triage", D("30")))
        self.assertEqual(parse_intent("make it 25 dollars", "quoted").action, "budget")
        self.assertEqual(parse_intent("yes, go ahead", "quoted").action, "approve")
        self.assertEqual(parse_intent("The user approved $39.00 and start", "quoted").budget_nanos, D("39"))
        self.assertEqual(parse_intent("hi", "idle").action, "help")

    def test_card_selections_and_numbered_replies(self) -> None:
        self.assertEqual(parse_intent('{"action": "approve", "run_id": "x"}', "quoted").action, "approve")
        self.assertEqual(parse_intent("1", "paused").action, "more")
        self.assertEqual(parse_intent("2", "paused").action, "skip")
        self.assertEqual(parse_intent("3", "paused").action, "stop")
        self.assertEqual(parse_intent("The user chose to skip them and flag for a human", "paused").action, "skip")
        self.assertEqual(parse_intent("Stop the run and refund", "paused").action, "stop")


class GuardianChatTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.replies: list[Reply] = []
        self.chat: GuardianChat | None = None

        async def notify(event: BudgetEvent) -> None:
            assert self.chat is not None
            await self.chat.on_budget_event(event)

        transport = build_local_team(BudgetLedger(Path(directory.name) / "g.db"),
                                     intel=IntelClient(offline=True), notify=notify)
        self.make_chat = lambda policy=None: GuardianChat(lambda: transport, policy=policy)
        self.chat = self.make_chat()

    async def say(self, reply: Reply) -> None:
        self.replies.append(reply)

    async def send(self, text: str, sender: str = "agent1user") -> None:
        assert self.chat is not None
        await self.chat.on_message(sender, text, self.say)

    async def wait_for_card(self, kind: str) -> Reply:
        for _ in range(500):
            for reply in self.replies:
                if reply.card and reply.card.kind == kind:
                    self.replies.remove(reply)
                    return reply
            await asyncio.sleep(0.01)
        self.fail(f"No {kind} card. Got: {[r.text[:60] for r in self.replies]}")

    async def finish(self) -> None:
        assert self.chat is not None
        task = self.chat.sessions["agent1user"].task
        assert task is not None
        await asyncio.wait_for(task, 10)

    async def test_full_run_with_more_money(self) -> None:
        await self.send("Please triage our security alerts")
        plan = await self.wait_for_card("review")
        self.assertIn("Estimated cost", plan.text)
        await self.send(json.dumps(plan.card.payload["approve_cta"]["selection"]))
        pause = await self.wait_for_card("detail")
        self.assertIn("4 case(s) stopped making progress", pause.text)
        await self.send("1")
        bill = await self.wait_for_card("custom")
        await self.finish()
        self.assertTrue(bill.card.terminal)
        for card in (plan.card, pause.card, bill.card):
            validate_card_payload(card.kind, card.payload)
        self.assertTrue(all(len(cta["label"]) <= 20 for cta in pause.card.payload["ctas"]))
        texts = "\n".join(r.text for r in self.replies)
        self.assertIn("Money move:", texts)
        self.assertIn("0 flagged for a human", bill.text)
        self.assertIn("Final bill", bill.text)
        outcome = self.chat.sessions["agent1user"].outcome
        self.assertEqual(outcome.status, "done")
        s = outcome.statement
        self.assertEqual(s["spent_nanos"] + s["refund_nanos"], s["cap_nanos"])
        self.assertEqual(s["extra_approved_nanos"], D("4"))
        self.assertEqual(s["loops_stopped"], 4)
        self.assertGreater(s["cache_hits"], 200)

    async def test_start_now_skips_the_plan_card(self) -> None:
        await self.send("Triage today's security alerts under $40 and start now")
        pause = await self.wait_for_card("detail")
        self.assertFalse(any(r.card and r.card.kind == "review" for r in self.replies))
        self.assertIn("$40.00", self.replies[0].text)
        self.assertIn("4 case(s)", pause.text)
        await self.send("1")
        await self.wait_for_card("custom")
        await self.finish()
        self.assertEqual(self.chat.sessions["agent1user"].outcome.status, "done")

    async def test_model_is_only_asked_about_the_most_severe_cases(self) -> None:
        prompts: list[str] = []

        class CountingLlm(Llm):
            def __init__(self) -> None:
                pass

            async def complete(self, prompt: str, max_tokens: int = 250) -> LlmReply | None:
                prompts.append(prompt)
                return LlmReply("Model says this matters.", 100, 20)

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        transport = build_local_team(BudgetLedger(Path(directory.name) / "m.db"), intel=IntelClient(offline=True),
                                     llm=CountingLlm())
        self.chat = GuardianChat(lambda: transport)
        await self.send("triage alerts and start now")
        await self.wait_for_card("detail")
        await self.send("1")
        await self.wait_for_card("custom")
        await self.finish()
        outcome = self.chat.sessions["agent1user"].outcome
        explained = [c for c in outcome.cases + outcome.needs_human if c.get("summary") == "Model says this matters."]
        self.assertEqual(len(explained), MODEL_EXPLAINED_CASES)
        self.assertEqual(len(prompts), MODEL_EXPLAINED_CASES + 1)

    async def test_start_now_over_the_demo_limit_shows_the_plan(self) -> None:
        self.chat = self.make_chat(AccessPolicy(demo_mode=True, demo_max_budget_nanos=D("20")))
        await self.send("triage alerts for $500 and start now")
        await self.wait_for_card("review")
        self.assertEqual(self.chat.sessions["agent1user"].state, "quoted")

    async def test_skip_flags_cases_for_a_human(self) -> None:
        await self.send("check the SIEM alerts with a $35 budget")
        plan = await self.wait_for_card("review")
        self.assertIn("$35.00", plan.text)
        await self.send("approve")
        await self.wait_for_card("detail")
        await self.send("skip them")
        await self.wait_for_card("custom")
        await self.finish()
        self.assertEqual(len(self.chat.sessions["agent1user"].outcome.needs_human), 4)

    async def test_stop_refunds_the_rest(self) -> None:
        await self.send("triage alerts")
        await self.wait_for_card("review")
        await self.send("1")
        await self.wait_for_card("detail")
        await self.send("3")
        await self.wait_for_card("custom")
        await self.finish()
        outcome = self.chat.sessions["agent1user"].outcome
        self.assertEqual(outcome.status, "stopped")
        self.assertGreater(outcome.statement["refund_nanos"], 0)

    async def test_low_budget_pauses_instead_of_overspending(self) -> None:
        await self.send("triage security alerts for $12")
        plan = await self.wait_for_card("review")
        self.assertIn("below the", plan.text)
        await self.send("approve")
        await self.wait_for_card("detail")
        await self.send("stop")
        await self.wait_for_card("custom")
        await self.finish()
        statement = self.chat.sessions["agent1user"].outcome.statement
        self.assertLessEqual(statement["spent_nanos"], D("12"))

    async def test_demo_mode_limits(self) -> None:
        self.chat = self.make_chat(AccessPolicy(allowed_senders=frozenset({"agent1owner"}), demo_mode=True,
                                                demo_max_budget_nanos=D("20"), demo_max_runs=1))
        await self.send("triage alerts for $500")
        self.assertIn("demo mode", self.replies[0].text)
        plan = await self.wait_for_card("review")
        self.assertIn("$20.00", plan.text)
        await self.send("approve")
        await self.wait_for_card("detail")
        await self.send("1")
        self.assertIn("demo limit", self.replies[-1].text)
        await self.send("2")
        await self.wait_for_card("custom")
        await self.finish()
        self.replies.clear()
        await self.send("triage alerts")
        await self.wait_for_card("review")
        await self.send("approve")
        self.assertIn("allows 1 runs", self.replies[-1].text)

    async def test_closed_mode_refuses_unknown_senders(self) -> None:
        self.chat = self.make_chat(AccessPolicy(allowed_senders=frozenset({"agent1owner"})))
        await self.send("triage alerts")
        await self.wait_for_card("review")
        await self.send("approve")
        self.assertIn("limited to approved addresses", self.replies[-1].text)


class AgentverseRegistrationTests(IsolatedAsyncioTestCase):
    async def test_registers_guardian_as_chat_agent_and_workers_with_their_seeds(self) -> None:
        from unittest.mock import patch

        from uagents_core.identity import Identity
        from uagents_core.utils.registration import AgentverseRequestError

        from fetch_hack.guardian import agentverse

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        _, agents, _ = build_system(seed="reg-test-seed", port=8192,
                                    ledger=BudgetLedger(Path(directory.name) / "g.db"))
        calls: list[tuple[str, str]] = []
        requests: dict[str, object] = {}

        def plain(request, config, credentials):
            if request.name.endswith("Reporter"):
                raise AgentverseRequestError("bad key", from_exc=RuntimeError())
            if request.name.endswith("Treasury") and request.handle:
                raise AgentverseRequestError("409 handle taken", from_exc=RuntimeError())
            calls.append((request.name, Identity.from_seed(credentials.agent_seed_phrase, 0).address))
            requests[request.name] = request
            return True

        with patch.object(agentverse, "register_agent", plain):
            results = agentverse.register_team(agents, "reg-test-seed", "key")

        self.assertEqual(results["guardian"], True)
        self.assertEqual(results["reporter"], False)
        self.assertEqual(sum(results.values()), 5)
        addresses = dict(calls)
        self.assertEqual(addresses["Guardian"], agents["guardian"].address)
        self.assertEqual(addresses["Guardian Treasury"], agents["treasury"].address)
        guardian = requests["Guardian"]
        self.assertIn("Triage today's security alerts", guardian.starter_prompts)
        self.assertIn("tag:innovationlab", guardian.readme)
        self.assertEqual(guardian.handle, "guardian-cfo")
        self.assertTrue(guardian.avatar_url.endswith("/assets/agents/guardian.png"))
        self.assertIsNone(requests["Guardian Treasury"].handle)
        enricher = requests["Guardian Enricher"]
        self.assertIn("tag:hackathon", enricher.readme)
        self.assertTrue(enricher.banner_url.endswith("/assets/agents/enricher-banner.png"))

    def test_open_access_lets_anyone_run_without_limits(self) -> None:
        policy = AccessPolicy()
        self.assertTrue(policy.can_run("agent1anyone"))
        self.assertFalse(policy.limited("agent1anyone"))


class KeepAliveTests(IsolatedAsyncioTestCase):
    async def test_pings_render_url_and_survives_failures(self) -> None:
        from unittest.mock import patch

        from fetch_hack.guardian import keepalive

        with patch.dict("os.environ", {"RENDER_EXTERNAL_URL": "https://g.onrender.com/"}, clear=False):
            url = keepalive.keepalive_url()
        self.assertEqual(url, "https://g.onrender.com/submit")

        pings: list[str] = []

        def fake_ping(target: str) -> int:
            pings.append(target)
            if len(pings) == 1:
                raise OSError("asleep")
            return 200

        with patch.object(keepalive, "ping", fake_ping):
            task = asyncio.create_task(keepalive.keep_awake(url, interval=0.01))
            await asyncio.sleep(0.1)
            task.cancel()
        self.assertGreaterEqual(len(pings), 2)


class BureauTests(IsolatedAsyncioTestCase):
    async def test_guardian_runs_the_team_over_agent_messages(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        bureau, agents, _ = build_system(port=8191, ledger=BudgetLedger(Path(directory.name) / "g.db"),
                                         intel=IntelClient(offline=True))
        self.assertEqual(len({a.address for a in agents.values()}), 6)
        user = Agent(name="test_user", seed="guardian-test-user-seed", registration_policy=_NoRegistration())
        inbox: asyncio.Queue[tuple[str, dict | None]] = asyncio.Queue()
        protocol = Protocol(spec=chat_protocol_spec)

        @protocol.on_message(ChatMessage)
        async def received(ctx: Context, sender: str, msg: ChatMessage) -> None:
            text = " ".join(c.text for c in msg.content if isinstance(c, TextContent))
            card = next((c.metadata for c in msg.content if isinstance(c, MetadataContent)), None)
            await inbox.put((text, card))

        @protocol.on_message(ChatAcknowledgement)
        async def acked(ctx: Context, sender: str, msg: ChatAcknowledgement) -> None:
            return None

        user.include(protocol)
        ready: asyncio.Future[Context] = asyncio.get_running_loop().create_future()

        @user.on_event("startup")
        async def started(ctx: Context) -> None:
            ready.set_result(ctx)

        bureau.add(user)
        runner = asyncio.create_task(bureau.run_async())
        self.addCleanup(runner.cancel)
        ctx = await asyncio.wait_for(ready, 10)

        async def send(text: str) -> None:
            await ctx.send(agents["guardian"].address, ChatMessage(
                timestamp=datetime.now(timezone.utc), msg_id=uuid4(), content=[TextContent(type="text", text=text)]))

        async def card(kind: str) -> dict:
            deadline = time.monotonic() + 30
            while True:
                _, metadata = await asyncio.wait_for(inbox.get(), max(0.1, deadline - time.monotonic()))
                if metadata and metadata["card_kind"] == kind:
                    return metadata

        await send("triage today's security alerts")
        await card("review")
        await send("approve")
        await card("detail")
        await send("2")
        bill = await card("custom")
        self.assertEqual(bill["is_terminal"], "true")
        self.assertIn("refunded", bill["card_payload"])
