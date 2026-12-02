"""鉴权加固用例：HMAC 模式下头不可伪造、不可重放。"""
from __future__ import annotations

import time

import pytest

from app import rbac
from tests.conftest import ADMIN_HEADERS


@pytest.fixture()
def hmac_mode(monkeypatch):
    """切到 hmac 模式并设一把共享密钥（模块级常量，用 monkeypatch 改）。"""
    monkeypatch.setattr(rbac, "AUTH_MODE", "hmac")
    monkeypatch.setattr(rbac, "SHARED_KEY", "test-shared-key-not-a-real-one")
    monkeypatch.setattr(rbac, "TIMESTAMP_WINDOW_SECONDS", 300)
    return "test-shared-key-not-a-real-one"


def _signed(user: str, roles: str, key: str, ts: str | None = None) -> dict:
    ts = ts or str(int(time.time()))
    return {
        "X-GW-User": user,
        "X-GW-Roles": roles,
        "X-GW-Ts": ts,
        "X-GW-Signature": rbac.sign(user, roles, ts, key),
    }


def test_hmac_mode_rejects_unsigned_headers(client, hmac_mode):
    """只伪造 X-GW-Roles 拿不到管理员权限。"""
    resp = client.get("/api/gw/logs", headers={"X-GW-User": "u", "X-GW-Roles": "gateway_admin"})
    assert resp.status_code == 401


def test_hmac_mode_accepts_valid_signature(client, hmac_mode):
    headers = _signed("admin-1", "gateway_admin", hmac_mode)
    assert client.get("/api/gw/logs", headers=headers).status_code == 200


def test_hmac_mode_rejects_role_tampering(client, hmac_mode):
    """签名只覆盖 viewer，把 roles 改成 gateway_admin 后签名对不上。"""
    headers = _signed("admin-1", "viewer", hmac_mode)
    headers["X-GW-Roles"] = "gateway_admin"
    assert client.get("/api/gw/logs", headers=headers).status_code == 401


def test_hmac_mode_rejects_replay_outside_window(client, hmac_mode):
    old_ts = str(int(time.time()) - 3600)
    headers = _signed("admin-1", "gateway_admin", hmac_mode, ts=old_ts)
    resp = client.get("/api/gw/logs", headers=headers)
    assert resp.status_code == 401
    assert "窗口" in resp.json()["detail"]


def test_header_dev_mode_without_key_keeps_demo_path(client):
    """默认 header_dev 且未配密钥时保留演示路径（README 明写生产禁用）。"""
    assert rbac.AUTH_MODE == "header_dev"
    assert rbac.SHARED_KEY == ""
    assert client.get("/api/gw/logs", headers=ADMIN_HEADERS).status_code == 200


def test_header_dev_mode_forces_verification_when_key_configured(client, monkeypatch):
    """即使是 header_dev，只要配了密钥就强制验签，防止本地模式被带进联调环境。"""
    monkeypatch.setattr(rbac, "SHARED_KEY", "k-123")
    assert client.get("/api/gw/logs", headers=ADMIN_HEADERS).status_code == 401


def test_default_mode_is_fail_closed(client, monkeypatch):
    """不给任何配置时默认走 hmac；没有密钥就直接 503，而不是放行。"""
    monkeypatch.setattr(rbac, "AUTH_MODE", "hmac")
    monkeypatch.setattr(rbac, "SHARED_KEY", "")
    resp = client.get("/api/gw/logs", headers=ADMIN_HEADERS)
    assert resp.status_code == 503


def test_header_dev_requires_explicit_opt_in(client, monkeypatch):
    """header_dev 必须显式开开关；未开时角色写对也一律 503。"""
    monkeypatch.setattr(rbac, "AUTH_MODE", "header_dev")
    monkeypatch.setattr(rbac, "SHARED_KEY", "")
    monkeypatch.setattr(rbac, "INSECURE_DEV_ALLOWED", False)
    assert client.get("/api/gw/logs", headers=ADMIN_HEADERS).status_code == 503

    monkeypatch.setattr(rbac, "INSECURE_DEV_ALLOWED", True)
    assert client.get("/api/gw/logs", headers=ADMIN_HEADERS).status_code == 200
