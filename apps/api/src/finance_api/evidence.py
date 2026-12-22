"""订单邮件证据：Google Apps Script 把 Amazon、Weee 等订单邮件的纯文本推送过来，
这里用 OpenAI 解析出订单日期、总额和逐件商品（含类别与把握），只保存结构化字段，邮件原文不落库、不进日志。

银行流水仍是金额与入账日的主事实；证据只用于把银行那一笔按商品比例拆到各类别（见 ledger.classify）。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.errors import ApiError
from .db.models import AuditLog, EmailEvidence, EvidenceToken
from .ledger.rules import CATEGORY_LABELS, Evidence

logger = logging.getLogger("finance_api.evidence")
TRANSPORT: httpx.BaseTransport | None = None  # 测试注入
MAX_TEXT = 12_000
CATEGORIES = {k: v for k, v in CATEGORY_LABELS.items() if k != "confirmed_uncategorized"}

INSTRUCTIONS = """你从一封购物订单邮件的纯文本里提取订单信息，用来给个人记账分类。
只输出一个 JSON 对象：
{{"isOrder": true/false, "merchant": "Amazon", "orderId": "…或 null", "orderDate": "YYYY-MM-DD 或 null",
  "totalCents": 整数美分或 null, "items": [{{"name": "商品简称（不超过 30 字）", "amountCents": 整数美分, "category": "类别 id", "confidence": 0 到 1}}]}}

- 不是订单、发货或发票邮件（例如广告、评价邀请）时 isOrder 为 false，其余字段可为 null 或空。
- Amazon 上的 Whole Foods Market 自提/配送订单，merchant 写 "Whole Foods Market"。
- totalCents 是订单实付总额（含税和运费）；items 的 amountCents 是每件商品的小计（单价 × 数量），不含税。
- category 只能用下面的 id：
{categories}
  食品、饮料、日用消耗品（纸巾、清洁用品）归 groceries；超市里现成的熟食（热汤、沙拉吧、寿司、熟食区便当）归 dining；电子产品、衣物、家居用品归 shopping；
  维生素、药品归 health；个人护理用品（洗发水、护肤）归 personal_care。
- confidence 是这件商品类别正确的概率，拿不准就给低分。"""


def parse_email(settings, subject: str, sender: str, text: str, timeout: float = 40.0) -> dict:
    body = {
        "model": settings.openai_model,
        "instructions": INSTRUCTIONS.format(categories="\n".join(f"  - {k}：{v}" for k, v in CATEGORIES.items())),
        "input": [{"role": "user", "content": "请提取这封邮件的订单信息，输出 json。\n"
                   + json.dumps({"from": sender[:200], "subject": subject[:300], "text": text[:MAX_TEXT]},
                                ensure_ascii=False)}],
        "text": {"format": {"type": "json_object"}},
        "max_output_tokens": 4000,
        "store": False,
    }
    if settings.openai_reasoning_effort:
        body["reasoning"] = {"effort": settings.openai_reasoning_effort}
    with httpx.Client(timeout=timeout, transport=TRANSPORT) as client:
        r = client.post(f"{settings.openai_base_url}/responses", json=body,
                        headers={"Authorization": f"Bearer {settings.openai_api_key}"})
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    data = r.json()
    if data.get("status") not in (None, "completed"):
        raise RuntimeError("模型没有写完")
    out = "".join(part.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                  for part in item.get("content", []) if part.get("type") == "output_text")
    start, end = out.find("{"), out.rfind("}")
    if start < 0 or end <= start:
        raise RuntimeError("没有 JSON")
    return json.loads(out[start:end + 1])


def _date(value) -> date | None:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _cents(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def clean_items(raw) -> list[dict]:
    items = []
    for i in raw if isinstance(raw, list) else []:
        if not isinstance(i, dict):
            continue
        amount = _cents(i.get("amountCents"))
        if amount is None or amount < 0:
            continue
        try:
            confidence = max(0.0, min(1.0, float(i.get("confidence") or 0)))
        except (TypeError, ValueError):
            confidence = 0.0
        category = i.get("category") if i.get("category") in CATEGORIES else None
        items.append({"name": str(i.get("name") or "")[:60], "amountCents": amount,
                      "category": category, "confidence": confidence if category else 0.0})
    return items[:60]


def _hash(token: str) -> str:
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()


def user_for_token(settings, header: str | None, db: Session | None = None) -> str:
    """Authorization: Bearer <令牌>。令牌来自网站上生成的（库里只存哈希），或敏感环境变量 EVIDENCE_TOKENS。"""
    import hmac
    from datetime import datetime, timezone
    given = (header or "").removeprefix("Bearer ").strip()
    matched = None
    for token, user_id in settings.evidence_tokens:
        if given and hmac.compare_digest(token.encode(), given.encode()):
            matched = user_id
    if matched is None and given and db is not None:
        row = db.scalars(select(EvidenceToken).where(EvidenceToken.token_hash == _hash(given))).first()
        if row is not None:
            row.last_used_at = datetime.now(timezone.utc)
            matched = row.user_id
    if matched is None:
        raise ApiError(401, "UNAUTHENTICATED", "凭据无效。")
    return matched


def _iso(value) -> str | None:
    if value is None:
        return None
    from datetime import timezone
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def token_status(db: Session, user_id: str) -> dict:
    from sqlalchemy import func
    row = db.get(EvidenceToken, user_id)
    counts = dict(db.execute(select(EmailEvidence.status, func.count()).where(EmailEvidence.user_id == user_id)
                             .group_by(EmailEvidence.status)).all())
    return {"configured": row is not None, "createdAt": _iso(row.created_at) if row else None,
            "lastUsedAt": _iso(row.last_used_at) if row else None,
            "emails": {"parsed": counts.get("parsed", 0), "notOrder": counts.get("not_order", 0),
                       "failed": counts.get("failed", 0)}}


def issue_token(db: Session, user_id: str, endpoint: str) -> dict:
    """生成新令牌（旧的立即失效），返回令牌和已填好的脚本。令牌只在这里出现一次。"""
    import secrets
    from datetime import datetime, timezone
    from .evidence_script import render_script
    token = secrets.token_urlsafe(30)
    now = datetime.now(timezone.utc)
    row = db.get(EvidenceToken, user_id) or EvidenceToken(user_id=user_id)
    row.token_hash, row.created_at, row.last_used_at = _hash(token), now, None
    db.add(row)
    db.add(AuditLog(user_id=user_id, action="evidence.token_issued", detail={}))
    db.flush()
    return {"token": token, "endpoint": endpoint, "script": render_script(endpoint, token), "createdAt": _iso(now)}


def revoke_token(db: Session, user_id: str) -> None:
    row = db.get(EvidenceToken, user_id)
    if row is not None:
        db.delete(row)
        db.add(AuditLog(user_id=user_id, action="evidence.token_revoked", detail={}))
        db.flush()


def ingest(db: Session, user_id: str, payload: dict, settings) -> dict:
    """幂等：同一 messageId 只解析一次。返回 {status, merchant, items}（不含商品名）。"""
    message_id = payload.get("messageId")
    if not isinstance(message_id, str) or not 1 <= len(message_id) <= 128:
        raise ApiError(400, "BAD_REQUEST", "需要 messageId。")
    text = payload.get("text")
    if text is not None and not isinstance(text, str):
        raise ApiError(400, "BAD_REQUEST", "text 必须是字符串。")
    existing = db.get(EmailEvidence, (user_id, message_id))
    if existing is not None and existing.status not in ("failed", "skipped"):
        return {"status": existing.status, "duplicate": True}
    if not (text or "").strip():
        # 没有正文的邮件（纯图片等）不可能解析出订单：记为 not_order 并返回 2xx，
        # 这样脚本会把它记为已推送；以前回 400，脚本每小时重推，平白唤醒数据库
        row = existing or EmailEvidence(user_id=user_id, message_id=message_id, items=[])
        row.status, row.items = "not_order", []
        db.add(row)
        db.flush()
        return {"status": "not_order", "items": 0}
    from .accounts import ai_allowed
    if not ai_allowed(db, user_id, settings):
        # 本人没同意用 AI：只记下“跳过”，不解析；以后打开 AI，脚本再推时会重新解析
        row = existing or EmailEvidence(user_id=user_id, message_id=message_id, items=[])
        row.status, row.items = "skipped", []
        db.add(row)
        db.flush()
        return {"status": "skipped", "items": 0}
    if not settings.openai_api_key:
        raise ApiError(503, "SOURCE_UNAVAILABLE", "没有配置模型，无法解析。")
    from . import ai_budget
    now = datetime.now(timezone.utc)
    if ai_budget.remaining(db, user_id, settings, "receipt", now) <= 0:
        # 不记为已推送：脚本下次运行会再推这封
        raise ApiError(429, "RATE_LIMITED", "今天解析订单邮件的额度已用完，明天再推。")
    ai_budget.record(db, user_id, "receipt", 1, now)
    row = existing or EmailEvidence(user_id=user_id, message_id=message_id, items=[])
    try:
        parsed = parse_email(settings, str(payload.get("subject") or ""), str(payload.get("from") or ""), text)
        if not parsed.get("isOrder"):
            row.status, row.items = "not_order", []
        else:
            row.status = "parsed"
            row.merchant = str(parsed.get("merchant") or "")[:120] or None
            row.order_id = str(parsed.get("orderId") or "")[:80] or None
            row.order_date = _date(parsed.get("orderDate"))
            row.total_cents = _cents(parsed.get("totalCents"))
            row.items = clean_items(parsed.get("items"))
    except Exception as exc:   # 解析失败：记一条，下次推送时重试
        row.status, row.items = "failed", []
        logger.warning("订单邮件解析失败：%s", type(exc).__name__)
    row.model = settings.openai_model
    db.add(row)
    db.add(AuditLog(user_id=user_id, action="evidence.email", detail={"status": row.status, "items": len(row.items)}))
    db.flush()
    return {"status": row.status, "items": len(row.items)}


def load_evidence(db: Session, user_id: str) -> tuple[Evidence, ...]:
    rows = db.scalars(select(EmailEvidence).where(EmailEvidence.user_id == user_id,
                                                  EmailEvidence.status == "parsed")).all()
    return tuple(Evidence(r.message_id, r.merchant, r.order_date, r.total_cents, tuple(r.items or ()))
                 for r in rows)
