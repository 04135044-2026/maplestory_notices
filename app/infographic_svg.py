"""Measured task cards for the portrait infographic and transparent PNG crops."""

import base64
import re
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape
from io import BytesIO
from itertools import product
from pathlib import Path
from zipfile import ZipFile

from fontTools import subset
from fontTools.ttLib import TTFont
from PIL import Image, ImageChops, ImageFilter, ImageFont, ImageOps
from resvg_py import svg_to_bytes

from app.key_terms import key_term_spans

FONT_PATH = Path(__file__).parent / "assets/fonts/NotoSansTC.ttf"
HEIGHT = 1920
SAFE_BOTTOM = 1560
WIDTH = 960
OVERFLOW = "內容太多，超出版面"


@dataclass(frozen=True)
class Theme:
    wash: str
    title: str
    outline: str
    date: str
    date_text: str
    panel: str
    ink: str
    border: str
    stroke: int
    radius: int
    heading: str
    accent: str
    accent_text: str
    condition: str
    tip: str
    tip_text: str
    past_ink: str | None = None


THEMES = {
    "over": Theme(
        "06060c",
        "ffffff",
        "0a0a10",
        "ff6a2a",
        "170600",
        "14161f",
        "ffffff",
        "8fa3b8",
        4,
        0,
        "ffb07a",
        "ff6a2a",
        "170600",
        "ff9a5a",
        "dfe8f0",
        "14161f",
    ),
    "blood": Theme(
        "18050e",
        "ffe3e8",
        "4d0014",
        "c3122f",
        "ffffff",
        "200c18",
        "ffe9ee",
        "8f1f3a",
        4,
        0,
        "ff9db0",
        "c3122f",
        "ffffff",
        "ff8197",
        "ffe3e8",
        "5a0018",
    ),
    "hud": Theme(
        "082e5c",
        "ffffff",
        "0b4a86",
        "7df3ff",
        "06335f",
        "0c3f74",
        "f0fdff",
        "6fe6ff",
        4,
        26,
        "9df3ff",
        "8a5cf0",
        "ffffff",
        "8af0ff",
        "8a4bea",
        "ffffff",
    ),
    "neon": Theme(
        "2c0e62",
        "ffffff",
        "6a1fb0",
        "5dffc4",
        "2b0b55",
        "33106b",
        "ffffff",
        "ff6fd8",
        5,
        0,
        "ffb3ec",
        "5dffc4",
        "2b0b55",
        "5dffc4",
        "5dffc4",
        "2b0b55",
    ),
    "wood": Theme(
        "4a2812",
        "fff8dc",
        "7a4518",
        "fff3c4",
        "7a3d0c",
        "fff6da",
        "4a2a12",
        "7a4518",
        7,
        22,
        "fff0b8",
        "6da62a",
        "ffffff",
        "b0440a",
        "f5b921",
        "4a2404",
    ),
    "flame": Theme(
        "081852",
        "ffffff",
        "0a49b8",
        "a6e22a",
        "12330a",
        "0f2a6c",
        "eef6ff",
        "2f7df0",
        5,
        18,
        "79d2ff",
        "a6e22a",
        "12330a",
        "bdf04a",
        "ff7a1f",
        "2a0d00",
    ),
}


def crop_background(content, settings, width=1080):
    with Image.open(BytesIO(content)) as image:
        rgb = ImageOps.exif_transpose(image).convert("RGBA")
        zoom = settings.get("zoom", 1)
        height = settings.get("height", HEIGHT)
        x, y = settings.get("x", 0.5), settings.get("y", 0.5)
        w, h = rgb.width / zoom, rgb.height / zoom
        scale = min(w / 1080, h / height)
        # Rounding at full width can put the crop just outside the image.
        w, h = min(w, 1080 * scale), min(h, height * scale)
        left, up = (rgb.width - w) * x, (rgb.height - h) * y
        return rgb.resize(
            (width, max(1, round(height * width / 1080))),
            Image.Resampling.LANCZOS,
            box=(left, up, min(rgb.width, left + w), min(rgb.height, up + h)),
        )


def prepare_background(jpeg, blur=1, *, top=None, bottom=None, wash="000000"):
    """Fit the chosen area of each source before embedding a local JPEG."""
    canvas = Image.new("RGB", (1080, HEIGHT), "#" + wash)

    def place(content, settings, lower=False):
        strip = crop_background(content, settings)
        if blur:
            strip = (
                strip.convert("RGBa")
                .filter(ImageFilter.GaussianBlur(blur))
                .convert("RGBA")
            )
        h = strip.height
        alpha = strip.getchannel("A")
        if h < HEIGHT:
            values = bytes(
                min(255, round(255 * (h - i) / (0.38 * h))) for i in range(h)
            )
            ramp = Image.frombytes("L", (1, h), values[::-1] if lower else values)
            alpha = ImageChops.multiply(
                alpha, ramp.resize(strip.size, Image.Resampling.NEAREST)
            )
        canvas.paste(strip, (0, HEIGHT - h if lower else 0), alpha)

    place(jpeg, top or {})
    if bottom:
        place(*bottom, lower=True)
    buffer = BytesIO()
    canvas.save(buffer, "JPEG", quality=94)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


@lru_cache(maxsize=1)
def font():
    return TTFont(FONT_PATH)


@lru_cache(maxsize=3)
def metrics(weight):
    face = ImageFont.truetype(str(FONT_PATH), 1000)
    face.set_variation_by_axes([weight])
    return face


@lru_cache(maxsize=16384)
def advance(char, weight):
    return metrics(weight).getlength(char) / 1000


def normalize_spaces(text):
    return " ".join(str(text).replace("　", "\ue000").split()).replace("\ue000", "　")


def clean(text):
    cmap = font().getBestCmap()
    text = normalize_spaces(text)
    return "".join(c if ord(c) in cmap else "?" for c in text)


def text_width(text, size, weight=900):
    return sum(advance(c, weight) for c in text) * size


def can_break(left, right):
    if left[-1] in "（(「『【[<《×" or right in "。，、；：！？）)」』】]}%.,:;!?":
        return False
    return not re.fullmatch(r"[A-Za-z0-9/]{2}", left[-1] + right)


def wrap(text, size, width, weight=900):
    lines = []
    line = ""
    used = 0
    for char in clean(text):
        w = advance(char, weight) * size
        if line and used + w > width + 0.001:
            cut = len(line)
            while cut and not can_break(
                line[:cut], line[cut] if cut < len(line) else char
            ):
                cut -= 1
            cut = cut or len(line)
            lines.append(line[:cut].rstrip())
            line = line[cut:].lstrip()
            used = text_width(line, size, weight)
        if line or not char.isspace():
            line += char
            used += w
    if line:
        lines.append(line)
    return lines


@lru_cache(maxsize=32)
def embedded_font(characters):
    face = TTFont(FONT_PATH, recalcTimestamp=False)
    worker = subset.Subsetter()
    worker.populate(text=characters)
    worker.subset(face)
    buffer = BytesIO()
    face.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


@dataclass
class Frame:
    top: int
    height: int
    lines: list[dict]
    text: str
    width: int
    size: int
    weight: int


@dataclass
class Card:
    key: str
    theme: Theme
    y: int = 0
    height: int = 0
    elements: list[str] = field(default_factory=list)
    frames: list[Frame] = field(default_factory=list)

    @property
    def lines(self):
        return [line for frame in self.frames for line in frame.lines]

    def rect(self, x, y, width, height, color, border=False, radius=None):
        t = self.theme
        stroke = f' stroke="#{t.border}" stroke-width="{t.stroke}"' if border else ""
        radius = t.radius if radius is None else radius
        self.elements.append(
            f'<rect x="{x}" y="{y}" width="{width}" height="{height}"'
            f' rx="{radius}" fill="#{color}"{stroke}/>'
        )

    def text(
        self,
        value,
        x,
        y,
        width,
        size,
        color,
        weight=700,
        *,
        center=False,
        outline=False,
        marks=None,
    ):
        start = y
        lines = []
        normalized = clean(value)
        offset = 0
        for line in wrap(value, size, width, weight):
            length = text_width(line, size, weight)
            left = x + (width - length) / 2 if center else x
            height = round(size * 1.24)
            stroke = (
                f' stroke="#{self.theme.outline}"'
                f' stroke-width="{16 if size >= 80 else 6}"'
                f' stroke-linejoin="round" paint-order="stroke fill"'
                if outline
                else ""
            )
            offset = normalized.index(line, offset)
            end = offset + len(line)
            for left_index, right_index, marked in line_runs(offset, end, marks):
                pos = left + text_width(normalized[offset:left_index], size, weight)
                content = normalized[left_index:right_index]
                ink = color
                if marked:
                    self.rect(
                        pos - 3,
                        y + round(size * 0.09),
                        text_width(content, size, weight) + 6,
                        round(size * 1.12),
                        marks["color"],
                        radius=6,
                    )
                    ink = marks["ink"]
                border = "" if marked else stroke
                self.elements.append(
                    f'<text x="{pos:g}" y="{y + size}" font-size="{size}"'
                    f' font-weight="{900 if marked else weight}" '
                    f'fill="#{ink}" xml:space="preserve"{border}>'
                    f"{escape(content)}</text>"
                )
            offset = end
            lines.append(
                dict(
                    text=line,
                    x=left,
                    y=y,
                    size=size,
                    width=width,
                    height=height,
                    weight=weight,
                )
            )
            y += height
        if lines:
            self.frames.append(
                Frame(start, y - start, lines, value, width, size, weight)
            )
        self.height = max(self.height, y)
        return y

    def panel(self, top=5, pad=12, *, fill=None):
        self.height += pad
        self.rect(60, top, WIDTH, self.height - top - 5, fill or self.theme.panel, True)
        self.elements.insert(0, self.elements.pop())

    def heading(self, value):
        self.rect(60, 10, 14, 40, self.theme.accent, radius=4)
        self.text(
            value,
            94,
            0,
            920,
            46,
            self.theme.heading,
            900,
            outline=bool(self.theme.past_ink),
        )

    def issues(self):
        if not self.frames or any(not f.lines for f in self.frames):
            yield f"{self.key}: empty"
        for i, frame in enumerate(self.frames):
            bottom = frame.top + frame.height
            expected = wrap(frame.text, frame.size, frame.width, frame.weight)
            if expected != [line["text"] for line in frame.lines]:
                yield f"{self.key}/{i}: missing text"
            required = round(frame.size * 1.24) * len(expected)
            if (
                required > frame.height
                or frame.top < 0
                or bottom > self.height
                or any(
                    line["y"] < frame.top
                    or line["y"] + max(line["height"], round(line["size"] * 1.24))
                    > bottom
                    for line in frame.lines
                )
            ):
                yield f"{self.key}/{i}: height"
            for line in frame.lines:
                w = text_width(line["text"], line["size"], line["weight"])
                if (
                    w > line["width"] + 0.01
                    or line["x"] < 60
                    or line["x"] + w > 1020.01
                ):
                    yield f"{self.key}/{i}: width"


@dataclass
class Infographic:
    cards: list[Card]
    theme: Theme
    background: str
    opacity: float = 1
    dim: float = 0.4

    def issues(self):
        problems = []
        previous = 0
        for card in self.cards:
            problems.extend(card.issues())
            if card.y < previous:
                problems.append(f"{card.key}: overlap")
            previous = card.y + card.height
        if previous > SAFE_BOTTOM:
            problems.append(OVERFLOW)
        return problems

    def backdrop(self):
        image = ""
        if self.background:
            image = (
                f'<image width="1080" height="1920" opacity="{self.opacity:g}"'
                f' xlink:href="data:image/jpeg;base64,{self.background}"/>'
            )
        return (
            '<defs><linearGradient id="shade" x2="0" y2="1">'
            + "".join(
                f'<stop offset="{pos}%" stop-color="#{self.theme.wash}"'
                f' stop-opacity="{opacity:g}"/>'
                for pos, opacity in [
                    (0, self.dim * 0.35),
                    (27, self.dim),
                    (78, self.dim),
                    (100, self.dim * 0.5),
                ]
            )
            + "</linearGradient></defs>"
            + f'<rect width="1080" height="1920" fill="#{self.theme.wash}"/>'
            + image
            + '<rect width="1080" height="1920" fill="url(#shade)"/>'
        )

    def svg(self, card_key=None, *, embed=True):
        chosen = [c for c in self.cards if card_key is None or c.key == card_key]
        if not chosen and card_key is not None:
            raise ValueError("Unknown infographic card")
        full = card_key is None
        height = HEIGHT if full else chosen[0].height
        warning = full and bool(self.issues())
        view_height = (
            max(HEIGHT, chosen[-1].y + chosen[-1].height + 30)
            if full and chosen
            else height
        )
        style = ""
        if embed and chosen:
            characters = "".join(
                sorted(
                    {c for card in chosen for line in card.lines for c in line["text"]}
                )
            )
            encoded = embedded_font(characters + (OVERFLOW if warning else ""))
            style = (
                f"@font-face{{font-family:InfographicNoto;"
                f"src:url(data:font/ttf;base64,{encoded})"
                f' format("truetype");font-weight:500 900}}'
            )
        groups = "".join(
            f'<g id="{card.key}" transform="translate(0 {card.y if full else 0})"'
            f">{''.join(card.elements)}</g>"
            for card in chosen
        )
        if warning:
            groups += (
                '<text x="60" y="55" font-size="42" fill="white"'
                + (
                    ' stroke="black" stroke-width="6" paint-order="stroke fill"'
                    if self.theme.past_ink
                    else ""
                )
                + f">{OVERFLOW}</text>"
            )
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg"'
            f' xmlns:xlink="http://www.w3.org/1999/xlink"'
            f' width="1080" height="{height}" '
            f'viewBox="0 0 1080 {view_height}" role="img" aria-label="活動一圖懶人包">'
            f'<style>{style}text{{font-family:InfographicNoto,"Noto Sans TC";'
            f"font-kerning:none;font-variant-ligatures:none}}</style>"
            + (self.backdrop() if full else "")
            + groups
            + "</svg>"
        )

    def png(self, card_key=None):
        return svg_to_bytes(
            svg_string=self.svg(card_key, embed=False),
            skip_system_fonts=True,
            font_files=[str(FONT_PATH)],
        )

    def archive(self):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("0-full.png", self.png())
            for index, card in enumerate(self.cards, 1):
                archive.writestr(f"{index}-{card.key}.png", self.png(card.key))
        return buffer.getvalue()


def header(data, theme):
    card = Card("title", theme)
    title = data["title"].strip()
    size = 112 if len(title) <= 8 else 88
    while size > 80 and len(wrap(title, size, WIDTH)) > 1:
        size -= 2
    if len(wrap(title, size, WIDTH)) > 1:
        size = 80
    y = (
        card.text(title, 60, 10, WIDTH, size, theme.title, 900, outline=True)
        if title.strip()
        else 0
    )
    if data["date"].strip():
        size = 58 if text_width(data["date"], 58) < 900 else 44
        width = min(960, round(text_width(data["date"], size)) + 54)
        y += 14
        end = card.text(data["date"], 86, y + 6, width - 52, size, theme.date_text, 900)
        card.rect(60, y, width, end - y + 12, theme.date, radius=0)
        card.elements.insert(0, card.elements.pop())
        card.height = end + 12
    return card


def line_runs(start, end, marks):
    """Intersect this wrapped line with the saved spans in normalized text."""
    cursor = start
    for first, last in marks["ranges"] if marks else ():
        if first >= end:
            break
        if last <= start:
            continue
        if first > cursor:
            yield cursor, first, False
        cursor = min(last, end)
        yield max(start, first), cursor, True
    if cursor < end:
        yield cursor, end, False


def row_marks(value, label, edits):
    # Match literal text before unsupported glyphs are replaced with question marks.
    text = normalize_spaces(value)
    cancelled = set(edits.get("cancel", []))
    spans = [
        (start, end, "cancel", text[start:end])
        for start, end in key_term_spans(text, label)
        if text[start:end] not in cancelled
    ]
    for word in set(edits.get("add", [])):
        if not word:
            continue
        start = text.find(word)
        while start != -1:
            spans.append((start, start + len(word), "add", word))
            start = text.find(word, start + 1)

    # Keep the contributing words for one-click cancellation of a merged run.
    ranges, sources = [], []
    for start, end, kind, word in sorted(spans):
        if ranges and start < ranges[-1][1]:
            ranges[-1][1] = max(ranges[-1][1], end)
        else:
            ranges.append([start, end])
            sources.append({"add": [], "cancel": []})
        if word not in sources[-1][kind]:
            sources[-1][kind].append(word)
    return ranges, sources


def automatic_marks(data, edits=None, steps=None):
    edits = edits or {}
    labels = {
        "requirements": "參加資格",
        "steps": "步驟",
        "limits": "限制",
        "extra": "限制",
        "advice": "限制",
    }
    ranges, sources = {}, {}
    # Empty step boxes are omitted in the picture but keep their field identities.
    indices = [i for i, step in enumerate(steps or data["steps"]) if step.strip()]
    extra_heading = next(
        (i for i, line in enumerate(data["extra"]) if line.strip()), -1
    )
    for key, label in labels.items():
        rows = [data[key]] if key == "advice" else data[key]
        ranges[key], sources[key] = [], []
        for i, value in enumerate(rows):
            field = f"steps.{indices[i]}" if key == "steps" else key
            if key == "extra" and i == extra_heading:
                spans, words = [], []
            else:
                spans, words = row_marks(value, label, edits.get(field, {}))
            ranges[key].append(spans)
            sources[key].append(words)
    return {"color": "FFE066", "ink": "000000", "ranges": ranges, "sources": sources}


def mark_style(data, key, index):
    marks = data["marks"]
    return {
        "color": marks["color"],
        "ink": marks.get("ink", "000000"),
        "ranges": marks["ranges"][key][index],
    }


def section(data, key, heading, rows, theme, size, side):
    card = Card(key, theme)
    if side:
        card.text(heading, 84, 16, 170, 40, theme.condition, 900)
        start = 16
        left = 264
        top = 5
    else:
        card.heading(heading)
        top = card.height + 4
        start = top + 8
        left = 84
    for index, value in rows:
        start = card.text(
            value,
            left,
            start,
            996 - left,
            size,
            theme.ink,
            marks=mark_style(data, key, index),
        )
    card.panel(top, 12 if side else 14)
    return card


def schedule(data, theme, size):
    result = []
    entries = [
        (
            d["date"].strftime("%m/%d").replace("/0", "/").lstrip("0"),
            d["offers"],
            d["state"],
        )
        for d in data["days"]
        if any(v.strip() for v in d["offers"])
    ]
    if any(v.strip() for v in data["common"]):
        entries.append(("每週都有", data["common"], "common"))
    for i, (label, offers, state) in enumerate(entries):
        card = Card("day-" + str(i + 1), theme)
        active = state == "next"
        # Fade the text against a solid panel when a theme supplies a muted ink.
        muted = theme.past_ink if state == "past" else None
        label_width = 224 if state == "common" else 184
        y = 12
        for item in offers:
            if not item.strip():
                continue
            y = card.text(
                item,
                60 + label_width,
                y,
                WIDTH - label_width - 18,
                size,
                "170600" if active else muted or theme.ink,
            )
        card.height = max(card.height, 68)
        card.text(
            label,
            74,
            (card.height - 56) // 2,
            label_width - 24,
            40 if state == "common" else 46,
            "170600" if active else muted or theme.condition,
            900,
        )
        card.panel(pad=12, fill="ff6a2a" if active else theme.panel)
        if state == "past" and not muted:
            card.elements = [f'<g opacity=".72">{"".join(card.elements)}</g>']
        result.append(card)
    return result


def steps_card(data, t, size):
    card = Card("steps", t)
    card.heading("怎麼玩")
    for i, step in enumerate(data["steps"], 1):
        y = card.height + 10
        card.rect(60, y, 60, 60, t.accent, radius=min(30, t.radius))
        card.text(str(i), 60, y + 4, 60, 40, t.accent_text, 900, center=True)
        card.text(
            step,
            140,
            y,
            880,
            size,
            t.title,
            outline=True,
            marks=mark_style(data, "steps", i - 1),
        )
        card.height = max(card.height, y + 60)
    return card


def reward_name(row):
    q = row["quantity"]
    if row["source"] and str(q) == "1":
        return row["name"]
    return row["name"] + (f" ×{q}" if q not in (None, "") else "")


def condition_lines(row, width):
    label = row["label"]
    if row.get("recipient") and text_width(label, 40) > width:
        return label.removesuffix(f"（{row['recipient']}）"), f"（{row['recipient']}）"
    return label, ""


def rewards_card(data, t, size):
    card = Card("rewards", t)
    card.heading(data["reward_title"])
    pictures = [r for r in data["rewards"] if r.get("image")]
    rows = [r for r in data["rewards"] if not r.get("image")]
    if len(pictures) > 3:
        raise ValueError("最多 3 項獎勵可放圖")
    if pictures:
        w = (WIDTH + 12) // len(pictures)
        y = card.height + 12
        for i, row in enumerate(pictures):
            x = 60 + i * w
            # Draft sizing precedes image loading. Digests occupy the same fixed frame.
            image = (
                base64.b64encode(row["image"]).decode("ascii")
                if isinstance(row["image"], bytes)
                else ""
            )
            card.elements.append(
                f'<image x="{x + 8}" y="{y}" width="{w - 28}" height="200"'
                f' xlink:href="data:image/png;base64,{image}"/>'
            )
            end = y + 208
            for part in condition_lines(row, w - 36):
                end = card.text(
                    part, x + 12, end, w - 36, 40, t.condition, 900, center=True
                )
            card.text(reward_name(row), x + 12, end, w - 36, 40, t.ink, center=True)
        for i in range(len(pictures)):
            card.rect(60 + i * w, y - 5, w - 12, card.height - y + 15, t.panel, True)
            card.elements.insert(0, card.elements.pop())
        card.height += 20
    if rows:
        start = card.height + 8
        col = min(
            450,
            max(
                (
                    round(text_width(part, 40)) + 30
                    for r in rows
                    if r["label"]
                    for part in condition_lines(r, 432)
                ),
                default=0,
            ),
        )
        for i, row in enumerate(rows):
            y = card.height + 17
            if i:
                card.rect(78, y - 9, 924, 2, t.border)
            if row["label"]:
                label, suffix = condition_lines(row, col - 18)
                end = card.text(label, 82, y, col - 18, 40, t.condition, 900)
                if suffix:
                    card.text(
                        suffix, 82, end, col - 18, 40, t.condition, 900, center=True
                    )
            card.text(reward_name(row), 82 + col, y, 916 - col, size, t.ink)
            card.height += 4
        card.panel(start, 16)
    if data["reward_footer"]:
        card.text(
            data["reward_footer"],
            60,
            card.height + 6,
            WIDTH,
            40,
            t.title,
            outline=True,
        )
    return card


def render_infographic(data, *, background=""):
    theme = Theme(**data["palette"]) if "palette" in data else THEMES[data["theme"]]
    sizes = [42, 40, 38, 36, 34] if data["days"] else [46, 44, 42, 40]
    for side, size in product((False, True), sizes):
        body = max(40, size)
        cards = (
            [header(data, theme)]
            if data["title"].strip() or data["date"].strip()
            else []
        )
        if data["requirements"]:
            cards.append(
                section(
                    data,
                    "requirements",
                    "參加條件",
                    enumerate(data["requirements"]),
                    theme,
                    body,
                    side,
                )
            )
        cards.extend(schedule(data, theme, size))
        if data["steps"]:
            cards.append(steps_card(data, theme, body))
        if data["rewards"]:
            cards.append(rewards_card(data, theme, max(40, min(42, size))))
        if data["limits"]:
            cards.append(
                section(
                    data, "limits", "限制", enumerate(data["limits"]), theme, body, side
                )
            )
        extra = [(i, v) for i, v in enumerate(data["extra"]) if v.strip()]
        if extra:
            _, heading = extra.pop(0)
            cards.append(
                section(
                    data, "extra", heading, extra, theme, body, side and bool(extra)
                )
            )
        tip = data["advice"].strip()
        if tip:
            card = Card("advice", theme)
            card.text(
                tip,
                86,
                16,
                908,
                body,
                theme.tip_text,
                900,
                marks=mark_style(data, "advice", 0),
            )
            card.panel(pad=20, fill=theme.tip)
            cards.append(card)
        top = 84
        gap = 6 if data["days"] or side else 10
        free = SAFE_BOTTOM - top - sum(c.height for c in cards)
        if free >= gap * (len(cards) - 1):
            break
    if cards:
        cards[0].y = top
    if len(cards) > 1:
        gap = max(gap, min(160, free // (len(cards) - 1)))
        for previous, card in zip(cards, cards[1:], strict=False):
            card.y = previous.y + previous.height + gap
    return Infographic(
        cards, theme, background, data.get("opacity", 1), data.get("dim", 0.4)
    )
