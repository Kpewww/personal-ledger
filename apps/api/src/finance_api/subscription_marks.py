"""订阅页的手动标记：本人说“这个已经停了 / 这个是订阅 / 这个不是订阅”，按规范化商户名保存。

标记进入 Rules（参与规则指纹），保存后重新发布看板，订阅列表马上按标记显示。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.errors import ApiError
from .db.models import AuditLog, SubscriptionMark
from .ledger.rules import merchant_key
from .timeutil import PT

ACTIONS = ("stopped", "active", "ignore")
CADENCES = ("monthly", "annual")


def load_marks(db: Session, user_id: str) -> tuple:
    rows = db.scalars(select(SubscriptionMark).where(SubscriptionMark.user_id == user_id)).all()
    return tuple((r.merchant_key, r.action, r.name, r.cadence, r.amount_cents, r.marked_on.isoformat()) for r in rows)


def _view(row: SubscriptionMark) -> dict:
    return {"key": row.merchant_key, "action": row.action, "name": row.name, "cadence": row.cadence,
            "amountCents": row.amount_cents, "markedOn": row.marked_on.isoformat()}


def save_mark(db: Session, user_id: str, payload: dict, now: datetime) -> dict:
    """payload：{action, key?, name?, cadence?, amountCents?}。没给 key 时由 name 生成（手动添加订阅）。"""
    allowed = {"action", "key", "name", "cadence", "amountCents"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise ApiError(400, "BAD_REQUEST", "只接受 action、key、name、cadence、amountCents。")
    action = payload.get("action")
    if action not in ACTIONS:
        raise ApiError(400, "BAD_REQUEST", "action 只能是 stopped、active 或 ignore。")
    name = payload.get("name")
    if name is not None and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80):
        raise ApiError(400, "BAD_REQUEST", "name 需要 1–80 个字符。")
    raw_key = payload.get("key")
    if raw_key is not None and (not isinstance(raw_key, str) or not 1 <= len(raw_key) <= 120):
        raise ApiError(400, "BAD_REQUEST", "key 需要 1–120 个字符。")
    key = merchant_key(raw_key if raw_key is not None else name)
    if not key:
        raise ApiError(400, "BAD_REQUEST", "需要 key 或包含字母的 name。")
    cadence = payload.get("cadence")
    if cadence is not None and cadence not in CADENCES:
        raise ApiError(400, "BAD_REQUEST", "cadence 只能是 monthly 或 annual。")
    amount = payload.get("amountCents")
    if amount is not None and (isinstance(amount, bool) or not isinstance(amount, int) or not 0 < amount <= 10_000_000):
        raise ApiError(400, "BAD_REQUEST", "amountCents 需要是正整数美分。")
    row = db.get(SubscriptionMark, (user_id, key)) or SubscriptionMark(user_id=user_id, merchant_key=key)
    row.action, row.cadence, row.amount_cents = action, cadence, amount
    row.name = name.strip() if isinstance(name, str) else row.name
    row.marked_on, row.updated_at = now.astimezone(PT).date(), now
    db.add(row)
    db.add(AuditLog(user_id=user_id, action="subscription.mark", detail={"action": action}))
    db.flush()
    return _view(row)


def clear_mark(db: Session, user_id: str, key: str | None) -> None:
    if not key or len(key) > 120:
        raise ApiError(400, "BAD_REQUEST", "需要 key。")
    row = db.get(SubscriptionMark, (user_id, merchant_key(key)))
    if row is not None:
        db.delete(row)
        db.add(AuditLog(user_id=user_id, action="subscription.unmark", detail={}))
        db.flush()
