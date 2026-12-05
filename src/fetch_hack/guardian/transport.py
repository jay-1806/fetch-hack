"""How Guardian's agents reach each other.

Agents only ever call `transport.request(role, message)`. In production that
becomes a real uagents message to another agent's address (`AgentRpc`). In
tests and the command-line demo the same call goes straight to the other
agent's handler in memory (`LocalTransport`). Either way the agents run the
same code.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from uagents import Context

from .messages import GuardianMessage

DEFAULT_TIMEOUT = 180.0


class Transport(Protocol):
    async def request(self, role: str, msg: GuardianMessage,
                      timeout: float = DEFAULT_TIMEOUT) -> GuardianMessage: ...


class Node(Protocol):
    async def handle(self, msg: GuardianMessage, transport: Transport) -> GuardianMessage | None: ...


class LocalTransport:
    def __init__(self, nodes: dict[str, Node] | None = None) -> None:
        self.nodes: dict[str, Node] = dict(nodes or {})

    async def request(self, role: str, msg: GuardianMessage,
                      timeout: float = DEFAULT_TIMEOUT) -> GuardianMessage:
        reply = await asyncio.wait_for(self.nodes[role].handle(msg, self), timeout)
        if reply is None:
            raise RuntimeError(f"{role} sent no reply to {type(msg).__name__}.")
        return reply


class AgentRpc:
    """Request/reply over uagents messages, matched by `request_id`."""

    def __init__(self, addresses: dict[str, str]) -> None:
        self.addresses = addresses
        self._pending: dict[str, asyncio.Future[GuardianMessage]] = {}

    def resolve(self, msg: GuardianMessage) -> bool:
        future = self._pending.pop(msg.request_id, None)
        if future is None or future.done():
            return False
        future.set_result(msg)
        return True

    def bind(self, ctx: Context) -> Transport:
        return _BoundRpc(self, ctx)


class _BoundRpc:
    def __init__(self, rpc: AgentRpc, ctx: Context) -> None:
        self.rpc = rpc
        self.ctx = ctx

    async def request(self, role: str, msg: GuardianMessage,
                      timeout: float = DEFAULT_TIMEOUT) -> GuardianMessage:
        future: asyncio.Future[GuardianMessage] = asyncio.get_running_loop().create_future()
        self.rpc._pending[msg.request_id] = future
        try:
            await self.ctx.send(self.rpc.addresses[role], msg)
            return await asyncio.wait_for(future, timeout)
        finally:
            self.rpc._pending.pop(msg.request_id, None)
