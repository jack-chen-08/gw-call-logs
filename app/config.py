"""配置：连接串与留存策略一律走环境变量，代码里不留默认生产值。"""
from __future__ import annotations

import os


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


DATABASE_URL = os.environ.get("DATABASE_URL", "")

# 默认不存正文：只落脱敏后的 SHA-256 摘要与字符数（需求硬指标）
STORE_MASKED_BODY_DEFAULT = _bool("GW_STORE_MASKED_BODY_DEFAULT", False)

# 正文字段保留天数：每日任务清理超过该天数的 prompt_body / completion_body，
# 统计字段（token、latency、status）永久保留
BODY_RETENTION_DAYS = _int("GW_BODY_RETENTION_DAYS", 30)

# 异步写队列容量：满即丢弃并告警，绝不阻塞主调用
LOG_QUEUE_MAXSIZE = _int("GW_LOG_QUEUE_MAXSIZE", 1000)

# 清理任务每批处理行数，避免一次 UPDATE 锁全表
CLEANUP_BATCH_SIZE = _int("GW_CLEANUP_BATCH_SIZE", 5000)
