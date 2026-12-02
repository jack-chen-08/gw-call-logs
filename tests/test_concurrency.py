"""并发与背压：证明写日志不阻塞主调用、队列够时不丢、队列满时不静默。"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app.log_writer import CallLogWriter
from app.models import GwCallLog


class _SlowSession:
    """写库人为变慢：每条 commit 睡 0.3 秒。"""

    def add(self, obj):  # noqa: ANN001
        pass

    def commit(self) -> None:
        time.sleep(0.3)

    def close(self) -> None:
        pass


def test_call_latency_not_blocked_by_slow_db(client):
    """写库每条 300ms 时，20 次调用总耗时仍远小于 6 秒 —— 主路径不等写库。"""
    from app.main import app, get_writer

    slow = CallLogWriter(lambda: _SlowSession(), maxsize=64)
    app.dependency_overrides[get_writer] = lambda: slow

    started = time.perf_counter()
    for i in range(20):
        resp = client.post("/api/gw/invoke", json={"feature_code": "f", "prompt": f"p{i}"})
        assert resp.status_code == 200
    elapsed = time.perf_counter() - started

    # 串行等写库至少 6 秒；异步路径应在 2 秒内
    assert elapsed < 2.0, f"主调用被写库阻塞：{elapsed:.2f}s"
    slow.shutdown(timeout=15)


def test_200_concurrent_calls_all_persisted(client, session_factory):
    """队列容量足够时，200 并发调用一条不丢。"""
    from app.main import app, get_writer

    big = CallLogWriter(session_factory, maxsize=1024)
    app.dependency_overrides[get_writer] = lambda: big

    def call(i: int) -> int:
        return client.post(
            "/api/gw/invoke", json={"feature_code": "bulk", "prompt": f"p{i}"}
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(call, range(200)))

    assert codes.count(200) == 200
    assert big.flush(timeout=30), "写入队列未在 30 秒内排空"
    assert big.dropped == 0, f"并发下发生丢弃：{big.dropped}"

    # 用测试库的 sessionmaker 计数（app.db 的全局 factory 指向 DATABASE_URL，
    # 与 conftest 的临时库不是同一个库）
    session = session_factory()
    try:
        total = session.scalar(select(func.count()).select_from(GwCallLog))
    finally:
        session.close()
    assert total == 200, f"落库条数不符：{total}"
    big.shutdown(timeout=10)


def test_queue_overflow_is_loud_not_silent(client):
    """队列打满时确实会丢，但必须是「响亮地丢」：告警计数 + healthz 降级 + 主调用仍 200。"""
    from app.main import app, get_writer

    tiny = CallLogWriter(lambda: _SlowSession(), maxsize=2)
    app.dependency_overrides[get_writer] = lambda: tiny

    codes = [
        client.post("/api/gw/invoke", json={"feature_code": "f", "prompt": f"p{i}"}).status_code
        for i in range(20)
    ]
    assert codes.count(200) == 20, "队列满时主调用不得失败"

    assert tiny.dropped > 0, "构造条件不足，队列未打满"
    assert tiny.alerts >= tiny.dropped, "每次丢弃都必须有告警"

    health = client.get("/healthz").json()
    assert health["status"] == "degraded"
    assert health["dropped"] > 0
    assert health["alerts"] > 0
    tiny.shutdown(timeout=10)


def test_failed_write_marks_health_degraded(client):
    """写失败后 /healthz 必须是 degraded，而不是继续报 ok。"""
    from app.main import app, get_writer

    def boom():
        raise RuntimeError("db unavailable")

    failing = CallLogWriter(boom, maxsize=8)
    app.dependency_overrides[get_writer] = lambda: failing

    client.post("/api/gw/invoke", json={"feature_code": "f", "prompt": "x"})
    failing.flush(timeout=5)

    health = client.get("/healthz").json()
    assert health["status"] == "degraded"
    assert health["alerts"] >= 1
    failing.shutdown(timeout=5)
