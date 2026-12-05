import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from openai import AsyncOpenAI
from uagents import Model
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, TextContent

from fetch_hack.budget import BudgetLedger
from fetch_hack.chat import ChatHandler, build_chat_protocol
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
                "message": {"role": "assistant", "content": "Inspect the retry handler."},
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
