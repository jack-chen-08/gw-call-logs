"""AC4：非管理员调用 GET /api/gw/logs 返回 403；管理员可查且响应不含正文。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models import GwCallLog
from tests.conftest import ADMIN_HEADERS, VIEWER_HEADERS


def _seed(db):
    now = datetime.now(timezone.utc)
    db.add_all([
        GwCallLog(request_id="r1", feature_code="ops.event_plan", attempt_no=1, status="success",
                  latency_ms=100, prompt_tokens=10, completion_tokens=20,
                  prompt_sha256="1" * 64, completion_sha256="2" * 64, prompt_chars=5, completion_chars=6,
                  prompt_body="不该出现在响应里的正文",
                  created_at=now - timedelta(minutes=5)),
        GwCallLog(request_id="r2", feature_code="ops.channel_copy", attempt_no=1, status="timeout",
                  latency_ms=30000, prompt_tokens=7, completion_tokens=0,
                  prompt_sha256="3" * 64, completion_sha256="4" * 64, prompt_chars=3, completion_chars=0,
                  created_at=now - timedelta(minutes=1)),
    ])
    db.commit()


def test_ac4_anonymous_403(client):
    """AC4 断言本体（未认证）。"""
    assert client.get("/api/gw/logs").status_code == 403


def test_ac4_non_admin_403(client):
    """AC4 断言本体（有身份但角色不足）。"""
    resp = client.get("/api/gw/logs", headers=VIEWER_HEADERS)
    assert resp.status_code == 403
    assert resp.json()["code"] == "FORBIDDEN"


def test_admin_can_query_without_body(client, db):
    """管理员可查；响应体不含 prompt_body / completion_body 键。"""
    _seed(db)
    resp = client.get("/api/gw/logs", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2

    item = data["items"][0]
    assert "prompt_body" not in item and "completion_body" not in item
    assert item["prompt_sha256"] and len(item["prompt_sha256"]) == 64


def test_filters(client, db):
    _seed(db)
    by_feature = client.get("/api/gw/logs", params={"feature_code": "ops.channel_copy"},
                            headers=ADMIN_HEADERS).json()
    assert by_feature["total"] == 1
    assert by_feature["items"][0]["request_id"] == "r2"

    by_status = client.get("/api/gw/logs", params={"status": "success"},
                           headers=ADMIN_HEADERS).json()
    assert by_status["total"] == 1
    assert by_status["items"][0]["request_id"] == "r1"

    now = datetime.now(timezone.utc)
    by_range = client.get(
        "/api/gw/logs",
        params={"from": (now - timedelta(minutes=3)).isoformat(), "to": now.isoformat()},
        headers=ADMIN_HEADERS,
    ).json()
    assert by_range["total"] == 1
    assert by_range["items"][0]["request_id"] == "r2"


def test_unknown_status_rejected(client, db):
    resp = client.get("/api/gw/logs", params={"status": "weird"}, headers=ADMIN_HEADERS)
    assert resp.status_code == 422


def test_pagination(client, db):
    _seed(db)
    page1 = client.get("/api/gw/logs", params={"page": 1, "page_size": 1},
                       headers=ADMIN_HEADERS).json()
    page2 = client.get("/api/gw/logs", params={"page": 2, "page_size": 1},
                       headers=ADMIN_HEADERS).json()
    assert page1["total"] == page2["total"] == 2
    assert page1["items"][0]["request_id"] != page2["items"][0]["request_id"]
    # 默认按 created_at 倒序：新的在前
    assert page1["items"][0]["request_id"] == "r2"


def test_cleanup_requires_admin(client):
    assert client.post("/api/gw/logs/cleanup").status_code == 403
    assert client.post("/api/gw/logs/cleanup", headers=VIEWER_HEADERS).status_code == 403
