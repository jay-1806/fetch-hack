"""ASI:One Interactive Cards for Guardian.

A card is sent as one `MetadataContent` block next to the normal text. If
ASI:One cannot show the card, the user still sees the text, which always
includes numbered quick replies. Card schemas follow
https://innovationlab.fetch.ai/resources/docs/interactive-cards/asi-interactive-cards
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from uagents_core.contrib.protocols.chat import MetadataContent

MAX_CARD_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class Card:
    kind: str
    payload: dict[str, Any]
    terminal: bool = False


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    card: Card | None = None


def card_metadata(card: Card) -> MetadataContent:
    body = json.dumps(card.payload)
    if len(body.encode()) > MAX_CARD_BYTES:
        raise ValueError("Card payload is larger than 64 KB.")
    metadata = {
        "card_protocol_version": "1",
        "requires_card_interaction": "true",
        "card_kind": card.kind,
        "card_payload": body,
        "preferred_drawer_width_px": "560",
    }
    if card.terminal:
        metadata["is_terminal"] = "true"
    return MetadataContent(type="metadata", metadata=metadata)


def _cta(label: str, primary: bool = False, **selection: str) -> dict[str, Any]:
    return {"label": label, "selection": selection, "primary": primary}


def playbook_picker(playbooks: list[tuple[str, str, str]]) -> Card:
    items = [
        {"id": key, "title": title, "subtitle": pitch,
         "badges": [{"label": "4 agents", "variant": "info"}],
         "primary_cta": _cta("Plan this", True, action="pick", playbook=key)}
        for key, title, pitch in playbooks
    ]
    return Card("carousel", {"title": "What should your agent team do?", "items": items})


def plan_review(title: str, rows: list[tuple[str, str]], run_id: str, cap_text: str) -> Card:
    return Card("review", {
        "title": title,
        "summary_rows": [{"label": label, "value": value} for label, value in rows],
        "approve_cta": _cta(f"Approve {cap_text} and start", True, action="approve", run_id=run_id),
        "reject_cta": _cta("Cancel", action="cancel", run_id=run_id),
    })


def pause_decision(title: str, rows: list[tuple[str, str]], run_id: str, more_text: str) -> Card:
    # Button labels stay short: the drawer puts three buttons side by side and cuts long labels off.
    return Card("detail", {
        "title": title,
        "summary_rows": [{"label": label, "value": value} for label, value in rows],
        "ctas": [
            _cta(f"Add {more_text} each", True, action="more", run_id=run_id),
            _cta("Flag for a human", action="skip", run_id=run_id),
            _cta("Stop & refund", action="stop", run_id=run_id),
        ],
    })


def final_bill(title: str, headline: str, sections: list[tuple[str, list[tuple[str, str]]]],
               badges: list[tuple[str, str]], notes: list[str]) -> Card:
    children: list[dict[str, Any]] = [
        {"type": "heading", "value": headline, "level": 2},
        {"type": "group", "direction": "row", "gap": 8,
         "children": [{"type": "badge", "label": label, "variant": variant} for label, variant in badges]},
    ]
    for name, rows in sections:
        children += [{"type": "divider"}, {"type": "heading", "value": name, "level": 3}]
        for label, value in rows:
            children.append({"type": "group", "direction": "row", "gap": 8, "children": [
                {"type": "text", "value": label, "style": "muted"},
                {"type": "text", "value": value, "style": "emphasis"},
            ]})
    if notes:
        children.append({"type": "divider"})
        children += [{"type": "text", "value": note, "style": "muted"} for note in notes]
    return Card("custom", {"root": {"type": "section", "title": title, "children": children}}, terminal=True)
