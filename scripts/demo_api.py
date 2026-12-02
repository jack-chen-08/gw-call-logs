"""端到端演示：调一次 → 落库 → 管理员查询 → 清理。

用法（需要 DATABASE_URL 指向已 upgrade 的库）：
    python scripts/demo_api.py

不依赖外部模型：POST /api/gw/invoke 是演示端点，只模拟状态与耗时。
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, get_writer  # noqa: E402

ADMIN = {"X-GW-User": "admin-1", "X-GW-Roles": "gateway_admin"}
VIEWER = {"X-GW-User": "viewer-1", "X-GW-Roles": "viewer"}


def show(title: str, payload: object) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> int:
    with TestClient(app) as client:
        writer = get_writer()

        resp = client.post(
            "/api/gw/invoke",
            json={"feature_code": "ops.event_plan",
                  "prompt": "请联系 13800138000 或 zhang@example.com 确认场地"},
        )
        show("1) 普通调用（默认不存正文）", resp.json())

        writer.flush(timeout=5)
        show("2) 队列状态", client.get("/healthz").json())

        show("3) 非管理员查询（应 403）",
             {"status": client.get("/api/gw/logs", headers=VIEWER).status_code})

        logs = client.get("/api/gw/logs", headers=ADMIN).json()
        show("4) 管理员查询（无正文字段）", logs)

        show("5) 清理任务（当前无过期数据，应为 0）",
             client.post("/api/gw/logs/cleanup", headers=ADMIN).json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
