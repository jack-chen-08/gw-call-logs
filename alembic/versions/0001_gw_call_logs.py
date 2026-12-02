"""gw call logs + log settings

Revision ID: 0001
Revises:
Create Date: 2026-12-02

两处有意为之：
* gw_call_logs 只建「统计字段 + 摘要 + 正文」三段，正文两列 nullable —— 默认不存正文，
  清理任务靠把这两列置 NULL 实现，不删行、不动统计字段。
* gw_log_settings 是 feature 级开关表，未建行时走全局默认（默认 false）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gw_call_logs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=True),
        sa.Column("site_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("feature_code", sa.String(length=128), nullable=False),
        sa.Column("caller_service", sa.String(length=128), nullable=True),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("attempt_no", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("prompt_sha256", sa.String(length=64), nullable=True),
        sa.Column("completion_sha256", sa.String(length=64), nullable=True),
        sa.Column("prompt_chars", sa.Integer(), nullable=True),
        sa.Column("completion_chars", sa.Integer(), nullable=True),
        sa.Column("prompt_body", sa.Text(), nullable=True),
        sa.Column("completion_body", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('success','failed','timeout','fallback','quota_rejected',"
            "'client_cancelled','schema_invalid')",
            name="ck_gw_call_logs_status",
        ),
        sa.CheckConstraint("attempt_no >= 1", name="ck_gw_call_logs_attempt_no"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_gw_call_logs_feature_created", "gw_call_logs", ["feature_code", "created_at"])
    op.create_index("ix_gw_call_logs_status_created", "gw_call_logs", ["status", "created_at"])
    op.create_index("ix_gw_call_logs_request", "gw_call_logs", ["request_id", "attempt_no"])

    op.create_table(
        "gw_log_settings",
        sa.Column("feature_code", sa.String(length=128), nullable=False),
        sa.Column("store_masked_body", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("feature_code"),
    )


def downgrade() -> None:
    op.drop_table("gw_log_settings")
    op.drop_index("ix_gw_call_logs_request", table_name="gw_call_logs")
    op.drop_index("ix_gw_call_logs_status_created", table_name="gw_call_logs")
    op.drop_index("ix_gw_call_logs_feature_created", table_name="gw_call_logs")
    op.drop_table("gw_call_logs")
