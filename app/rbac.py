"""角色校验与请求头签名校验。

三种模式，由环境变量 GW_AUTH_MODE 决定，**默认 hmac（fail-closed）**：

* hmac（默认）—— 调用方持共享密钥，对 user|roles|ts 做 HMAC-SHA256 放
  X-GW-Signature，X-GW-Ts 为 Unix 秒；签名不符或时间戳超出窗口一律 401。
  未配置密钥时直接 503 —— 宁可不服务，也不默认信任请求头。
* hmac —— 无 IAM 时的过渡方案。调用方持共享密钥，对 user|roles|ts 做
  HMAC-SHA256 放 X-GW-Signature，X-GW-Ts 为 Unix 秒；签名不符或时间戳超出
  窗口（默认 300 秒）一律 401。同时解决「头可伪造」与「可重放」两个问题。
* header_dev —— 仅本地演示与测试。直接信任 X-GW-User / X-GW-Roles，
  但必须显式设置 GW_ALLOW_INSECURE_DEV=1 才生效；否则 503，避免这套
  「信任请求头」的逻辑被误部署到联调或预发环境。
* iam —— 生产最终形态：调 S2-IAM 校验 token。本单范围内返回 503 并指出替换点，
  不悄悄退化回信任请求头。

替换点只有 get_principal 一处，Principal 与 is_gateway_admin 判定不变。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass, field

from fastapi import Header, HTTPException

WRITE_ROLE = "gateway_admin"

AUTH_MODE = (os.getenv("GW_AUTH_MODE") or "hmac").strip().lower()
SHARED_KEY = os.environ.get("GW_HEADER_KEY") or ""
TIMESTAMP_WINDOW_SECONDS = int(os.environ.get("GW_HMAC_WINDOW_SECONDS") or "300")
INSECURE_DEV_ALLOWED = (os.getenv("GW_ALLOW_INSECURE_DEV") or "").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: tuple[str, ...] = field(default_factory=tuple)
    auth_mode: str = "header_dev"

    @property
    def is_gateway_admin(self) -> bool:
        return WRITE_ROLE in self.roles or "admin" in self.roles


def sign(user: str, roles: str, ts: str, key: str | None = None) -> str:
    """签名函数：HMAC-SHA256(key, user + "|" + roles + "|" + ts) 的十六进制。"""
    material = (key if key is not None else SHARED_KEY).encode()
    return hmac.new(material, ("%s|%s|%s" % (user, roles, ts)).encode(), hashlib.sha256).hexdigest()


def _verify_signature(user: str, roles: str, ts: str | None, signature: str | None) -> None:
    if not SHARED_KEY:
        raise HTTPException(status_code=503, detail="GW_AUTH_MODE=hmac 但未设置 GW_HEADER_KEY")
    if not ts or not signature:
        raise HTTPException(status_code=401, detail="缺少 X-GW-Ts 或 X-GW-Signature")
    try:
        skew = abs(time.time() - int(ts))
    except ValueError:
        raise HTTPException(status_code=401, detail="X-GW-Ts 必须是 Unix 秒") from None
    if skew > TIMESTAMP_WINDOW_SECONDS:
        raise HTTPException(
            status_code=401,
            detail="签名时间戳超出 %s 秒窗口（防重放）" % TIMESTAMP_WINDOW_SECONDS,
        )
    expected = sign(user, roles, ts)
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise HTTPException(status_code=401, detail="签名不匹配")


def get_principal(
    x_gw_user: str | None = Header(default=None, alias="X-GW-User"),
    x_gw_roles: str | None = Header(default=None, alias="X-GW-Roles"),
    x_gw_ts: str | None = Header(default=None, alias="X-GW-Ts"),
    x_gw_signature: str | None = Header(default=None, alias="X-GW-Signature"),
) -> Principal:
    user = (x_gw_user or "anonymous").strip()
    roles_raw = (x_gw_roles or "").strip()
    mode = AUTH_MODE

    if mode == "hmac":
        _verify_signature(user, roles_raw, x_gw_ts, x_gw_signature)
    elif mode == "header_dev":
        # 信任请求头是显式的、需要开关的动作，默认关闭
        if not INSECURE_DEV_ALLOWED:
            raise HTTPException(
                status_code=503,
                detail="header_dev 未启用：需设置 GW_ALLOW_INSECURE_DEV=1（仅限本地演示），"
                       "或改用 hmac / iam 模式",
            )
        # 一旦配了共享密钥就强制验签，避免本地模式被误带进联调环境
        if SHARED_KEY:
            _verify_signature(user, roles_raw, x_gw_ts, x_gw_signature)
    elif mode == "iam":
        raise HTTPException(
            status_code=503,
            detail="GW_AUTH_MODE=iam：此处应调 S2-IAM 校验 token 并返回 Principal",
        )
    else:
        raise HTTPException(status_code=500, detail="未知 GW_AUTH_MODE：%s" % mode)

    roles = tuple(r.strip() for r in roles_raw.split(",") if r.strip())
    return Principal(user_id=user, roles=roles, auth_mode=mode)
