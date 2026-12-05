"""Optional ASI:One model calls for the workers.

When ASI1_API_KEY is set, the Investigator and Reporter ask asi1-mini to write
their explanations, and the real token counts from the provider are billed.
Without a key (or if a call fails) they fall back to written rules.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from openai import AsyncOpenAI, OpenAIError

from ..metered import DEFAULT_MODEL, create_asi1_client

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LlmReply:
    text: str
    prompt_tokens: int
    completion_tokens: int


class Llm:
    def __init__(self, client: AsyncOpenAI, model: str = DEFAULT_MODEL) -> None:
        self.client = client
        self.model = model

    @classmethod
    def from_api_key(cls, api_key: str | None) -> Llm | None:
        if not api_key or not api_key.strip():
            return None
        return cls(create_asi1_client(api_key))

    async def complete(self, prompt: str, max_tokens: int = 250) -> LlmReply | None:
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                extra_body={"enable_thinking": False},
            )
        except OpenAIError as exc:
            log.warning("asi1 call failed, using the written fallback: %s", exc)
            return None
        usage = getattr(response, "usage", None)
        choices = getattr(response, "choices", None)
        if usage is None or not choices:
            return None
        text = (choices[0].message.content or "").strip()
        if not text:
            return None
        return LlmReply(text, int(usage.prompt_tokens or 0), int(usage.completion_tokens or 0))
