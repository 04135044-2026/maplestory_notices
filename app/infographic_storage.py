"""Infographic-owned tables. Imported images may be replaced independently."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


def storage_tables(metadata):
    images = sa.Table(
        "infographic_images",
        metadata,
        sa.Column("digest", sa.Text, primary_key=True),
        sa.Column("content", sa.LargeBinary, nullable=False),
        sa.Column("mime", sa.Text, nullable=False),
    )
    backgrounds = sa.Table(
        "infographic_defaults",
        metadata,
        sa.Column("slot", sa.Text, primary_key=True),
        sa.Column("digest", sa.Text, sa.ForeignKey(images.c.digest), nullable=False),
        sa.Column("layout", JSONB, nullable=False, server_default="{}"),
    )
    palettes = sa.Table(
        "infographic_palettes",
        metadata,
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("colors", JSONB, nullable=False),
        sa.CheckConstraint("btrim(name) <> ''", name="palette_name"),
    )
    return images, backgrounds, palettes
