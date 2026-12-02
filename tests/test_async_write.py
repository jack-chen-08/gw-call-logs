"""AC3：写库异常时主调用仍返回 200。"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.log_writer import CallLogWriter
from app.models import GwCallLog
from tests.conftest import VIEWER_HEADERS


def _install_failing_writer(client):
    """把写入线程的 session 工厂换成必然抛异常的实现。"""
    from app.main import app, get_writer

    def boom():
        raise RuntimeError("模拟数据库不可用：connection refused")

    failing = CallLogWriter(boom, maxsize=8)
    app.dependency_overrides[get_writer] = lambda: failing
    return failing


def test_ac3_db_write_failure_returns_200(client):
    """AC3 断言本体：数据库写入异常时，POST /api/gw/invoke 仍返回 200。"""
    failing = _install_failing_writer(client)

    resp = client.post(
        "/api/gw/invoke",
        json={"feature_code": "ops.event_plan", "prompt": "写日志会失败，但调用不能受影响"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"

    # 后台线程确实尝试过并失败，但异常没有冒到调用方
    failing.flush(timeout=5)
    assert failing.failed >= 1
    assert failing.last_error and "connection refused" in failing.last_error


def test_write_failure_is_visible_in_healthz(client):
    """写失败不抛出，但必须可观测：/healthz 暴露失败计数与最近错误。"""
    failing = _install_failing_writer(client)
    client.post("/api/gw/invoke", json={"feature_code": "f1", "prompt": "x"})
    failing.flush(timeout=5)

    health = client.get("/healthz").json()
    assert health["write_failures"] >= 1
    assert health["last_error"]


def test_queue_full_drops_without_raising(client):
    """队列打满时丢弃并计数，submit 不抛异常、调用仍 200。"""
    from app.main import app, get_writer

    # start=False：不启消费者线程，队列塞满后下一条必然 Full
    stuck = CallLogWriter(lambda: None, maxsize=1, start=False)
    stuck._queue.put({"request_id": "filler"})
    app.dependency_overrides[get_writer] = lambda: stuck

    resp = client.post("/api/gw/invoke", json={"feature_code": "f2", "prompt": "x"})
    assert resp.status_code == 200
    assert stuck.dropped >= 1


def test_successful_write_persists_row(client, db, writer):
    """对照组：写库正常时行确实落库，证明上面的 200 不是「什么都没做」。"""
    client.post("/api/gw/invoke", json={"feature_code": "ops.event_plan", "prompt": "正常路径"})
    assert writer.flush(timeout=5)
    rows = db.execute(select(GwCallLog)).scalars().all()
    assert len(rows) == 1
    assert rows[0].feature_code == "ops.event_plan"
