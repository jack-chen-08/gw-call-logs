"""每日正文清理任务（cron 入口）。

与 POST /api/gw/logs/cleanup 调用的是同一个 cleanup_bodies()：
把早于保留期的 prompt_body / completion_body 置 NULL，token 等统计字段不动。
无参数、幂等；输出一行 JSON 供日志采集。
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import BODY_RETENTION_DAYS, DATABASE_URL  # noqa: E402
from app.db import get_session_factory  # noqa: E402
from app.log_writer import cleanup_bodies  # noqa: E402


def main() -> int:
    if not DATABASE_URL:
        print(json.dumps({"error": "未设置 DATABASE_URL"}, ensure_ascii=False), file=sys.stderr)
        return 2

    session = get_session_factory()()
    try:
        cleared = cleanup_bodies(session, days=BODY_RETENTION_DAYS)
    finally:
        session.close()

    print(json.dumps({"cleared": cleared, "retention_days": BODY_RETENTION_DAYS}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
