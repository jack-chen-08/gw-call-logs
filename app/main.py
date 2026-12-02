"""HTTP 层：网关调用（演示）、调用日志查询、留存清理。

* POST /api/gw/invoke                 模拟一次网关调用，异步落 gw_call_logs（每次重试一行）
* GET  /api/gw/logs                   日志查询（仅网关管理员），返回不含正文
* POST /api/gw/logs/cleanup           执行正文清理任务（仅网关管理员 / 每日定时任务调用同一函数）
* GET  /api/gw/logs/settings/{fcode}  feature 级留存开关
* PUT  /api/gw/logs/settings/{fcode}  开启/关闭该 feature 的脱敏正文留存
* GET  /healthz                       队列水位与丢弃计数

写日志的路径上没有任何 await / 事务：submit 只是入队，主调用立刻返回。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import BODY_RETENTION_DAYS, STORE_MASKED_BODY_DEFAULT
from app.db import get_db, get_session_factory
from app.log_writer import CallLogWriter, cleanup_bodies
from app.masking import mask, summarize
from app.rbac import AUTH_MODE, Principal, get_principal
from app.repository import CallLogRepository
from app.schemas import (
    CleanupOut,
    ErrorBody,
    InvokeRequest,
    InvokeResponse,
    LogListOut,
    LogOut,
)

app = FastAPI(title="Model Gateway Call Logs", version="0.1.0")

# 对接点：provider / model 正常应从 S5-GW-005 的路由解析结果传入，
# 本单未依赖该服务，先用桩值，README「对接点」一节写明替换位置。
MOCK_PROVIDER = "acme"
MOCK_MODEL = "acme:chat-pro"


class GatewayError(Exception):
    def __init__(self, code: str, message: str, detail: dict | None = None, status_code: int = 400):
        self.code = code
        self.message = message
        self.detail = detail
        self.status_code = status_code


_writer_singleton: CallLogWriter | None = None


def get_writer() -> CallLogWriter:
    """进程内单例：一个队列 + 一个后台线程，随进程退出。测试里用 dependency_overrides 替换。"""
    global _writer_singleton
    if _writer_singleton is None:
        _writer_singleton = CallLogWriter(get_session_factory())
    return _writer_singleton


def get_repository(session: Session = Depends(get_db)) -> CallLogRepository:
    return CallLogRepository(session)


def require_gateway_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if not principal.is_gateway_admin:
        raise GatewayError(
            "FORBIDDEN",
            "仅网关管理员可访问调用日志",
            {"required_role": "gateway_admin", "roles": list(principal.roles)},
            status_code=403,
        )
    return principal


@app.exception_handler(GatewayError)
async def gateway_error_handler(_: Request, exc: GatewayError) -> JSONResponse:
    body = ErrorBody(code=exc.code, message=exc.message, detail=exc.detail)
    return JSONResponse(status_code=exc.status_code, content=body.model_dump())


@app.get("/healthz")
def healthz(writer: CallLogWriter = Depends(get_writer)) -> dict[str, Any]:
    return {
        # 有丢弃或写失败即降级：不接受「静默降级」
        "status": "degraded" if writer.degraded else "ok",
        "queue_pending": writer._queue.qsize(),
        "written": writer.written,
        "dropped": writer.dropped,
        "write_failures": writer.failed,
        "alerts": writer.alerts,
        "last_error": writer.last_error,
        "recent_errors": writer.recent_errors[-3:],
        "body_retention_days": BODY_RETENTION_DAYS,
        "store_masked_body_default": STORE_MASKED_BODY_DEFAULT,
        "auth_mode": AUTH_MODE,
    }


def _resolve_store_body(
    repo: CallLogRepository, body: InvokeRequest
) -> bool:
    if body.store_masked_body is not None:
        return body.store_masked_body
    return repo.store_masked_body_for(body.feature_code, STORE_MASKED_BODY_DEFAULT)


def _build_record(
    body: InvokeRequest,
    principal: Principal,
    request_id: str,
    attempt_no: int,
    status: str,
    store_body: bool,
    output: str,
    latency_ms: int,
) -> dict:
    prompt_sum = summarize(body.prompt)
    output_sum = summarize(output)
    ok = status in ("success", "fallback")
    return {
        "request_id": request_id,
        "feature_code": body.feature_code,
        "caller_service": body.caller_service,
        "user_id": principal.user_id,
        "provider": MOCK_PROVIDER,
        "model": MOCK_MODEL,
        "attempt_no": attempt_no,
        "status": status,
        "latency_ms": latency_ms,
        "ttft_ms": int(latency_ms * 0.4) if ok else None,
        "prompt_tokens": max(1, len(body.prompt) // 4),
        "completion_tokens": max(1, len(output) // 4) if ok else 0,
        "error_code": None if ok else status.upper(),
        "prompt_sha256": prompt_sum["sha256"],
        "completion_sha256": output_sum["sha256"],
        "prompt_chars": prompt_sum["chars"],
        "completion_chars": output_sum["chars"],
        # 默认两列为 None：需求 AC1 要求「默认配置下正文字段为空」
        "prompt_body": mask(body.prompt) if store_body else None,
        "completion_body": mask(output) if store_body else None,
    }


@app.post("/api/gw/invoke", response_model=InvokeResponse)
def invoke(
    body: InvokeRequest,
    principal: Principal = Depends(get_principal),
    repo: CallLogRepository = Depends(get_repository),
    writer: CallLogWriter = Depends(get_writer),
) -> InvokeResponse:
    """演示端点：模拟一次网关调用。

    无论落库是否成功，本接口都返回 200 —— 这正是 AC3 要求的语义。
    simulate_status 非 success 时，前 retries 次记 failed、最后一次记目标状态，
    用来演示「每次重试各写一行」。
    """
    started = time.perf_counter()
    request_id = uuid.uuid4().hex
    store_body = _resolve_store_body(repo, body)
    output = body.output if body.output is not None else f"echo:{body.prompt[:80]}"

    final_status = body.simulate_status
    total_attempts = 1 + (body.retries if final_status != "success" else 0)
    for attempt in range(1, total_attempts + 1):
        status = final_status if attempt == total_attempts else "failed"
        latency = int((time.perf_counter() - started) * 1000) + attempt * 7
        writer.submit(
            _build_record(body, principal, request_id, attempt, status, store_body, output, latency)
        )

    return InvokeResponse(
        request_id=request_id,
        status=final_status,
        output=output if final_status in ("success", "fallback") else None,
        attempts=total_attempts,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


@app.get("/api/gw/logs", response_model=LogListOut)
def list_logs(
    feature_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _: Principal = Depends(require_gateway_admin),
    repo: CallLogRepository = Depends(get_repository),
) -> LogListOut:
    if status is not None and status not in (
        "success", "failed", "timeout", "fallback",
        "quota_rejected", "client_cancelled", "schema_invalid",
    ):
        raise GatewayError("INVALID_STATUS", f"未知状态：{status}", status_code=422)

    rows, total = repo.query(
        feature_code=feature_code,
        status=status,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )
    return LogListOut(
        items=[
            LogOut(
                id=str(r.id),
                request_id=r.request_id,
                feature_code=r.feature_code,
                caller_service=r.caller_service,
                user_id=r.user_id,
                provider=r.provider,
                model=r.model,
                attempt_no=r.attempt_no,
                status=r.status,
                latency_ms=r.latency_ms,
                ttft_ms=r.ttft_ms,
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
                error_code=r.error_code,
                prompt_sha256=r.prompt_sha256,
                completion_sha256=r.completion_sha256,
                prompt_chars=r.prompt_chars,
                completion_chars=r.completion_chars,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@app.post("/api/gw/logs/cleanup", response_model=CleanupOut)
def run_cleanup(
    days: int = Query(default=BODY_RETENTION_DAYS, ge=1, le=3650),
    _: Principal = Depends(require_gateway_admin),
    session: Session = Depends(get_db),
) -> CleanupOut:
    """与每日定时任务调用同一个函数：把 days 天前的正文字段置 NULL，统计字段保留。"""
    cleared = cleanup_bodies(session, days=days)
    return CleanupOut(cleared=cleared, retention_days=days)


@app.get("/api/gw/logs/settings/{feature_code}")
def get_setting(
    feature_code: str,
    _: Principal = Depends(require_gateway_admin),
    repo: CallLogRepository = Depends(get_repository),
) -> dict[str, Any]:
    enabled = repo.store_masked_body_for(feature_code, STORE_MASKED_BODY_DEFAULT)
    return {"feature_code": feature_code, "store_masked_body": enabled,
            "effective_default": STORE_MASKED_BODY_DEFAULT}


@app.put("/api/gw/logs/settings/{feature_code}")
def put_setting(
    feature_code: str,
    store_masked_body: bool,
    _: Principal = Depends(require_gateway_admin),
    repo: CallLogRepository = Depends(get_repository),
) -> dict[str, Any]:
    repo.set_store_masked_body(feature_code, store_masked_body)
    return {"feature_code": feature_code, "store_masked_body": store_masked_body}
