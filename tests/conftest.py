"""测试夹具：真实 PostgreSQL 16（pgvector 镜像），不 mock 数据库。

* 会话开始建临时库 gwlog_test 并跑 alembic upgrade head，结束删库。
* 每个用例 TRUNCATE 两张表。
* 写入队列在用例内新建、用例结束 shutdown，保证线程不串场。
"""
from __future__ import annotations

import os

# 必须在 import app.* 之前设置：rbac 的模式常量在导入时读取环境变量。
# 测试跑的就是「演示模式 + 显式开关」，与 README 写的一致。
os.environ.setdefault("GW_AUTH_MODE", "header_dev")
os.environ.setdefault("GW_ALLOW_INSECURE_DEV", "1")

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DB_NAME = "gwlog_test"

ADMIN_URL = os.environ.get(
    "GW_TEST_ADMIN_URL",
    "postgresql+psycopg://postgres:%s@127.0.0.1:5435/postgres" % os.environ.get("GW_PG_PASSWORD", "postgres"),
)
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB_NAME


@pytest.fixture(scope="session")
def engine():
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT", future=True)
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"'))
        conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    admin.dispose()

    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(REPO_ROOT, "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.upgrade(cfg, "head")

    eng = create_engine(TEST_URL, pool_pre_ping=True, future=True)
    yield eng
    eng.dispose()

    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT", future=True)
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(scope="session")
def session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def db(session_factory) -> Session:
    sess = session_factory()
    try:
        sess.execute(text("TRUNCATE gw_call_logs, gw_log_settings RESTART IDENTITY CASCADE"))
        sess.commit()
        yield sess
    finally:
        sess.rollback()
        sess.close()


@pytest.fixture()
def writer(session_factory):
    from app.log_writer import CallLogWriter

    w = CallLogWriter(session_factory, maxsize=64)
    yield w
    w.shutdown(timeout=5)


@pytest.fixture()
def client(db: Session, writer, session_factory):
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.main import app, get_writer

    def _override_db():
        # 每个请求一个 session，与生产行为一致；共用单个 session 会在并发下报
        # "concurrent operations are not permitted"
        sess = session_factory()
        try:
            yield sess
        finally:
            sess.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_writer] = lambda: writer
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


ADMIN_HEADERS = {"X-GW-User": "admin-1", "X-GW-Roles": "gateway_admin"}
VIEWER_HEADERS = {"X-GW-User": "viewer-1", "X-GW-Roles": "viewer"}
