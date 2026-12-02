"""角色校验接口桩（依赖 S2-IAM，本单先用请求头模拟）。

真实环境替换点只有一处：``get_principal`` 改成向 IAM 服务校验 token 并返回
``Principal(user_id, roles)``。写接口一律要求 ``gateway_admin`` 角色。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Header

WRITE_ROLE = "gateway_admin"


@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_gateway_admin(self) -> bool:
        return WRITE_ROLE in self.roles or "admin" in self.roles


def get_principal(
    x_gw_user: str | None = Header(default=None, alias="X-GW-User"),
    x_gw_roles: str | None = Header(default=None, alias="X-GW-Roles"),
) -> Principal:
    """接口桩：X-GW-User + X-GW-Roles（逗号分隔）。缺失即匿名、无角色。"""
    roles = tuple(r.strip() for r in (x_gw_roles or "").split(",") if r.strip())
    return Principal(user_id=(x_gw_user or "anonymous").strip(), roles=roles)
