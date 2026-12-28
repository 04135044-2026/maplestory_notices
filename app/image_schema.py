"""Additive, import-independent image draft storage."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


def tables(metadata):
    images = sa.Table(
        "image_drafts",
        metadata,
        sa.Column("sha256", sa.Text, primary_key=True),
        sa.Column("classification", JSONB),
        sa.Column("selected", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("claude", JSONB),
        sa.Column("codex", JSONB),
        sa.Column("differences", JSONB),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
    )
    jobs = sa.Table(
        "image_jobs",
        metadata,
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("operation", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("urls", JSONB, nullable=False),
        sa.Column("results", JSONB, nullable=False, server_default="{}"),
        sa.Column("cursor", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "stop_requested", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    return images, jobs


def review_tables(metadata):
    urls = sa.Table(
        "image_urls",
        metadata,
        sa.Column("url", sa.Text, primary_key=True),
        sa.Column("sha256", sa.Text, nullable=False),
    )
    versions = sa.Table(
        "image_reviews",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("sha256", sa.Text, nullable=False, index=True),
        sa.Column("content", JSONB),
        sa.Column("unused", sa.Boolean, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    return urls, versions
