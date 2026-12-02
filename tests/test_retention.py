"""AC1（默认不存正文、摘要 64 位十六进制）与 AC2（清理后正文空、token 仍在）。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import GwCallLog
from tests.conftest import ADMIN_HEADERS

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def test_ac1_default_call_stores_digest_not_body(client, db, writer):
    """默认配置：正文字段为空，摘要 64 位十六进制，字符数为脱敏后长度。"""
    prompt = "请联系 张三 13800138000 或 zhang.san@example.com 确认场地。"
    resp = client.post(
        "/api/gw/invoke",
        json={"feature_code": "ops.event_plan", "prompt": prompt, "output": "好的，已记录。"},
    )
    assert resp.status_code == 200
    assert writer.flush(timeout=5), "写入队列未在超时内排空"

    rows = db.execute(select(GwCallLog)).scalars().all()
    assert len(rows) == 1, "默认配置下每次调用应恰好写一行"
    row = rows[0]

    # AC1 断言本体
    assert row.prompt_body is None
    assert row.completion_body is None
    assert HEX64.match(row.prompt_sha256 or ""), row.prompt_sha256
    assert HEX64.match(row.completion_sha256 or ""), row.completion_sha256
    assert len(row.prompt_sha256) == 64 and len(row.completion_sha256) == 64

    # 摘要对应的是「脱敏后」文本：字符数应反映掩码后的长度
    assert row.prompt_chars > 0
    assert row.completion_chars == len("好的，已记录。")

    # 统计字段齐全
    assert row.status == "success"
    assert row.attempt_no == 1
    assert row.prompt_tokens and row.completion_tokens
    assert row.latency_ms is not None


def test_mask_is_applied_before_digest(client, db, writer):
    """同样的明文含敏感字段时，摘要按脱敏文本计算 —— 换一种写法（邮箱遮蔽）会得出不同摘要。"""
    from app.masking import mask, sha256_hex

    raw = "用户手机 13912345678，邮箱 alice.w@example.org"
    masked = mask(raw)
    assert "13912345678" not in masked
    assert "alice.w@example.org" not in masked

    client.post("/api/gw/invoke", json={"feature_code": "ops.channel_copy", "prompt": raw})
    assert writer.flush(timeout=5)
    row = db.execute(select(GwCallLog)).scalars().first()
    assert row.prompt_sha256 == sha256_hex(masked)


def test_store_body_when_feature_enabled(client, db, writer):
    """按 feature 开启 store_masked_body 后落脱敏正文（而不是明文）。"""
    client.put(
        "/api/gw/logs/settings/ops.event_plan",
        params={"store_masked_body": "true"},
        headers=ADMIN_HEADERS,
    )
    client.post(
        "/api/gw/invoke",
        json={"feature_code": "ops.event_plan", "prompt": "联系 13800138000 安排走访"},
    )
    assert writer.flush(timeout=5)

    row = db.execute(select(GwCallLog)).scalars().first()
    assert row.prompt_body is not None
    assert "13800138000" not in row.prompt_body
    assert "138****8000" in row.prompt_body


def test_retry_writes_one_row_per_attempt(client, db, writer):
    """每次重试单独一行，attempt_no 递增，最终行携带真实状态。"""
    client.post(
        "/api/gw/invoke",
        json={"feature_code": "ops.event_plan", "prompt": "x", "simulate_status": "timeout", "retries": 2},
    )
    assert writer.flush(timeout=5)

    rows = db.execute(select(GwCallLog).order_by(GwCallLog.attempt_no)).scalars().all()
    assert [r.attempt_no for r in rows] == [1, 2, 3]
    assert [r.status for r in rows] == ["failed", "failed", "timeout"]
    assert rows[-1].error_code == "TIMEOUT"
    assert len({r.request_id for r in rows}) == 1, "同一次请求的多次尝试共享 request_id"


def test_ac2_cleanup_clears_body_keeps_tokens(client, db):
    """AC2：清理任务执行后，31 天前的正文字段为空，token 统计仍在。"""
    now = datetime.now(timezone.utc)
    old = GwCallLog(
        request_id="old-1", feature_code="ops.event_plan", attempt_no=1, status="success",
        latency_ms=120, prompt_tokens=111, completion_tokens=222,
        prompt_sha256="a" * 64, completion_sha256="b" * 64, prompt_chars=10, completion_chars=20,
        prompt_body="31 天前的正文", completion_body="31 天前的输出",
        created_at=now - timedelta(days=31),
    )
    recent = GwCallLog(
        request_id="new-1", feature_code="ops.event_plan", attempt_no=1, status="success",
        latency_ms=80, prompt_tokens=11, completion_tokens=22,
        prompt_sha256="c" * 64, completion_sha256="d" * 64, prompt_chars=8, completion_chars=6,
        prompt_body="今天的正文", completion_body="今天的输出",
        created_at=now - timedelta(days=1),
    )
    db.add_all([old, recent])
    db.commit()
    old_id, new_id = old.id, recent.id

    resp = client.post("/api/gw/logs/cleanup", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    assert resp.json()["cleared"] == 1

    db.expire_all()
    old_row = db.get(GwCallLog, old_id)
    new_row = db.get(GwCallLog, new_id)

    # AC2 断言本体
    assert old_row.prompt_body is None
    assert old_row.completion_body is None
    assert old_row.prompt_tokens == 111 and old_row.completion_tokens == 222
    assert old_row.latency_ms == 120 and old_row.status == "success"

    # 未过期记录不受影响
    assert new_row.prompt_body == "今天的正文"
    assert new_row.prompt_tokens == 11


def test_cleanup_is_idempotent(client, db):
    """重复清理不应再次计数，也不应有副作用。"""
    db.add(GwCallLog(
        request_id="x-1", feature_code="f", attempt_no=1, status="success",
        prompt_body="旧", completion_body="旧", prompt_tokens=1, completion_tokens=1,
        created_at=datetime.now(timezone.utc) - timedelta(days=40),
    ))
    db.commit()

    first = client.post("/api/gw/logs/cleanup", headers=ADMIN_HEADERS).json()
    second = client.post("/api/gw/logs/cleanup", headers=ADMIN_HEADERS).json()
    assert first["cleared"] == 1
    assert second["cleared"] == 0
