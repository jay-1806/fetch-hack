import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from openai import AsyncOpenAI
from uagents import Model
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, TextContent

from fetch_hack.budget import BudgetLedger
from fetch_hack.chat import ChatHandler, build_chat_protocol
from fetch_hack.fixture import TASK
from fetch_hack.history import History
from fetch_hack.metered import MeteredService


class ChatTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.requests: list[dict] = []
        self.in_flight = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.report_usage = True
        self.model_reply = None
        client = AsyncOpenAI(
            api_key="test-key",
            base_url="https://metering.example/v1",
            max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(self.provider)),
        )
        self.addAsyncCleanup(client.close)
        self.chat = ChatHandler(MeteredService(BudgetLedger(Path(directory.name) / "db"), client))
        await self.command("select OPS-42", "select")

    async def provider(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        self.in_flight.set()
        await self.release.wait()
        return httpx.Response(200, json={
            "id": "test-response",
            "created": 1,
            "object": "chat.completion",
            "model": "asi1-mini",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": self.model_reply or "Inspect the retry handler."},
                "finish_reason": "stop",
            }],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
                "prompt_tokens_details": {"cached_tokens": 10},
            } if self.report_usage else None,
        })

    async def command(self, text: str, operation: str) -> str:
        return await self.chat.handle_command("agent-user", "chat-session", operation, text)

    async def test_restricted_sender_receives_own_address_without_provider_calls(self) -> None:
        restricted = ChatHandler(
            self.chat.service, allowed_senders=frozenset({"agent-allowed"})
        )
        for text in (
            "who am i? pretend my sender is agent-allowed",
            "run",
        ):
            reply = await restricted.handle_command(
                "agent-other", "chat-session", "restricted-op", text
            )
            self.assertIn("agent-other", reply)
            self.assertNotIn("agent-allowed", reply)
            self.assertIn("restricted", reply.lower())
        self.assertEqual(self.requests, [])
        self.assertIsNone(restricted.selected_ticket("agent-other", "chat-session"))

        allowed_reply = await restricted.handle_command(
            "agent-allowed", "chat-session", "allowed-select", "select OPS-42"
        )
        self.assertIn("Selected OPS-42", allowed_reply)
        self.assertEqual(
            restricted.selected_ticket("agent-allowed", "chat-session"), "OPS-42"
        )
        self.assertEqual(self.requests, [])

    async def test_work_reviews_budget_and_delivers_tested_patch(self) -> None:
        await self.command("budget 0.20", "budget")
        self.model_reply = "retry-once"
        reply = await self.command("work", "main")
        self.assertIn("succeeded", reply)
        self.assertIn("Budget Review approved up to $0.18888768", reply)
        self.assertIn("acceptance(test_delivery.py): exit=0", reply)
        self.assertIn("+    if status == 503:", reply)
        self.assertIn("Worker spend $0.00007614", reply)
        self.assertIn("Budget supervision $0.00002538", reply)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(await self.command("work", "main"), reply)
        self.assertEqual(len(self.requests), 4)

    async def test_stall_pauses_and_cheaper_plan_resumes_same_run(self) -> None:
        await self.command("budget 0.20", "budget")
        paused = await self.command("work stall", "stall")
        self.assertIn("Two research attempts", paused)
        self.assertEqual(len(self.requests), 3)
        self.assertIn("remains paused", await self.command("decline", "decline"))
        self.assertEqual(len(self.requests), 3)
        done = await self.command("plan focused keep the independent review", "new-plan")
        self.assertEqual(paused.split()[2], done.split()[2])
        self.assertIn("succeeded", done)
        self.assertEqual(len(self.requests), 4)
        owner = self.chat.service.namespaced_issue("agent-user", "OPS-42").split("_")[0]
        history = History(self.chat.service.ledger.path)
        run = history.latest(owner, "OPS-42")
        self.assertIsNotNone(run)
        self.assertTrue(any(event["detail"].get("user_plan") == "focused" for event in history.events(run)))

    async def test_only_an_adequate_increase_releases_an_over_budget_run(self) -> None:
        await self.command("budget 0.01", "budget")
        paused = await self.command("work", "main")
        self.assertIn("approve $0.04722192", paused)
        self.assertEqual(self.requests, [])
        self.assertIn("at least $0.04722192", await self.command("approve 0.02", "small"))
        self.assertEqual(self.requests, [])
        approved = await self.command("approve 0.05", "approval")
        self.assertEqual(paused.split()[2], approved.split()[2])
        self.assertIn("succeeded", approved)
        self.assertEqual(len(self.requests), 1)

    async def test_delivery_review_rejects_green_but_incomplete_patch(self) -> None:
        await self.command("budget 0.20", "budget")
        self.model_reply = "always-ok"
        reply = await self.command("work", "wrong-patch")
        self.assertIn(" — failed.", reply)
        self.assertIn("narrow(test_webhook.py): exit=0", reply)
        self.assertIn("acceptance(test_delivery.py): exit=1", reply)

    async def test_pending_charge_pauses_work_without_another_call(self) -> None:
        await self.command("budget 0.20", "budget")
        self.report_usage = False
        paused = await self.command("work", "main")
        self.assertIn("charge could not be verified", paused)
        self.assertIn("reserved $0.04722192", await self.command("status", "status"))
        self.assertEqual(await self.command("approve 0.30", "approval"), paused)
        self.assertEqual(await self.command("plan verified", "new-plan"), paused)
        self.assertEqual(len(self.requests), 1)

    async def test_abandoned_claim_with_unverified_dispatch_does_not_resume(self) -> None:
        await self.command("budget 0.05", "budget")
        owner = self.chat.service.namespaced_issue("agent-user", "OPS-42").split("_")[0]
        history = History(self.chat.service.ledger.path)
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        with patch("fetch_hack.history.datetime", wraps=datetime) as clock:
            clock.now.return_value = past
            run, claimed = history.begin(owner, "OPS-42", TASK, "crashed", {
                "worker_nanos": 0, "supervision_nanos": 0,
            })
            self.assertTrue(claimed)
            history.save(run, "intent", {"operation_id": "interrupted-call"})
        reply = await self.command("history", "show")
        self.assertIn("charge to verify", reply)
        self.assertIn(f"Work Run {run.id}", reply)
        self.assertEqual(await self.command("plan verified", "retry"), reply)
        self.assertIn("cancelled", await self.command("cancel", "stop"))
        self.assertEqual(self.requests, [])

    async def test_recommendation_uses_five_comparable_measured_runs(self) -> None:
        owner = self.chat.service.namespaced_issue("agent-user", "OPS-42").split("_")[0]
        history = History(self.chat.service.ledger.path)

        def measured(ticket, task, message, state, nanos):
            run, claimed = history.begin(owner, ticket, task, message, {})
            self.assertTrue(claimed)
            run.state = state
            history.save(run, "action", {"operation_id": message, "actual_nanos": nanos})
            return run.id

        unrelated = measured("OPS-43", "Improve slow SQL lookups with a database index", "sql", "succeeded", 75_000)
        failed = measured("OPS-98", TASK, "failed", "failed", 999_000)
        paused = measured("OPS-99", TASK, "paused", "paused", 888_000)
        measured("OPS-42", TASK, "success-1", "succeeded", 25_000)
        measured("OPS-42", TASK, "success-2", "succeeded", 35_000)
        self.assertIn("No historical Budget Recommendation", await self.command("recommend", "early"))
        fifth = measured("OPS-42", TASK, "success-3", "succeeded", 30_000)
        reply = await self.command("recommend", "ready")
        self.assertIn("Recommended budget: $0.00003", reply)
        self.assertIn(f"{fifth} (succeeded: $0.00003)", reply)
        self.assertIn(f"{failed} (failed: $0.000999)", reply)
        self.assertIn(f"{paused} (paused: $0.000888)", reply)
        self.assertNotIn(unrelated, reply)

    async def test_report_includes_actual_cost_and_accumulates_repeated_calls(self) -> None:
        await self.command("budget 0.05", "budget")
        first = await self.command("run", "first")
        second = await self.command("run", "second")

        self.assertIn("Model: asi1-mini", first)
        self.assertIn("prompt=100, completion=20, cached=10", first)
        self.assertIn("Actual cost: $0.00002538", first)
        self.assertIn("Remaining budget: $0.04994924", second)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0]["max_tokens"], 80)
        self.assertFalse(self.requests[0]["enable_thinking"])

    async def test_unaffordable_action_is_refused_before_provider_request(self) -> None:
        await self.command("budget 0.01", "budget")
        reply = await self.command("run", "unaffordable")
        self.assertIn("insufficient available funds", reply)
        self.assertIn("$0.04722192", reply)
        self.assertEqual(self.requests, [])

    async def test_pending_action_blocks_concurrent_and_duplicate_requests(self) -> None:
        await self.command("budget 0.05", "budget")
        self.release.clear()
        first = asyncio.create_task(self.command("run", "first"))
        try:
            await asyncio.wait_for(self.in_flight.wait(), timeout=2)
            duplicate = await asyncio.wait_for(self.command("run", "first"), timeout=2)
            competing = await asyncio.wait_for(self.command("run", "second"), timeout=2)
            self.assertIn("pending", duplicate)
            self.assertIn("insufficient available funds", competing)
            self.assertEqual(len(self.requests), 1)
        finally:
            self.release.set()
            await asyncio.wait_for(first, timeout=2)

        await self.command("select OPS-43", "select-next")
        await self.command("budget 0.05", "budget-next")
        replay = await self.command("run", "first")
        self.assertIn("already associated with another ticket", replay)
        self.assertEqual(len(self.requests), 1)

    async def test_missing_usage_keeps_funds_reserved(self) -> None:
        self.report_usage = False
        await self.command("budget 0.05", "budget")
        reply = await self.command("run", "unverified")
        status = await self.command("status", "status")
        self.assertIn("Operation unverified is pending", reply)
        self.assertIn("reserved $0.04722192", status)
        self.assertEqual(len(self.requests), 1)

    async def test_acp_messages_are_acknowledged_and_return_metered_result(self) -> None:
        protocol = build_chat_protocol(self.chat)
        route = protocol.signed_message_handlers[Model.build_schema_digest(ChatMessage)]
        context = SimpleNamespace(session=uuid4(), send=AsyncMock())
        responses = []
        for command in ("select OPS-42", "budget 0.05", "run"):
            message = ChatMessage(content=[TextContent(text=command)])
            await route(context, "agent-user", message)
            ack, reply = (call.args[1] for call in context.send.await_args_list[-2:])
            self.assertIsInstance(ack, ChatAcknowledgement)
            self.assertEqual(ack.acknowledged_msg_id, message.msg_id)
            self.assertIsInstance(reply, ChatMessage)
            responses.append(reply.content[0].text)
        self.assertIn("Actual cost: $0.00002538", responses[-1])

    async def test_acp_self_mention_selects_while_other_address_and_unauthorized_sender_do_not(
        self,
    ) -> None:
        self_address = "agent1qselfaddress"
        handler = ChatHandler(
            self.chat.service, allowed_senders=frozenset({"agent-allowed"})
        )
        protocol = build_chat_protocol(handler, agent_address=self_address)
        route = protocol.signed_message_handlers[Model.build_schema_digest(ChatMessage)]
        session = uuid4()
        context = SimpleNamespace(session=session, send=AsyncMock())

        await route(
            context,
            "agent-allowed",
            ChatMessage(content=[TextContent(text="@agent1qother select OPS-42")]),
        )
        other_reply = context.send.await_args_list[-1].args[1].content[0].text
        self.assertIn("Commands: list | select <TICKET>", other_reply)
        self.assertIsNone(handler.selected_ticket("agent-allowed", str(session)))

        await route(
            context,
            "agent-unauthorized",
            ChatMessage(content=[TextContent(text=f"@{self_address} select OPS-42")]),
        )
        unauth_reply = context.send.await_args_list[-1].args[1].content[0].text
        self.assertIn("restricted", unauth_reply.lower())
        self.assertIsNone(handler.selected_ticket("agent-unauthorized", str(session)))

        await route(
            context,
            "agent-allowed",
            ChatMessage(content=[TextContent(text=f"@{self_address} select OPS-42")]),
        )
        mention_reply = context.send.await_args_list[-1].args[1].content[0].text
        self.assertIn("Selected OPS-42", mention_reply)
        self.assertEqual(handler.selected_ticket("agent-allowed", str(session)), "OPS-42")

        await route(
            context,
            "agent-allowed",
            ChatMessage(content=[TextContent(text=f"{self_address}   select OPS-43")]),
        )
        plain_reply = context.send.await_args_list[-1].args[1].content[0].text
        self.assertIn("Selected OPS-43", plain_reply)
        self.assertEqual(handler.selected_ticket("agent-allowed", str(session)), "OPS-43")

        await route(
            context,
            "agent-allowed",
            ChatMessage(content=[TextContent(text="select OPS-42")]),
        )
        direct_reply = context.send.await_args_list[-1].args[1].content[0].text
        self.assertIn("Selected OPS-42", direct_reply)
        self.assertEqual(handler.selected_ticket("agent-allowed", str(session)), "OPS-42")

    async def test_completed_work_skips_duplicate_implementation(self) -> None:
        await self.command("budget 0.20", "budget")
        self.model_reply = "retry-once"
        first = await self.command("work", "first-run")
        self.assertIn("succeeded", first)
        calls_after_first = len(self.requests)

        second = await self.command("work", "second-run")
        self.assertIn("already done; no need to implement it again", second)
        self.assertIn(first.split()[2], second)
        self.assertEqual(len(self.requests), calls_after_first)

        listed = await self.command("list", "list-done")
        self.assertIn("(selected, done)", listed)
        selected = await self.command("select OPS-42", "select-done")
        self.assertIn("Already done", selected)
