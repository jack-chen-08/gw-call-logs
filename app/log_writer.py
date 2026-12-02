"""调用日志的异步写入队列与留存清理。

写日志永远不能影响主调用：
* ``submit`` 只做一次非阻塞入队，队列满就丢弃并计数，**绝不抛异常给调用方**；
* 真正的落库在后台 daemon 线程里，任何数据库异常都在线程内被吞掉并记 error 日志；
* ``flush`` 只给测试与优雅退出用，业务路径不等待。

清理任务只把超过保留期的正文字段置 NULL，token / latency / status 等统计字段不动。
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.config import BODY_RETENTION_DAYS, CLEANUP_BATCH_SIZE, LOG_QUEUE_MAXSIZE
from app.models import GwCallLog

logger = logging.getLogger("gw.call_logs")


class CallLogWriter:
    """单消费者队列。多条并发调用由队列串行化，避免数据库连接被日志写满。"""

    _SENTINEL = object()

    def __init__(
        self,
        session_factory: Callable[[], Session],
        maxsize: int = LOG_QUEUE_MAXSIZE,
        start: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.dropped = 0
        self.written = 0
        self.failed = 0
        self.alerts = 0
        self.last_error: str | None = None
        self._recent_errors: deque[str] = deque(maxlen=20)
        if start:
            self.start()

    # ---- 生命周期 -------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="gw-call-log-writer", daemon=True)
            self._thread.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        self.flush(timeout=timeout)
        with self._lock:
            if not self._thread:
                return
            self._queue.put(self._SENTINEL)
            self._thread.join(timeout=timeout)
            self._thread = None

    # ---- 业务接口 -------------------------------------------------------
    def submit(self, record: dict) -> bool:
        """入队即返回。返回 False 表示队列满、已丢弃 —— 调用方无需处理。"""
        try:
            self._queue.put_nowait(record)
            return True
        except queue.Full:
            self.dropped += 1
            # 丢弃必须升级为 error 级告警：静默丢弃会丢审计痕迹
            self._alert("queue_full", record)
            return False
        except Exception as exc:  # 连入队都出错也不能影响主调用
            self.dropped += 1
            self._alert("enqueue_error", record, exc)
            return False

    @property
    def degraded(self) -> bool:
        """一旦出现丢弃或写失败，健康检查就报 degraded，避免「静默降级」。"""
        return self.dropped > 0 or self.failed > 0

    def _alert(self, kind: str, record: dict, exc: Exception | None = None) -> None:
        """告警出口：结构化 error 日志 + 计数 + 最近告警列表。

        接入真实告警系统（企微/飞书/PagerDuty）时，只在本方法末尾追加一次
        HTTP 推送即可，业务代码不需要知道告警怎么发。
        """
        self.alerts += 1
        request_id = record.get("request_id")
        message = (
            f"gw_call_logs 告警 kind={kind} pending={self._queue.qsize()} "
            f"dropped={self.dropped} written={self.written} request_id={request_id}"
        )
        if exc is not None:
            message += f" err={exc}"
        logger.error(message)
        self.last_error = f"{kind}: {exc}" if exc is not None else kind
        self._recent_errors.append(self.last_error)

    def flush(self, timeout: float = 5.0) -> bool:
        """等待队列排空（含当前正在写的一条）。超时返回 False。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return False

    @property
    def recent_errors(self) -> list[str]:
        return list(self._recent_errors)

    # ---- 内部 -----------------------------------------------------------
    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is self._SENTINEL:
                    return
                self._write(item)
            finally:
                self._queue.task_done()

    def _write(self, record: dict) -> None:
        try:
            session = self._session_factory()
            try:
                session.add(GwCallLog(**record))
                session.commit()
                self.written += 1
            finally:
                session.close()
        except Exception as exc:
            # 这里吞掉一切：写日志失败只允许打告警，不影响任何主流程
            self.failed += 1
            self._alert("write_failed", record, exc)


def cleanup_bodies(
    session: Session,
    days: int = BODY_RETENTION_DAYS,
    batch_size: int = CLEANUP_BATCH_SIZE,
    now: datetime | None = None,
) -> int:
    """清理 days 天前的正文字段，返回被清理的行数。

    用「先取主键批次、再按主键 UPDATE」的方式，避免一条长 UPDATE 锁住整表；
    每批单独提交，中途失败也只回滚当前批。
    """
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    total = 0
    while True:
        ids = session.execute(
            select(GwCallLog.id)
            .where(
                GwCallLog.created_at < cutoff,
                or_(GwCallLog.prompt_body.is_not(None), GwCallLog.completion_body.is_not(None)),
            )
            .limit(batch_size)
        ).scalars().all()
        if not ids:
            break
        session.execute(
            update(GwCallLog)
            .where(GwCallLog.id.in_(ids))
            .values(prompt_body=None, completion_body=None)
        )
        session.commit()
        total += len(ids)
        if len(ids) < batch_size:
            break
    return total
