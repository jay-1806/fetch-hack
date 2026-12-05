"""Draw the avatar and banner images shown on each agent's Agentverse profile.

    uv run --with pillow python scripts/make_agent_images.py

Writes PNGs to assets/agents/. The images are committed, and Agentverse loads them
from the repository's raw GitHub URLs (see guardian/agentverse.py).
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "assets" / "agents"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
BACKGROUND = ((11, 16, 32), (24, 33, 66))
WHITE = (255, 255, 255)

ROLES = {
    "guardian": ("Guardian", "The CFO for AI agent teams", (72, 199, 142)),
    "treasury": ("Treasury", "Holds the money and enforces the budget rules", (245, 190, 70)),
    "triage_lead": ("Triage Lead", "Reads every alert and groups real cases", (96, 165, 250)),
    "enricher": ("Enricher", "Looks up who owns every outside IP", (167, 139, 250)),
    "investigator": ("Investigator", "Gathers evidence and decides each case", (248, 113, 113)),
    "reporter": ("Reporter", "Writes the one-minute security report", (45, 212, 191)),
}


def gradient(size: tuple[int, int]) -> Image.Image:
    w, h = size
    img = Image.new("RGB", size)
    px = img.load()
    (r1, g1, b1), (r2, g2, b2) = BACKGROUND
    for y in range(h):
        for x in range(w):
            t = (x / w * 0.5 + y / h * 0.5)
            px[x, y] = (int(r1 + (r2 - r1) * t), int(g1 + (g2 - g1) * t), int(b1 + (b2 - b1) * t))
    return img


def glow(img: Image.Image, center: tuple[int, int], radius: int, color: tuple[int, int, int]) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = center
    d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(*color, 90))
    layer = layer.filter(ImageFilter.GaussianBlur(radius // 3))
    img.paste(layer, (0, 0), layer)


def icon(d: ImageDraw.ImageDraw, role: str, cx: int, cy: int, s: float, color: tuple[int, int, int]) -> None:
    """Draw a simple line icon for the role, centered at (cx, cy), about 2*s wide."""
    w = max(4, int(s * 0.12))
    if role == "guardian":
        pts = [(cx, cy - s), (cx + s * 0.85, cy - s * 0.6), (cx + s * 0.75, cy + s * 0.25),
               (cx, cy + s), (cx - s * 0.75, cy + s * 0.25), (cx - s * 0.85, cy - s * 0.6)]
        d.polygon(pts, outline=color, width=w)
        d.line([(cx - s * 0.38, cy), (cx - s * 0.08, cy + s * 0.32), (cx + s * 0.42, cy - s * 0.3)],
               fill=color, width=w, joint="curve")
    elif role == "treasury":
        d.ellipse((cx - s, cy - s, cx + s, cy + s), outline=color, width=w)
        d.ellipse((cx - s * 0.72, cy - s * 0.72, cx + s * 0.72, cy + s * 0.72), outline=color, width=max(2, w // 2))
        font = ImageFont.truetype(FONT_BOLD, int(s * 1.0))
        d.text((cx, cy), "$", fill=color, font=font, anchor="mm")
    elif role == "triage_lead":
        d.polygon([(cx - s, cy - s * 0.8), (cx + s, cy - s * 0.8), (cx + s * 0.22, cy + s * 0.1),
                   (cx - s * 0.22, cy + s * 0.1)], outline=color, width=w)
        d.rectangle((cx - s * 0.22, cy + s * 0.1, cx + s * 0.22, cy + s * 0.9), outline=color, width=w)
    elif role == "enricher":
        d.ellipse((cx - s, cy - s, cx + s, cy + s), outline=color, width=w)
        d.ellipse((cx - s * 0.42, cy - s, cx + s * 0.42, cy + s), outline=color, width=max(2, w // 2))
        d.line([(cx - s, cy), (cx + s, cy)], fill=color, width=max(2, w // 2))
        for k in (-0.5, 0.5):
            half = s * math.sqrt(1 - k * k)
            d.line([(cx - half, cy + s * k), (cx + half, cy + s * k)], fill=color, width=max(2, w // 2))
    elif role == "investigator":
        r = s * 0.62
        ox, oy = cx - s * 0.22, cy - s * 0.22
        d.ellipse((ox - r, oy - r, ox + r, oy + r), outline=color, width=w)
        d.line([(ox + r * 0.72, oy + r * 0.72), (cx + s * 0.95, cy + s * 0.95)], fill=color, width=int(w * 1.6))
    elif role == "reporter":
        d.rounded_rectangle((cx - s * 0.72, cy - s, cx + s * 0.72, cy + s), radius=int(s * 0.15),
                            outline=color, width=w)
        for i, length in enumerate((1.0, 0.8, 1.0, 0.55)):
            y = cy - s * 0.5 + i * s * 0.35
            d.line([(cx - s * 0.42, y), (cx - s * 0.42 + s * 0.84 * length, y)], fill=color, width=max(3, w // 2))


def avatar(role: str) -> Image.Image:
    size = 512
    _, _, color = ROLES[role]
    img = gradient((size, size)).convert("RGBA")
    glow(img, (size // 2, size // 2), 200, color)
    d = ImageDraw.Draw(img)
    d.ellipse((56, 56, size - 56, size - 56), outline=(*color, 255), width=10)
    icon(d, role, size // 2, size // 2, 120, color)
    return img.convert("RGB")


def banner(role: str) -> Image.Image:
    w, h = 1500, 500
    name, tagline, color = ROLES[role]
    img = gradient((w, h)).convert("RGBA")
    glow(img, (1220, 250), 260, color)
    d = ImageDraw.Draw(img)
    icon(d, role, 1220, 250, 130, color)
    kicker = "GUARDIAN" if role == "guardian" else "GUARDIAN TEAM"
    d.text((112, 100), kicker, fill=color, font=ImageFont.truetype(FONT_BOLD, 30))
    d.text((110, 150), name, fill=WHITE, font=ImageFont.truetype(FONT_BOLD, 84))
    d.text((112, 270), tagline, fill=(200, 210, 235), font=ImageFont.truetype(FONT, 40))
    d.rounded_rectangle((110, 352, 128, 370), radius=4, fill=color)
    d.text((142, 345), "Hire AI agents with a hard budget. Money follows progress.", fill=(150, 165, 200),
           font=ImageFont.truetype(FONT, 28))
    return img.convert("RGB")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for role in ROLES:
        avatar(role).save(OUT / f"{role}.png", optimize=True)
        banner(role).save(OUT / f"{role}-banner.png", optimize=True)
        print(f"Wrote {role}.png and {role}-banner.png")


if __name__ == "__main__":
    main()
