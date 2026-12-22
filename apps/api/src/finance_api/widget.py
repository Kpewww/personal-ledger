"""手机小组件：本人在网站上生成一个只读令牌，定时任务用它读一份很小的看板摘要。

令牌只能读摘要（GET /internal/widget/summary），不能改任何东西；库里只存 SHA-256，原文只在生成时出现一次。
摘要完全从已发布的看板版本算出，只有金额、类别、日期和最近几笔消费的商户名；不含账户名和账号。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.errors import ApiError
from .db.models import AuditLog, WidgetToken

TOP_CATEGORIES = 12
PENDING_UNKNOWN = "pending_uncategorized"
TIMEZONE = "America/Los_Angeles"
RECENT_ITEMS = 8
MERCHANT_CHARS = 24


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def token_status(db: Session, user_id: str) -> dict:
    row = db.get(WidgetToken, user_id)
    return {"configured": row is not None, "createdAt": _iso(row.created_at) if row else None,
            "lastUsedAt": _iso(row.last_used_at) if row else None}


def issue_token(db: Session, user_id: str, endpoint: str) -> dict:
    """生成新令牌（旧的立即失效）。令牌只在这里出现一次。"""
    token = secrets.token_urlsafe(30)
    now = datetime.now(timezone.utc)
    row = db.get(WidgetToken, user_id) or WidgetToken(user_id=user_id)
    row.token_hash, row.created_at, row.last_used_at = _hash(token), now, None
    db.add(row)
    db.add(AuditLog(user_id=user_id, action="widget.token_issued", detail={}))
    db.flush()
    return {"token": token, "endpoint": endpoint, "createdAt": _iso(now)}


def revoke_token(db: Session, user_id: str) -> None:
    row = db.get(WidgetToken, user_id)
    if row is not None:
        db.delete(row)
        db.add(AuditLog(user_id=user_id, action="widget.token_revoked", detail={}))
        db.flush()


def user_for_token(header: str | None, db: Session) -> str:
    """Authorization: Bearer <令牌>。只认网站上生成的小组件令牌。"""
    given = (header or "").removeprefix("Bearer ").strip()
    if given:
        digest = _hash(given)
        row = db.scalars(select(WidgetToken).where(WidgetToken.token_hash == digest)).first()
        if row is not None and hmac.compare_digest(row.token_hash, digest):
            row.last_used_at = datetime.now(timezone.utc)
            return row.user_id
    raise ApiError(401, "UNAUTHENTICATED", "凭据无效。")


def _sum(days: list | None) -> int:
    return sum(int(d.get("totalCents") or 0) for d in days or [])


def _recent(spending: dict) -> list[dict]:
    """最近几笔消费，新到旧：本月待入账（按消费日）、本月已入账明细（按入账日），不够时补上个月的明细。只列花出去的钱，不列退款。"""
    out = []
    for d in spending.get("pendingDays") or []:
        for item in d.get("items") or []:
            out.append((d.get("date"), 1, item, True))
    months = [{"dayItems": spending.get("dayItems") or []}, *(spending.get("monthCategories") or [])[-1:]]
    for block in months:
        for d in block.get("dayItems") or []:
            for item in d.get("items") or []:
                out.append((d.get("date"), 0, item, False))
    out = [r for r in out if r[0] and int(r[2].get("amountCents") or 0) > 0]
    out.sort(key=lambda r: (r[0], r[1], int(r[2].get("amountCents") or 0)), reverse=True)
    return [{"date": on, "merchant": (item.get("merchant") or "未知商户")[:MERCHANT_CHARS],
             "amountCents": int(item.get("amountCents") or 0), "categoryId": item.get("categoryId") or PENDING_UNKNOWN,
             "pending": pending} for on, _, item, pending in out[:RECENT_ITEMS]]


def summary(dashboard: dict, now: datetime) -> dict:
    """从已发布的看板算出小组件要的几个数。金额单位都是美分；拿不到的给 null。"""
    spending = dashboard.get("spending") or {}
    cutoff = dashboard.get("cutoff")
    month = dashboard.get("month") or {}
    period = month.get("period") or {}
    month_start = period.get("from")

    series = {s.get("id"): s for s in spending.get("series") or []}
    current = series.get(spending.get("currentSeriesId")) or {}
    pending_by_date = {d.get("date"): int(d.get("totalCents") or 0) for d in spending.get("pendingDays") or []}

    days, previous_cum = [], 0
    for point in current.get("points") or []:
        on = point.get("date")
        if cutoff and on and on > cutoff:
            break
        cum = point.get("cumulativeCents")
        spent = None if cum is None else cum - previous_cum
        if cum is not None:
            previous_cum = cum
        days.append({"date": on, "spentCents": spent, "pendingCents": pending_by_date.get(on, 0)})

    # 上月同期：前端默认对比项。cents 是到报告日那天（或之前最近一天）的累计，points 是那个月逐日累计（画趋势用）
    compare = None
    option = next((o for o in spending.get("options") or [] if o.get("id") == spending.get("defaultOptionId")), None)
    if option and option.get("seriesId") and cutoff:
        day = date.fromisoformat(cutoff).day
        all_points = (series.get(option["seriesId"]) or {}).get("points") or []
        points = [p for p in all_points if p.get("day", 99) <= day and p.get("cumulativeCents") is not None]
        if points:
            compare = {"label": option.get("label"), "cents": points[-1]["cumulativeCents"],
                       "points": [p.get("cumulativeCents") for p in all_points]}

    # 类别与网站饼图同一口径：已入账净额加上本月待入账（按银行给的类别，没有类别的单列），只取合计为正的
    pending_by_cat: dict[str, int] = {}
    for d in spending.get("pendingDays") or []:
        for item in d.get("items") or []:
            key = item.get("categoryId") or PENDING_UNKNOWN
            pending_by_cat[key] = pending_by_cat.get(key, 0) + int(item.get("amountCents") or 0)
    rows = {c.get("id"): {"id": c.get("id"), "label": c.get("label"), "netCents": int(c.get("netCents") or 0), "pendingCents": 0}
            for c in spending.get("categories") or []}
    for key, cents in pending_by_cat.items():
        row = rows.setdefault(key, {"id": key, "label": "待入账·类别未定" if key == PENDING_UNKNOWN else key,
                                    "netCents": 0, "pendingCents": 0})
        row["pendingCents"] = cents
    categories = sorted((r for r in rows.values() if r["netCents"] + r["pendingCents"] > 0),
                        key=lambda r: (-(r["netCents"] + r["pendingCents"]), r["id"]))

    # 昨日：按洛杉矶日历的昨天；报告日还没到那天时已入账为 null
    from zoneinfo import ZoneInfo
    yesterday = (now.astimezone(ZoneInfo(TIMEZONE)).date() - timedelta(days=1)).isoformat()
    recent = {r.get("date"): r for r in dashboard.get("recentDays") or []}
    y_row = recent.get(yesterday) or {}
    y_block = {"date": yesterday, "spentCents": y_row.get("personalNetCents"),
               "pendingCents": next((int(d.get("totalCents") or 0) for d in spending.get("pendingDays") or []
                                     if d.get("date") == yesterday), 0),
               "coverage": y_row.get("coverage", "unavailable")}

    def period_block(block: dict | None) -> dict:
        block = block or {}
        return {"spentCents": block.get("personalNetCents"), "coverage": block.get("coverage", "unavailable")}

    connections = dashboard.get("connections") or []
    return {
        "at": _iso(now),
        "version": dashboard.get("version"),
        "cutoff": cutoff,
        "currency": dashboard.get("currency", "USD"),
        "month": {
            **period_block(month),
            "from": month_start,
            "pendingCents": _sum(spending.get("pendingDays")),
            "incomeCents": _sum(spending.get("incomeDays")),
            "compare": compare,
            "days": days,
            "categories": categories[:TOP_CATEGORIES],
        },
        "yesterday": y_block,
        "recent": _recent(spending),
        "week": period_block(dashboard.get("week")),
        "year": period_block(dashboard.get("year")),
        "outstandingCreditCardCents": dashboard.get("outstandingCreditCardCents"),
        "netWorthCents": dashboard.get("netWorthCents"),
        "issues": len(dashboard.get("issues") or []),
        "connectionsNeedingAttention": sum(1 for c in connections if c.get("status") != "ready"),
    }
