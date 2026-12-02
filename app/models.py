"""网关调用日志表 gw_call_logs。

设计取舍：
* 正文与摘要分开存：默认只写 prompt_sha256 / completion_sha256 / 字符数，正文两列为 NULL；
  按 feature 开启 store_masked_body 后才写「脱敏后」正文，且每日任务清 30 天前的正文。
* 每次调用（含每次重试）写一行，attempt_no 从 1 起，靠 (request_id, attempt_no) 区分同一次请求的多次尝试。
* 日志表只追加：不更新业务字段，唯一允许的更新是清理任务把正文字段置 NULL。
* status 用 CHECK 约束锁死七种取值，避免拼写漂移导致统计口径分裂。
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

CALL_STATUSES = (
    "success",
    "failed",
    "timeout",
    "fallback",
    "quota_rejected",
    "client_cancelled",
    "schema_invalid",
)


class AuditMixin:
    """统一业务字段（需求「统一技术约定」原文要求）。"""

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GwCallLog(AuditMixin, Base):
    """一次网关调用（每次重试单独一行）。"""

    __tablename__ = "gw_call_logs"

    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    feature_code: Mapped[str] = mapped_column(String(128), nullable=False)
    caller_service: Mapped[str | None] = mapped_column(String(128), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # 留存策略：摘要与字符数永久保留；正文是否落库取决于 feature 配置，且 30 天后清空
    prompt_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    completion_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    completion_body: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('success','failed','timeout','fallback','quota_rejected',"
            "'client_cancelled','schema_invalid')",
            name="ck_gw_call_logs_status",
        ),
        CheckConstraint("attempt_no >= 1", name="ck_gw_call_logs_attempt_no"),
        Index("ix_gw_call_logs_feature_created", "feature_code", "created_at"),
        Index("ix_gw_call_logs_status_created", "status", "created_at"),
        Index("ix_gw_call_logs_request", "request_id", "attempt_no"),
    )


class GwLogSetting(Base):
    """feature 级留存开关。

    store_masked_body=true 时该 feature 的调用才写「脱敏后正文」；
    未建行的 feature 走全局默认（GW_STORE_MASKED_BODY_DEFAULT，默认 false）。
    """

    __tablename__ = "gw_log_settings"

    feature_code: Mapped[str] = mapped_column(String(128), primary_key=True)
    store_masked_body: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
