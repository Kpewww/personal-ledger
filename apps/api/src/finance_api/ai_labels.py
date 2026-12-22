"""规则识别不出的商户：交给 OpenAI 联网搜索后判断类别，结果按规范化商户名缓存在 merchant_labels。

- 只发商户名、去掉含数字词（参考号、门店号）的描述、Plaid 给的细类和取整到美元的金额；
  不发账户、机构、账号、交易 ID 或姓名。
- 把握达到 AI_CLASSIFY_MIN_CONFIDENCE（默认 0.7）的直接归入；不到的列进待核实，写明模型的猜测，由本人决定。
- 每次同步最多问一批（默认 12 个商户），受同步作业的时间预算和每日上限（AI_DAILY_CLASSIFY，默认 40 个商户）约束；
  失败的商户一天后再试。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import MerchantLabel
from .ledger.classify import classify_all
from .ledger.model import Snapshot
from .ledger.rules import CATEGORY_LABELS, Rules, _words, merchant_key, rules_from_settings

logger = logging.getLogger("finance_api.ai_labels")
TRANSPORT: httpx.BaseTransport | None = None  # 测试注入
DINING_CHANNELS = ("restaurant", "delivery", "treats")
RETRY_AFTER = timedelta(days=1)
CATEGORIES = {k: v for k, v in CATEGORY_LABELS.items() if k != "confirmed_uncategorized"}

INSTRUCTIONS = """你帮一位住在美国的个人整理信用卡和银行流水。下面每一项是一个银行账单上的商户，规则没能判断它属于哪类消费。
请对不认识的商户用网络搜索查一下它是什么店（餐厅、超市、健身房、软件服务等），再归类。

可用类别（只能用这些 id）：
{categories}
如果是 dining，再给 diningChannel：restaurant（堂食或到店）、delivery（外卖平台）、treats（奶茶、咖啡、甜品、烘焙）。其他类别 diningChannel 为 null。

confidence 是你认为这个类别正确的概率（0 到 1）。查不到或拿不准就给低分，不要硬猜高分。
evidence 用中文写一句不超过 30 字的依据，例如“搜索显示是一家拉面店”。

只输出一个 JSON 对象，不要别的文字：
{{"items": [{{"id": "m1", "category": "dining", "diningChannel": "restaurant", "confidence": 0.9, "evidence": "..."}}]}}"""


def load_labels(db: Session, user_id: str, share: bool = False) -> dict:
    """本人的标签。share=True（AI_SHARE_LABELS）时，本人没有的商户再借用另一位用户联网识别出的结果
    （只借模型给的类别，不借本人确认的）。默认不借：不同用户之间互不透露商户。"""
    rows = db.scalars(select(MerchantLabel).where(MerchantLabel.user_id == user_id)).all()
    own = {r.merchant_key: (r.category, r.dining_channel, float(r.confidence or 0), r.evidence, r.source) for r in rows}
    if not share:
        return own
    shared = {k: v for k, v in _shared_ai_labels(db, user_id).items() if not (own.get(k) or (None,))[0]}
    return {**own, **shared}


def _shared_ai_labels(db: Session, user_id: str) -> dict:
    rows = db.scalars(select(MerchantLabel).where(MerchantLabel.user_id != user_id, MerchantLabel.source == "ai",
                                                  MerchantLabel.category.is_not(None))).all()
    out: dict = {}
    for r in sorted(rows, key=lambda r: float(r.confidence or 0)):   # 把握高的覆盖低的
        out[r.merchant_key] = (r.category, r.dining_channel, float(r.confidence or 0), r.evidence, "ai")
    return out


def rules_for_user(db: Session, user_id: str, settings) -> Rules:
    """本人配置 + 已缓存的商户标签。所有发布看板、生成报告的地方都要用它，保证同一份数据算出同一个版本。"""
    from .evidence import load_evidence
    from .subscription_marks import load_marks
    user_settings = settings.for_user(user_id) if hasattr(settings, "for_user") else settings
    from .db.models import UserPayee
    payees = {r.name: r.category for r in db.scalars(select(UserPayee).where(UserPayee.user_id == user_id))}
    return rules_from_settings(user_settings, load_labels(db, user_id, getattr(settings, "ai_share_labels", False)),
                               load_evidence(db, user_id),
                               load_marks(db, user_id), payees)


def _clean(text: str | None) -> str:
    return " ".join(w for w in _words(text) if not any(c.isdigit() for c in w))[:80]


def candidates(snapshot: Snapshot, rules: Rules, existing: dict[str, MerchantLabel], now: datetime,
               limit: int, known: frozenset = frozenset()) -> list[dict]:
    """要联网核实的商户：先是待核实里“商户或类别不明”的，再是所有已计入的刷卡消费商户（核对银行给的类别）。
    按商户去重，金额大的优先；已有标签的跳过（失败或没给出类别的，一天后再试）。
    不查：转账、命中商户规则或常见商户名单的、多用途商户（只看名字判断不了）、另一位用户已经联网识别过的（known）。"""
    out: dict[str, dict] = {}
    txs = {t.id: t for t in snapshot.transactions}
    decisions = classify_all(snapshot, rules)
    unknown = [d for d in decisions if d.kind == "review" and d.issue is not None and d.issue.kind == "classification"
               and "模型猜测" not in d.issue.text]
    spent = sorted((d for d in decisions if d.kind == "spend"), key=lambda d: -d.amount_cents)
    for d in unknown + spent:
        t = txs[d.tx_id]
        text = f"{t.merchant or ''} {t.description or ''}"
        if t.amount_cents <= 0 or (t.channel or "") in rules.transfer_channels or "merchant_rule" in t.tags:
            continue
        if rules.merchant_rule(text, t.amount_cents) is not None or rules.multi_use(text):
            continue
        if d.kind == "spend" and (not t.merchant or d.splits):
            continue
        key = merchant_key(t.merchant or t.description)
        if not key or key in out or key in known:
            continue
        row = existing.get(key)
        if row is not None and (row.category or row.source == "user" or
                                now - _aware(row.updated_at) < RETRY_AFTER):
            continue
        pfc = next((x[4:] for x in t.tags if x.startswith("pfc:")), None)
        out[key] = {"key": key, "merchant": (t.merchant or "")[:80], "description": _clean(t.description),
                    "plaidCategory": pfc, "typicalAmount": f"${round(t.amount_cents / 100)}"}
        if len(out) >= limit:
            break
    return list(out.values())


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _output_text(data: dict) -> str:
    return "".join(part.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                   for part in item.get("content", []) if part.get("type") == "output_text")


def _parse(text: str) -> list[dict]:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("没有 JSON")
    items = json.loads(text[start:end + 1]).get("items")
    if not isinstance(items, list):
        raise ValueError("缺少 items")
    return items


def ask_model(settings, items: list[dict], timeout: float) -> list[dict]:
    """调用 OpenAI Responses API（带网络搜索）。网络搜索被拒时退回不带搜索再问一次。"""
    payload = [{"id": f"m{i + 1}", **{k: v for k, v in it.items() if k != "key"}} for i, it in enumerate(items)]
    body = {
        "model": settings.openai_model,
        "instructions": INSTRUCTIONS.format(categories="\n".join(f"- {k}：{v}" for k, v in CATEGORIES.items())),
        "input": [{"role": "user", "content": "请判断这些商户的类别，输出 json：\n" + json.dumps(payload, ensure_ascii=False)}],
        "tools": [{"type": "web_search"}],
        "max_output_tokens": 6000,
        "store": False,
    }
    if settings.openai_reasoning_effort:
        body["reasoning"] = {"effort": settings.openai_reasoning_effort}
    started = time.monotonic()
    with httpx.Client(timeout=timeout, transport=TRANSPORT) as client:
        url = f"{settings.openai_base_url}/responses"
        headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
        r = client.post(url, json=body, headers=headers)
        if r.status_code == 400:
            logger.warning("商户识别：带网络搜索的请求被拒（HTTP 400），改为不搜索")
            body.pop("tools")
            left = timeout - (time.monotonic() - started)
            if left < 8:
                raise TimeoutError("剩余时间不足")
            r = client.post(url, json=body, headers=headers, timeout=left)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    data = r.json()
    if data.get("status") not in (None, "completed"):
        raise RuntimeError(f"没有写完（{(data.get('incomplete_details') or {}).get('reason')}）")
    by_id = {f"m{i + 1}": it["key"] for i, it in enumerate(items)}
    out = []
    for got in _parse(_output_text(data)):
        key = by_id.get(str(got.get("id")))
        if key is None:
            continue
        category = got.get("category") if got.get("category") in CATEGORIES else None
        channel = got.get("diningChannel") if category == "dining" and got.get("diningChannel") in DINING_CHANNELS else None
        try:
            confidence = max(0.0, min(1.0, float(got.get("confidence") or 0)))
        except (TypeError, ValueError):
            confidence = 0.0
        evidence = str(got.get("evidence") or "")[:120] or None
        out.append({"key": key, "category": category, "dining_channel": channel,
                    "confidence": confidence if category else 0.0, "evidence": evidence})
    return out


def label_unknown_merchants(db: Session, user_id: str, settings, snapshot: Snapshot, rules: Rules,
                            seconds: float, now: datetime | None = None) -> int:
    """问一批未知商户并写入缓存，返回新得到类别的商户数。任何失败都只记日志，不影响同步。"""
    if not (settings.ai_classify_enabled and settings.openai_api_key) or seconds < 10:
        return 0
    from . import ai_budget
    now = now or datetime.now(timezone.utc)
    limit = min(settings.ai_classify_batch, ai_budget.remaining(db, user_id, settings, "classify", now))
    if limit <= 0:
        return 0
    existing = {r.merchant_key: r for r in db.scalars(select(MerchantLabel).where(MerchantLabel.user_id == user_id))}
    known = frozenset(_shared_ai_labels(db, user_id)) if getattr(settings, "ai_share_labels", False) else frozenset()
    items = candidates(snapshot, rules, existing, now, limit, known)
    if not items:
        return 0
    ai_budget.record(db, user_id, "classify", len(items), now)
    started = time.monotonic()
    try:
        results = {r["key"]: r for r in ask_model(settings, items, timeout=seconds)}
        error = None
    except Exception as exc:  # 网络、HTTP、格式错误：本批标记为失败，一天后再试
        results, error = {}, f"{type(exc).__name__}: {exc}"[:120]
    labelled = 0
    for it in items:
        got = results.get(it["key"])
        row = existing.get(it["key"]) or MerchantLabel(user_id=user_id, merchant_key=it["key"])
        row.source, row.model, row.updated_at = "ai", settings.openai_model, now
        row.category = got["category"] if got else None
        row.dining_channel = got["dining_channel"] if got else None
        row.confidence = got["confidence"] if got else 0.0
        row.evidence = got["evidence"] if got else ("调用失败" if error else "模型没有给出")
        db.add(row)
        labelled += bool(row.category)
    db.flush()
    confident = sum(1 for r in results.values() if r["category"] and r["confidence"] >= rules.label_min_confidence)
    logger.info("商户识别：问了 %d 个，得到类别 %d 个，其中把握达标 %d 个，用时 %.1f 秒%s", len(items), labelled,
                confident, time.monotonic() - started, f"；失败：{error}" if error else "")
    return labelled
