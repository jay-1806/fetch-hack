"""Keep a free Render web service awake.

Free Render services sleep after 15 minutes without inbound HTTP traffic, and
ASI:One messages arrive through the Agentverse mailbox rather than over HTTP.
Requesting our own public URL goes through Render's edge, which counts as
traffic and keeps the agents online.
"""

from __future__ import annotations

import asyncio
import logging
import os
import urllib.request

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 10 * 60


def keepalive_url() -> str | None:
    base = (os.environ.get("GUARDIAN_KEEPALIVE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if not base:
        return None
    return base.rstrip("/") + "/submit"


def ping(url: str) -> int:
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.status


async def keep_awake(url: str, interval: float = INTERVAL_SECONDS) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            status = await asyncio.to_thread(ping, url)
            logger.info("Keep-alive ping %s -> %s", url, status)
        except Exception as exc:
            logger.warning("Keep-alive ping %s failed: %s", url, exc)
