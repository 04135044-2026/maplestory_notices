"""Freeze visible content separately from the live source checklist."""

import re
from dataclasses import asdict, fields
from datetime import date
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.infographic_content import dated_states
from app.infographic_images import image_content, reward_png
from app.infographic_palettes import THEME_NAMES, Color, Colors
from app.infographic_svg import THEMES, Theme, prepare_background, render_infographic


class Options(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False
    )


class Crop(Options):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    height: int = Field(default=1920, ge=1, le=1920)
    zoom: float = Field(default=1, ge=1, le=16)


class RewardEdit(Options):
    name: str | None = None
    condition: str | None = None
    image: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class MarkEdit(Options):
    add: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)
    cancel: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)


class Settings(Options):
    mark_color: Color = "ffe066"
    mark_edits: dict[
        Literal[
            "requirements", "steps.0", "steps.1", "steps.2", "limits", "extra", "advice"
        ],
        MarkEdit,
    ] = Field(default_factory=dict)
    top: Crop | None = None
    bottom: Crop | None = None
    dim: float = Field(default=0.5, ge=0, le=1)
    blur: float = Field(default=2, ge=0, le=50)
    opacity: float = Field(default=1, ge=0, le=1)
    theme: str = "over"
    colors: Colors | None = None
    title: str | None = None
    date: str | None = None
    level: str | None = None
    requirements: list[str] | None = None
    steps: list[str] | None = Field(default=None, max_length=3)
    extra: list[str] = Field(default_factory=list)
    limits: list[str] | None = None
    # Prefixes and suffixes may intentionally include spaces.
    formats: dict[
        str,
        Annotated[
            list[Annotated[str, StringConstraints(strip_whitespace=False)]],
            Field(min_length=2, max_length=2),
        ],
    ] = Field(default_factory=dict)
    explicit_rewards: bool = False
    offers: dict[str, list[str]] = Field(default_factory=dict)
    common: list[str] | None = None
    reward_edits: dict[str, RewardEdit] = Field(default_factory=dict)


class Layout(Options):
    top: Crop
    bottom: Crop | None = None
    dim: float = Field(default=0.4, ge=0, le=1)
    blur: float = Field(default=1, ge=0, le=50)


def default_layout(digest, overrides=None):
    values = dict(
        top=dict(height=595, x=1, y=0), bottom=dict(height=595, x=0.03, y=1, zoom=1.2)
    )
    values.update(overrides or {})
    for key in ("top", "bottom"):
        if values.get(key) is not None:
            values[key] = dict(values[key], digest=digest)
    return Layout.model_validate(values).model_dump(exclude_none=True)


def current_layout(connection):
    row = connection.execute(
        select(m.infographic_defaults).where(m.infographic_defaults.c.slot == "top")
    ).first()
    return default_layout(row.digest, row.layout) if row else {}


def resolve_settings(connection, raw, previous):
    try:
        settings = (
            Settings.model_validate_json(raw)
            if raw is not None
            else Settings.model_validate(previous.get("settings", {}))
        )
    except ValidationError:
        raise ValueError("請檢查背景、文字、獎勵及條件寫法的設定") from None
    if not settings.top and (raw is not None or not previous):
        layout = current_layout(connection)
        if layout:
            if settings.bottom:
                layout["bottom"] = settings.bottom
            settings = Settings.model_validate(
                {**layout, **settings.model_dump(exclude_unset=True, exclude_none=True)}
            )
    if settings.bottom and not settings.top:
        raise ValueError("請先選擇上方圖片")
    edits = settings.reward_edits.values()
    if sum(bool(edit.image) for edit in edits) > 3:
        raise ValueError("最多 3 項獎勵可放圖")
    digests = {crop.digest for crop in (settings.top, settings.bottom) if crop}
    digests.update(edit.image for edit in edits if edit.image)
    if digests:
        images = m.infographic_images
        found = set(
            connection.scalars(
                select(images.c.digest).where(images.c.digest.in_(digests))
            )
        )
        if digests - found:
            raise ValueError("找不到圖片，請重新選擇")
    name = settings.theme
    if settings.colors:
        palette = asdict(settings.colors.theme())
    elif name == previous.get("settings", {}).get("theme"):
        palette = previous["snapshot"]["palette"]
    else:
        palette = (
            asdict(THEMES[name])
            if name in THEMES
            else connection.scalar(
                select(m.infographic_palettes.c.colors).where(
                    m.infographic_palettes.c.name == name
                )
            )
        )
    if not palette:
        raise ValueError("找不到這個配色")
    return settings.model_dump(exclude_none=True), palette


def snapshot(data, palette):
    live = {
        "limit_choices",
        "choices",
        "method_choices",
        "checked_methods",
        "stale_methods",
        "stale",
    }
    frozen = {k: v for k, v in data.items() if k not in live}
    frozen["palette"] = palette
    frozen["days"] = [dict(day, date=day["date"].isoformat()) for day in data["days"]]
    return frozen


def saved_content(data, document, now):
    if document:
        data.update(document["snapshot"])
        data["days"] = [
            dict(day, date=date.fromisoformat(day["date"])) for day in data["days"]
        ]
    dated_states(data["days"], now)
    return data


@lru_cache(maxsize=3)
def background_layer(content, blur, top, wash, lower_content, bottom):
    return prepare_background(
        content,
        blur,
        top=dict(top),
        wash=wash,
        bottom=(lower_content, dict(bottom)) if bottom else None,
    )


def draw(connection, data, values):
    settings = (values.get("document") or {}).get("settings", {})
    if not values.get("document"):
        settings = current_layout(connection)
    top = settings.get("top", {})
    digest = top.get("digest")
    background = ""
    if digest:
        bottom = settings.get("bottom")
        background = background_layer(
            image_content(connection, digest),
            settings.get("blur", 1),
            top=tuple(sorted(top.items())),
            wash=data.get("palette", {}).get("wash", THEMES["over"].wash),
            lower_content=image_content(connection, bottom["digest"])
            if bottom
            else None,
            bottom=tuple(sorted(bottom.items())) if bottom else None,
        )
    data = dict(
        data,
        dim=settings.get("dim", 0.4),
        opacity=settings.get("opacity", 1),
        rewards=[
            dict(row, image=reward_png(image_content(connection, row["image"])))
            if row.get("image")
            else row
            for row in data["rewards"]
        ],
    )
    return render_infographic(data, background=background)


def save_palette(connection, name, theme: Theme):
    name = name.strip()
    if not name:
        raise ValueError("配色名稱不可空白")
    if type(theme.stroke) is not int or type(theme.radius) is not int:
        raise ValueError("外框和圓角需為整數")
    if any(
        not re.fullmatch("[0-9a-fA-F]{6}", getattr(theme, f.name))
        for f in fields(Theme)
        if f.name not in {"stroke", "radius"}
        and not (f.name == "past_ink" and theme.past_ink is None)
    ):
        raise ValueError("請使用六位色碼")
    create = (
        insert(m.infographic_palettes)
        .values(name=name, colors=asdict(theme))
        .on_conflict_do_nothing()
        .returning(m.infographic_palettes.c.name)
    )
    if (
        name in THEMES
        or name in THEME_NAMES.values()
        or connection.scalar(create) is None
    ):
        raise ValueError("配色名稱重複")
