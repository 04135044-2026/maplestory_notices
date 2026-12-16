"""Bounded SVG cards, measured with the bundled Noto Sans TC font."""

import base64
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape
from io import BytesIO
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

FONT_PATH = Path(__file__).parent / "assets/fonts/NotoSansTC.ttf"
MAX_HEIGHTS = {
    "title": 360,
    "number": 290,
    "steps": 320,
    "rewards": 410,
    "limits": 260,
    "advice": 190,
}
NAVY, ORANGE, INK = "#153552", "#d75a13", "#233e52"
WIDTH, HEIGHT, INNER = 1080, 1920, 920


@lru_cache(maxsize=1)
def font():
    return instantiateVariableFont(TTFont(FONT_PATH), {"wght": 400})


def clean(text):
    cmap = font().getBestCmap()
    return "".join(
        c if ord(c) in cmap else "?"
        for c in " ".join(str(text).replace("　", "\ue000").split()).replace(
            "\ue000", "　"
        )
    )


def text_width(text, size):
    face = font()
    cmap, metrics = face.getBestCmap(), face["hmtx"].metrics
    return (
        sum(metrics[cmap[ord(c)]][0] for c in clean(text))
        * size
        / face["head"].unitsPerEm
    )


def wrap(text, size, width, max_lines):
    """Use advances for mixed scripts; reserve ellipsis space on the final line."""
    text = clean(text)
    lines, line = [], ""
    for char in text:
        if text_width(line + char, size) <= width:
            line += char
        else:
            lines.append(line.rstrip())
            line = char.lstrip()
    if line:
        lines.append(line.rstrip())
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and text_width(last + "…", size) > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


@lru_cache(maxsize=32)
def embedded_font(characters):
    face = deepcopy(font())
    options = subset.Options()
    options.recalc_timestamp = False
    worker = subset.Subsetter(options=options)
    worker.populate(text=characters)
    worker.subset(face)
    buffer = BytesIO()
    face.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


@dataclass
class Card:
    key: str
    y: int
    height: int = 0
    elements: list[str] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)

    def text(
        self,
        text,
        y,
        *,
        size=36,
        width=INNER,
        max_lines=2,
        x=80,
        color=INK,
        line_height=None,
        centered=False,
    ):
        line_height = line_height or round(size * 1.25)
        lines = wrap(text, size, width, max_lines)
        for index, line in enumerate(lines):
            top = y + index * line_height
            line_x = x + (width - text_width(line, size)) / 2 if centered else x
            # Baselines reserve ascenders and descenders inside each line box.
            self.elements.append(
                f'<text x="{line_x}" y="{top + size}" font-size="{size}" '
                f'fill="{color}" xml:space="preserve">{escape(line)}</text>'
            )
            self.lines.append(
                {
                    "text": line,
                    "size": size,
                    "width": width,
                    "x": line_x,
                    "centered": centered,
                    "y": top,
                    "height": line_height,
                }
            )
        return y + len(lines) * line_height

    def finish(self, bottom):
        self.height = bottom + 24
        if self.height > MAX_HEIGHTS[self.key]:
            raise ValueError(f"Infographic card too tall: {self.key}")
        for line in self.lines:
            if text_width(line["text"], line["size"]) > line["width"] + 0.01:
                raise ValueError("Infographic line exceeds its width")
            if line["y"] < 0 or line["y"] + line["height"] > self.height:
                raise ValueError("Infographic line exceeds its height")


@dataclass
class Infographic:
    cards: list[Card]

    def svg(self, card_key=None):
        chosen = (
            self.cards
            if card_key is None
            else [c for c in self.cards if c.key == card_key]
        )
        if not chosen:
            raise ValueError("Unknown infographic card")
        height = HEIGHT if card_key is None else chosen[0].height
        characters = "".join(
            sorted(
                set("".join(line["text"] for card in self.cards for line in card.lines))
            )
        )
        encoded = embedded_font(characters)
        groups = []
        for card in chosen:
            background = "#fff0dc" if card.key in {"number", "advice"} else "#ffffff"
            groups.append(
                f'<g id="{card.key}" '
                f'transform="translate(0 {card.y if card_key is None else 0})">'
                f'<rect x="48" width="984" height="{card.height}" rx="24" '
                f'fill="{background}"/>{"".join(card.elements)}</g>'
            )
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="{height}" '
            f'viewBox="0 0 1080 {height}" role="img" aria-label="活動一圖懶人包">'
            f"<style>@font-face{{font-family:InfographicNoto;src:url(data:font/ttf;base64,"
            f'{encoded}) format("truetype");font-weight:400}}'
            'text{font-family:InfographicNoto,"Noto Sans TC";font-weight:400;'
            "font-kerning:none;font-variant-ligatures:none}</style>"
            f'<rect width="1080" height="{height}" fill="#eef3f7"/>'
            + "".join(groups)
            + "</svg>"
        )


def render_infographic(data):
    cards = []

    def new(key):
        card = Card(key, 40 if not cards else cards[-1].y + cards[-1].height + 20)
        cards.append(card)
        return card

    title = new("title")
    y = title.text(data["title"], 20, size=52, line_height=64, color=NAVY)
    if data["eligibility"]:
        y = title.text(data["eligibility"], y + 8, size=28, line_height=36)
    for period in data["periods"]:
        y = title.text(
            f"{period['label']}  {period['text']}",
            y + 8,
            size=28,
            max_lines=1,
            line_height=36,
            color=NAVY,
        )
        title.elements.append(
            f'<path d="M80 {y + 2}H1000" stroke="#8ca7bc" stroke-width="4"/>'
        )
    title.finish(y + 4)

    if data["big_number"]:
        number = new("number")
        y = number.text(
            data["big_number"], 10, size=160, color=ORANGE, max_lines=1, centered=True
        )
        if data["number_label"]:
            y = number.text(
                data["number_label"], y, size=32, max_lines=1, centered=True
            )
        number.finish(y)

    if data["steps"]:
        steps = new("steps")
        steps.text("怎麼做", 16, size=36, max_lines=1, color=NAVY)
        # Four nodes in a two-row route; the third continues below the second.
        positions = [(80, 76), (570, 76), (570, 200), (80, 200)]
        arrows = [
            "M510 118h30l-9 -9m9 9l-9 9",
            "M785 165v30l-9 -9m9 9l9 -9",
            "M550 242h-30l9 -9m-9 9l9 9",
        ]
        for index, text in enumerate(data["steps"]):
            x, top = positions[index]
            steps.elements.append(
                f'<rect x="{x}" y="{top}" width="430" height="84" '
                'rx="12" fill="#edf3f8"/>'
            )
            node_lines = wrap(text, 28, 406, 2)
            steps.text(
                text,
                top + (84 - len(node_lines) * 36) / 2,
                size=28,
                width=406,
                x=x + 12,
                line_height=36,
            )
            if index < len(data["steps"]) - 1:
                steps.elements.append(
                    f'<path d="{arrows[index]}" stroke="{ORANGE}" '
                    'stroke-width="4" fill="none"/>'
                )
        steps.finish(284 if len(data["steps"]) > 2 else 160)

    if data["rewards"] or data["remaining"]:
        rewards = new("rewards")
        y = rewards.text("重點獎勵", 16, size=36, max_lines=1, color=NAVY) + 10
        for reward in data["rewards"]:
            quantity = reward["quantity"]
            suffix = f" ×{quantity}" if quantity not in (None, "") else ""
            # Reserve quantity space so long names cannot hide the amount.
            suffix = " " + "".join(wrap(suffix.strip(), 32, 268, 1)) if suffix else ""
            name = "".join(
                wrap(reward["name"], 32, INNER - 40 - text_width(suffix, 32), 1)
            )
            y = rewards.text(
                "• " + name + suffix, y, size=32, max_lines=1, line_height=48
            )
        if data["remaining"]:
            y = rewards.text(
                f"其餘 {data['remaining']} 項見網站",
                y + 8,
                size=28,
                max_lines=1,
                color=ORANGE,
            )
        rewards.finish(y)

    if data["limits"]:
        limits = new("limits")
        y = limits.text("！ 限制", 16, size=36, max_lines=1, color=ORANGE) + 8
        for limit in data["limits"]:
            y = limits.text(limit, y, size=32, line_height=37) + 8
        limits.finish(y)

    if data["advice"]:
        advice = new("advice")
        y = advice.text("一句話建議", 16, size=32, max_lines=1, color=ORANGE) + 8
        y = advice.text(data["advice"], y, size=32, max_lines=3, line_height=34)
        advice.finish(y)

    if cards[-1].y + cards[-1].height > HEIGHT - 40:
        raise ValueError("Infographic exceeds the canvas")
    offset = (HEIGHT - (cards[-1].y + cards[-1].height - cards[0].y)) // 2 - cards[0].y
    for card in cards:
        card.y += offset
    return Infographic(cards)
