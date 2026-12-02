"""接口出入参模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

CallStatus = Literal[
    "success", "failed", "timeout", "fallback",
    "quota_rejected", "client_cancelled", "schema_invalid",
]


class InvokeRequest(BaseModel):
    """演示端点入参：真实网关由上游调用方构造同样的记录。"""

    feature_code: str = Field(min_length=1, max_length=128, examples=["ops.event_plan"])
    prompt: str = Field(default="", max_length=200_000)
    caller_service: str | None = Field(default=None, max_length=128)
    output: str | None = Field(default=None, max_length=200_000,
                               description="模拟的模型输出；为空时由服务端生成")
    store_masked_body: bool | None = Field(
        default=None, description="None 表示按 feature 配置/全局默认（默认不存）"
    )
    simulate_status: CallStatus = "success"
    retries: int = Field(default=0, ge=0, le=5, description="失败重试次数，每次重试单独落一行")


class InvokeResponse(BaseModel):
    request_id: str
    status: CallStatus
    output: str | None
    attempts: int
    latency_ms: int


class LogOut(BaseModel):
    """查询返回：不含 prompt_body / completion_body（需求：返回不含正文）。"""

    id: str
    request_id: str
    feature_code: str
    caller_service: str | None
    user_id: str | None
    provider: str | None
    model: str | None
    attempt_no: int
    status: str
    latency_ms: int | None
    ttft_ms: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    error_code: str | None
    prompt_sha256: str | None
    completion_sha256: str | None
    prompt_chars: int | None
    completion_chars: int | None
    created_at: datetime


class LogListOut(BaseModel):
    items: list[LogOut]
    total: int
    page: int
    page_size: int


class CleanupOut(BaseModel):
    cleared: int
    retention_days: int


class ErrorBody(BaseModel):
    code: str
    message: str
    detail: dict | None = None
