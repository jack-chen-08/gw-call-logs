# 模型网关 · 调用日志异步写入与正文留存

**S5-GW-007** · 模块：模型网关与 AI 复核队列

每次网关调用（含每次重试）异步写一条 `gw_call_logs`。默认只存**脱敏后文本的 SHA-256 摘要与字符数**，不存正文；按 feature 开启 `store_masked_body` 后才存脱敏正文，且每日任务清理 30 天前的正文（统计字段永久保留）。查询接口 `GET /api/gw/logs` 仅网关管理员可用，返回不含正文。

---

## 1. 目录

```
app/
  config.py       # 环境变量：连接串、留存策略、队列容量
  db.py           # SQLAlchemy 引擎与会话
  models.py       # gw_call_logs / gw_log_settings
  masking.py      # 四类敏感字段掩码 + SHA-256 摘要
  log_writer.py   # 异步写队列（CallLogWriter）+ 正文清理任务（cleanup_bodies）
  repository.py   # 查询与 feature 级留存开关
  schemas.py      # 出入参模型
  rbac.py         # 身份接口桩（S2-IAM 未就绪时用请求头）
  main.py         # HTTP 层
alembic/          # 迁移（0001 建两张表）
scripts/
  cleanup_task.py # 每日正文清理任务（cron 入口）
  demo_api.py     # 端到端演示：调用 → 落库 → 查询
tests/            # 17 个用例，真实 PostgreSQL 16
```

## 2. 运行

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

# 必须由环境变量提供，代码里没有默认生产值
export DATABASE_URL='postgresql+psycopg://user:pass@127.0.0.1:5432/gwlog'

alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8080

curl -s localhost:8080/healthz
```

环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URL` | 空（必填） | PostgreSQL 连接串 |
| `GW_STORE_MASKED_BODY_DEFAULT` | `false` | 全局默认是否留正文 |
| `GW_BODY_RETENTION_DAYS` | `30` | 正文字段保留天数 |
| `GW_LOG_QUEUE_MAXSIZE` | `1000` | 写队列容量，满即丢弃 |
| `GW_CLEANUP_BATCH_SIZE` | `5000` | 清理任务每批行数 |

## 3. 测试

```bash
# 需要一个可建库的 PostgreSQL 16（本仓库用 pgvector/pgvector:pg16 镜像验证）
docker run -d --name gwlog-pg -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=gwlog -p 5435:5432 pgvector/pgvector:pg16

GW_TEST_ADMIN_URL='postgresql+psycopg://postgres:postgres@127.0.0.1:5435/postgres' \
  pytest -q
```

夹具会自建临时库 `gwlog_test`、跑 `alembic upgrade head`、结束时删库；每个用例 TRUNCATE 两张表，互不干扰。**不 mock 数据库**：AC1/AC2 断言的是真实行上的列值。

最近一次结果：

```
17 passed in 2.45s
```

## 4. 留存策略

```
调用发生
  ├─ 脱敏（邮箱/手机号/身份证/银行卡掩码）
  ├─ 摘要 = SHA-256(脱敏后文本)，字符数 = len(脱敏后文本)   ← 永久保留
  ├─ 正文 = 脱敏后文本，仅当 store_masked_body 为真          ← 默认 NULL
  └─ 入队 → 后台线程写库；写失败只记 error 日志，主调用照常返回

每日 03:00 cleanup_bodies()
  └─ created_at < now() - 30 天 且 正文字段非空 → 置 NULL
     token / latency / status / 摘要 → 不动
```

判定顺序：**调用参数显式指定 > feature 级 `gw_log_settings.store_masked_body` > 全局默认（false）**。

为什么不删行：日志是计费与排障依据，删行会破坏按天的调用量统计；清空正文即可满足最小化留存，统计字段留全。

## 5. 接口

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/gw/invoke` | 任意已认证 | **演示端点**：模拟一次网关调用并异步落日志；无论落库是否成功都返回 200 |
| GET | `/api/gw/logs` | `gateway_admin` | 查询，参数 `feature_code` / `status` / `from` / `to` / `page` / `page_size`，**响应不含正文** |
| POST | `/api/gw/logs/cleanup` | `gateway_admin` | 手动触发清理，与每日任务同一函数 |
| GET | `/api/gw/logs/settings/{feature_code}` | `gateway_admin` | 查 feature 留存开关 |
| PUT | `/api/gw/logs/settings/{feature_code}` | `gateway_admin` | 开/关该 feature 的脱敏正文留存 |
| GET | `/healthz` | 公开 | 队列水位、写入/丢弃/失败计数、最近错误 |

示例：

```bash
# 普通调用（默认不存正文）
curl -sX POST localhost:8080/api/gw/invoke -H 'Content-Type: application/json' \
  -d '{"feature_code":"ops.event_plan","prompt":"联系 13800138000 安排走访"}'

# 管理员查日志
curl -s 'localhost:8080/api/gw/logs?status=success&page=1' \
  -H 'X-GW-User: admin-1' -H 'X-GW-Roles: gateway_admin'
```

## 6. 对接点（依赖工单未就绪时用桩）

| 依赖 | 当前实现 | 替换位置 |
|---|---|---|
| **S2-IAM** 身份与角色 | 请求头 `X-GW-User` / `X-GW-Roles` 接口桩，`gateway_admin` 角色判定 | `app/rbac.py::get_principal` —— 改成向 IAM 校验 token 并返回 `Principal(user_id, roles)`；其余代码不用动 |
| **S5-GW-005** 路由解析 | `provider` / `model` 用桩值 `acme` / `acme:chat-pro` | `app/main.py::MOCK_PROVIDER` / `MOCK_MODEL`；真实调用链里应传路由解析结果 |
| 真实模型调用 | 演示端点 `POST /api/gw/invoke` 只模拟状态与耗时 | 真实网关在 `_build_record(...)` 处传入真实 `latency_ms` / `ttft_ms` / token 数 |
| `org_id` / `site_id` | 取 Principal 时不带，列为 NULL | 由调用方（网关中间件）从 IAM 的租户上下文注入 |

`prompt_tokens` / `completion_tokens` 在演示端点里按 `len(text)//4` 估算，真实链路必须用厂商返回的 usage 字段覆盖。

## 7. 每日清理任务

```bash
# crontab：每天 03:00
0 3 * * * cd /srv/gwlog && DATABASE_URL=... .venv/bin/python scripts/cleanup_task.py >> /var/log/gwlog-cleanup.log 2>&1
```

脚本无参数、幂等，输出一行 JSON（`cleared` 行数）。重复执行第二次返回 `cleared: 0`。

## 8. 设计取舍

- **队列在进程内**：单消费者线程串行落库，避免日志写把连接池打满；代价是进程崩溃会丢掉未出队的少量日志 —— 日志不是计费凭证，可接受。若需跨进程可靠投递，换 Redis Stream/Kafka，`submit()` 是唯一改动点。
- **写失败不重试**：日志写失败重试会在数据库抖动时放大压力；只计数 + 告警，观测入口是 `/healthz`。
- **摘要基于脱敏文本**：保证摘要与落库正文可互相校验，且无法通过摘要反推原文中的敏感字段。
- **status 用 CHECK 约束锁死七种取值**：避免拼写漂移把统计口径切碎。
- **清理按主键分批 UPDATE**：避免一条长 UPDATE 锁全表，失败只回滚当前批。
