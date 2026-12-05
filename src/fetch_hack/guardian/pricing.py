"""Turn token counts into dollars at enterprise model rates.

We count real tokens (from the model provider when an LLM is used, otherwise
from the actual text each agent reads and writes). We then price them the way
a large company would pay: frontier-model list prices, plus the standing
context every enterprise agent carries on each call (runbooks, tool
definitions, case history). All money is stored as integer nanodollars.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..metered import NANOS_PER_DOLLAR, format_nanos_usd

PRICING_LABEL = "priced at enterprise model rates ($15 / $75 per million input / output tokens)"

INPUT_TOKEN_NANOS = 15_000
OUTPUT_TOKEN_NANOS = 75_000


@dataclass(frozen=True, slots=True)
class RoleProfile:
    """How big one call is for a given agent role."""

    standing_context_tokens: int
    typical_output_tokens: int


ROLE_PROFILES: dict[str, RoleProfile] = {
    "triage_lead": RoleProfile(standing_context_tokens=6_000, typical_output_tokens=1_000),
    "enricher": RoleProfile(standing_context_tokens=2_500, typical_output_tokens=150),
    "investigator": RoleProfile(standing_context_tokens=9_000, typical_output_tokens=400),
    "reporter": RoleProfile(standing_context_tokens=12_000, typical_output_tokens=1_500),
}


@dataclass(frozen=True, slots=True)
class TokenBill:
    input_tokens: int
    output_tokens: int

    @property
    def nanos(self) -> int:
        return self.input_tokens * INPUT_TOKEN_NANOS + self.output_tokens * OUTPUT_TOKEN_NANOS


def count_tokens(text: str) -> int:
    """Rough token count: about four characters per token."""
    return math.ceil(len(text) / 4) if text else 0


def bill_for(
    role: str,
    *,
    prompt_text: str = "",
    output_text: str | None = None,
    prompt_tokens: int | None = None,
    output_tokens: int | None = None,
) -> TokenBill:
    """Price one agent call.

    Pass real provider token counts when you have them; otherwise the text is
    measured. A call with no output yet is billed at the role's typical output
    size, which is what the Treasury reserves before the call.
    """
    profile = ROLE_PROFILES[role]
    measured_in = prompt_tokens if prompt_tokens is not None else count_tokens(prompt_text)
    if output_tokens is not None:
        measured_out = output_tokens
    elif output_text is not None:
        measured_out = count_tokens(output_text)
    else:
        measured_out = profile.typical_output_tokens
    return TokenBill(profile.standing_context_tokens + measured_in, measured_out)


def usd(nanos: int) -> str:
    """Format money for people: cents for normal amounts."""
    if abs(nanos) >= NANOS_PER_DOLLAR // 100 or nanos == 0:
        cents = round(nanos / (NANOS_PER_DOLLAR // 100))
        sign = "-" if cents < 0 else ""
        return f"{sign}${abs(cents) // 100:,}.{abs(cents) % 100:02d}"
    return format_nanos_usd(nanos)


def dollars_to_nanos(amount: float | int | str) -> int:
    text = str(amount).strip().lstrip("$").replace(",", "")
    whole, _, frac = text.partition(".")
    if not whole.isdigit() or (frac and not frac.isdigit()):
        raise ValueError(f"Not a dollar amount: {amount!r}")
    return int(whole) * NANOS_PER_DOLLAR + int((frac[:9]).ljust(9, "0") or 0)
