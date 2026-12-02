"""日志查询与 feature 级留存开关。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import GwCallLog, GwLogSetting


class CallLogRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # ---- 查询 -----------------------------------------------------------
    def query(
        self,
        feature_code: str | None = None,
        status: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[GwCallLog], int]:
        stmt = select(GwCallLog).where(GwCallLog.deleted_at.is_(None))
        if feature_code:
            stmt = stmt.where(GwCallLog.feature_code == feature_code)
        if status:
            stmt = stmt.where(GwCallLog.status == status)
        if date_from is not None:
            stmt = stmt.where(GwCallLog.created_at >= date_from)
        if date_to is not None:
            stmt = stmt.where(GwCallLog.created_at <= date_to)

        total = self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.session.scalars(
            stmt.order_by(GwCallLog.created_at.desc(), GwCallLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return list(rows), int(total)

    # ---- feature 级留存设置 ---------------------------------------------
    def store_masked_body_for(self, feature_code: str, default: bool) -> bool:
        row = self.session.get(GwLogSetting, feature_code)
        if row is None:
            return default
        return bool(row.store_masked_body)

    def set_store_masked_body(self, feature_code: str, enabled: bool) -> GwLogSetting:
        row = self.session.get(GwLogSetting, feature_code)
        if row is None:
            row = GwLogSetting(feature_code=feature_code, store_masked_body=enabled)
            self.session.add(row)
        else:
            row.store_masked_body = enabled
        self.session.commit()
        return row
