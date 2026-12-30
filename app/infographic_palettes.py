"""Suggest colors from visible artwork and assign text for each surface."""

from colorsys import hls_to_rgb, rgb_to_hsv
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.infographic_svg import Theme, crop_background

THEME_NAMES = {
    "over": "改版標題",
    "blood": "暗紅",
    "hud": "藍綠",
    "neon": "紫與薄荷",
    "wood": "木色",
    "flame": "深藍與萊姆",
}
Color = Annotated[str, StringConstraints(pattern=r"^[0-9a-fA-F]{6}$", to_lower=True)]


class Colors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base: Color
    main: Color
    tip: Color

    def theme(self):
        panel = mix(self.base, "ffffff", 0.6 if luminance(self.base) > 0.3 else 0.06)
        ink = foreground(panel)
        accent_text = foreground(self.main)
        return Theme(
            wash=self.base,
            title=foreground(self.base),
            outline=self.base,
            date=self.main,
            date_text=accent_text,
            panel=panel,
            ink=ink,
            past_ink=readable(mix(ink, panel, 0.28), panel, 4.5),
            border=mix(panel, ink, 0.22),
            stroke=4,
            radius=14,
            heading=readable(self.main, self.base, 4.5),
            accent=self.main,
            accent_text=accent_text,
            condition=readable(self.main, panel, 4.5),
            tip=self.tip,
            tip_text=foreground(self.tip),
        )


def rgb(color):
    return bytes.fromhex(color)


def luminance(color):
    def linear(value):
        v = value / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = map(linear, rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    dark, light = sorted((luminance(a), luminance(b)))
    return (light + 0.05) / (dark + 0.05)


def foreground(background):
    return max(("000000", "ffffff"), key=lambda color: contrast(color, background))


def mix(first, second, ratio):
    return bytes(
        round(a + (b - a) * ratio) for a, b in zip(rgb(first), rgb(second), strict=True)
    ).hex()


def readable(color, background, minimum):
    target = foreground(background)
    for i in range(20):
        candidate = mix(color, target, i / 20)
        if contrast(candidate, background) >= minimum:
            return candidate
    return target


def suggestions(content, crop):
    sample = crop_background(content, crop, width=80)
    bins = [0.0] * 24
    for x in range(sample.width):
        for y in range(sample.height):
            red, green, blue, alpha = sample.getpixel((x, y))
            hue, saturation, value = rgb_to_hsv(red / 255, green / 255, blue / 255)
            if saturation * value >= 0.08 and value >= 0.12:
                bins[int(hue * 24) % 24] += saturation * value**2 * alpha
    first = max(range(24), key=bins.__getitem__) if any(bins) else 14
    second = next(
        (
            i
            for i in sorted(range(24), key=bins.__getitem__, reverse=True)
            if bins[i] > bins[first] * 0.04 and 3 <= abs(i - first) <= 21
        ),
        (first + 12) % 24,
    )

    def color(index, saturation, lightness):
        channels = hls_to_rgb((index * 15 + 7) / 360, lightness, saturation)
        return bytes(round(v * 255) for v in channels).hex()

    return [
        Colors(
            base=color(first, 0.55, 0.12),
            main=color(second, 0.85, 0.58),
            tip=color(first, 0.8, 0.72),
        ),
        Colors(
            base=color(second, 0.55, 0.13),
            main=color(first, 0.85, 0.62),
            tip=color(second, 0.8, 0.74),
        ),
        Colors(
            base=color(first, 0.45, 0.9),
            main=color(first, 0.75, 0.36),
            tip=color(second, 0.75, 0.4),
        ),
    ]
