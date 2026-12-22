"""OpenAI 调用的每日用量上限（按本人、按 PT 自然日计）。

用 audit_log 记账（action = "ai.<用途>"，detail.n = 本次用量），不用新表：
- classify：联网识别的商户数（每个商户可能触发一次网络搜索，是主要开销）；
- receipt：解析的订单邮件封数；
- report：OpenAI 撰写简报的次数（DeepSeek 很便宜，不计）；
- chat：网站对话（管家助手）的消息数。
到达上限后当天不再调用：识别跳过、收据返回 429（脚本下次再推）、简报改用备选模型或规则稿。
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import AuditLog
from .timeutil import PT

logger = logging.getLogger("finance_api.ai_budget")
KINDS = ("classify", "receipt", "report", "chat")


def limit_for(settings, kind: str) -> int:
    return int(getattr(settings, f"ai_daily_{kind}", 0) or 0)


def _day_start(now: datetime) -> datetime:
    local = now.astimezone(PT).date()
    return datetime.combine(local, time(0), tzinfo=PT).astimezone(timezone.utc)


def used_today(db: Session, user_id: str, kind: str, now: datetime) -> int:
    rows = db.scalars(select(AuditLog.detail).where(
        AuditLog.user_id == user_id, AuditLog.action == f"ai.{kind}", AuditLog.at >= _day_start(now))).all()
    return sum(int((d or {}).get("n") or 0) for d in rows)


def remaining(db: Session, user_id: str, settings, kind: str, now: datetime) -> int:
    """今天还能用多少；上限设为 0 表示这项不调用模型。"""
    left = max(0, limit_for(settings, kind) - used_today(db, user_id, kind, now))
    if left == 0:
        logger.info("OpenAI 用量：%s 今日额度已用完（上限 %d）", kind, limit_for(settings, kind))
    return left


def record(db: Session, user_id: str, kind: str, n: int, now: datetime) -> None:
    if n > 0:
        db.add(AuditLog(user_id=user_id, action=f"ai.{kind}", detail={"n": n}, at=now))
        db.flush()

