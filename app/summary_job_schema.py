"""Durable jobs and append-only generation results for website summaries."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


def tables(metadata):
    jobs = sa.Table(
        "summary_jobs",
        metadata,
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("notice_id", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("contexts", JSONB, nullable=False),
        sa.Column("processed", sa.Integer, nullable=False, server_default="0"),
        sa.Column("quota_tail", sa.Integer, nullable=False, server_default="0"),
        sa.Column("quota_epoch", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "stop_requested", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued','running','stopped','interrupted','done','failed')",
            name="summary_job_status",
        ),
        sa.CheckConstraint("processed >= 0", name="summary_job_processed"),
        sa.CheckConstraint(
            "quota_tail BETWEEN 0 AND 2 AND quota_epoch >= 0", name="summary_job_quota"
        ),
        sa.Index("ix_summary_jobs_queue", "status", "created_at"),
        sa.Index(
            "uq_summary_jobs_active_notice",
            "notice_id",
            unique=True,
            postgresql_where=sa.text("status IN ('queued','running')"),
        ),
    )
    drafts = sa.Table(
        "summary_drafts",
        metadata,
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("job_id", sa.Text, sa.ForeignKey(jobs.c.id), nullable=False),
        sa.Column("method_id", sa.Text, nullable=False),
        sa.Column("context", JSONB, nullable=False),
        sa.Column("record", JSONB, nullable=False),
        sa.Column("checks", JSONB, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('attempt','ready','failed','rejected','superseded','applied')",
            name="summary_draft_status",
        ),
        sa.Index("ix_summary_drafts_job_method", "job_id", "method_id"),
    )
    return jobs, drafts
