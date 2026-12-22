"""requirements.md §5 订阅：月付/年付/取消/待核实。

来源有三种，优先级从高到低：
1. 本人在订阅页的手动标记（Rules.subscription_marks）：stopped 已停、active 是订阅（可手动添加）、ignore 不是订阅；
2. 快照里的订阅规则（snapshot.subscriptions，导入的数据才有）；
3. 从交易里自动识别（按规范化商户名分组）。

停扣判断：月付过了预计扣款日 + 宽限期且这段时间数据完整，或者已经超过两个周期没扣款（不再要求所有银行都覆盖完整）；
年付超过一年零一个月没扣款。停扣的列进“已取消”，写明最后一次扣款日。
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import date, timedelta

from ..timeutil import add_months, days_in_month
from .engine import LedgerView
from .rules import merchant_display, merchant_key

logger = logging.getLogger("finance_api.subscriptions")
STOP_GRACE_DAYS = 5
MONTHLY_STOP_DAYS = 65     # 超过两个月付周期没扣款：不看覆盖，直接按已停
ANNUAL_STOP_DAYS = 365 + 31
SHOW_STOPPED_DAYS = 400    # 自动判定的已停订阅，只列最近一年多的
# 自动识别订阅时不看这些类别：房租、水电、话费等固定支出和日常消费另有口径
NOT_SUBSCRIPTION = frozenset({"rent", "utilities", "phone", "groceries", "dining", "transport", "travel", "health"})
KNOWN_SUBSCRIPTION = re.compile(
    r"netflix|spotify|hulu|disney|youtube|apple\.com/bill|icloud|google ?(one|storage)|chatgpt|openai|claude|anthropic|"
    r"adobe|microsoft|dropbox|notion|audible|kindle unlimited|prime video|amazon prime|max\.com|hbo|paramount|peacock|"
    r"fireflies|otter|grammarly|canva|figma|github|cursor|midjourney|perplexity|linkedin|zoom|slack|1password|nordvpn|"
    r"expressvpn|duolingo|patreon|substack|medium|crunchyroll|bypass|leetcode|simplify",
    re.IGNORECASE,
)


# 同一服务在账单上的写法不一（“OPENAI *CHATGPT SUBSCR”“OpenAI”“CHATGPT SUBSCRIPTION”），按品牌归成一组
BRANDS = (("chatgpt", "ChatGPT"), ("openai", "ChatGPT"), ("anthropic", "Claude"), ("claude", "Claude"))


def _brand(text: str) -> tuple[str, str] | None:
    low = text.lower()
    return next(((name.lower(), name) for word, name in BRANDS if re.search(rf"\b{word}\b", low)), None)


def _next_month(last: date) -> date:
    y, m = add_months(last.year, last.month, 1)
    return date(y, m, min(last.day, days_in_month(y, m)))


def _next_year(last: date) -> date:
    return date(last.year + 1, last.month, min(last.day, days_in_month(last.year + 1, last.month)))


def _similar(a: int, b: int, tolerance: float = 0.10) -> bool:
    return a > 0 and b > 0 and abs(a - b) <= tolerance * max(a, b)


def _stopped(cadence: str, last_on: date | None, cutoff: date, view: LedgerView) -> bool:
    if last_on is None:
        return False
    if cadence == "annual":
        return (cutoff - last_on).days > ANNUAL_STOP_DAYS
    if (cutoff - last_on).days > MONTHLY_STOP_DAYS:
        return True
    return _next_month(last_on) + timedelta(days=STOP_GRACE_DAYS) < cutoff and view.coverage(last_on, cutoff) == "complete"


def _row(key: str, name: str, cadence: str, found: list, amount: int | None, cutoff: date, view: LedgerView) -> dict:
    last_on, last_amount = found[-1] if found else (None, None)
    window_start = cutoff.replace(day=1) if cadence == "monthly" else date(cutoff.year, 1, 1)
    if any(window_start <= on <= cutoff for on, _ in found):
        settled = True
    elif view.coverage(window_start, cutoff) == "complete":
        settled = False
    else:
        settled = None  # 资料不全只能待核实
    nxt = None if last_on is None else (_next_month(last_on) if cadence == "monthly" else _next_year(last_on))
    return {"key": key, "name": name, "amountCents": last_amount if last_amount is not None else amount,
            "lastPostedOn": last_on.isoformat() if last_on else None,
            "nextDueOn": nxt.isoformat() if nxt else None, "settled": settled}


def build_subscriptions(view: LedgerView) -> dict:
    snap = view.snapshot
    cutoff = snap.cutoff
    tx_by_id = {t.id: t for t in snap.transactions}
    charges: dict[str, list[tuple[date, int]]] = {}
    names: dict[str, str] = {}
    categories: dict[str, str | None] = {}
    for d in view.decisions:
        if d.kind != "spend" or d.posted_on is None or d.posted_on > cutoff:
            continue
        t = tx_by_id[d.tx_id]
        brand = _brand(f"{t.merchant or ''} {t.description or ''}")
        key = brand[0] if brand else merchant_key(t.merchant or t.description)
        if not key:
            continue
        charges.setdefault(key, []).append((d.posted_on, d.amount_cents))
        names.setdefault(key, brand[1] if brand else merchant_display(t.merchant or t.description) or key)
        categories[key] = d.category
    for items in charges.values():
        items.sort()

    marks = {m[0]: m for m in view.rules.subscription_marks}
    out = {"monthly": [], "annual": []}
    cancelled, review, review_items = [], [], []
    done: set[str] = set()

    def ask(key: str, name: str, text: str) -> None:
        review.append(text)
        review_items.append({"key": key, "name": name, "text": text})

    def stop(key: str, name: str, last_on: date | None, ends_on: date | None = None) -> None:
        cancelled.append({"key": key, "name": name, "endsOn": ends_on.isoformat() if ends_on else None,
                          "lastPostedOn": last_on.isoformat() if last_on else None})

    # 1. 手动标记
    for key, action, mark_name, cadence, amount, marked_on in marks.values():
        done.add(key)
        found = charges.get(key, [])
        name = mark_name or names.get(key) or key
        last_on = found[-1][0] if found else None
        if action == "ignore":
            continue
        if action == "stopped":
            marked = date.fromisoformat(marked_on)
            if last_on is not None and last_on > marked:
                ask(key, name, f"{name}：您标记过已停，但 {last_on.isoformat()} 又扣了 {fmt(found[-1][1])}，请确认。")
                out[cadence or _guess_cadence(found)].append(_row(key, name, cadence or _guess_cadence(found),
                                                                     found, amount, cutoff, view))
            else:
                stop(key, name, last_on, marked)
            continue
        kind = cadence or _guess_cadence(found)
        out[kind].append(_row(key, name, kind, found, amount, cutoff, view))

    # 2. 快照里的订阅规则
    for rule in snap.subscriptions:
        key = merchant_key(rule.merchant) or merchant_key(rule.name)
        if key in done:
            continue
        done.add(key)
        if rule.owner == "partner":
            continue  # 家人自己的订阅排除
        if rule.status == "cancelled":
            cancelled.append({"key": key, "name": rule.name,
                              "endsOn": rule.ends_on.isoformat() if rule.ends_on else None})
            continue
        if rule.status != "active":
            ask(key, rule.name, f"{rule.name}：状态待核实。")
            continue
        if rule.cadence not in ("monthly", "annual"):
            ask(key, rule.name, f"{rule.name}：扣款周期未知。")
            continue
        found = charges.get(key, [])
        last_on = found[-1][0] if found else None
        if _stopped(rule.cadence, last_on, cutoff, view):
            stop(key, rule.name, last_on)
            continue
        out[rule.cadence].append(_row(key, rule.name, rule.cadence, found, rule.amount_cents, cutoff, view))

    # 3. 从交易自动识别
    for key, items in charges.items():
        if key in done or categories.get(key) in NOT_SUBSCRIPTION:
            continue
        name = names.get(key) or key
        known = bool(KNOWN_SUBSCRIPTION.search(name) or KNOWN_SUBSCRIPTION.search(key))
        last_on, last_amount = items[-1]
        kind = _detect_cadence(items, known)
        if kind is None:
            if len(items) == 1 and known and (cutoff - last_on).days <= 35:
                ask(key, name, f"{name}：{last_on.isoformat()} 扣款 {fmt(last_amount)}，像是订阅服务，"
                               "再扣一次后会自动确认，也可以现在标记。")
            continue
        if _stopped(kind, last_on, cutoff, view):
            if (cutoff - last_on).days <= SHOW_STOPPED_DAYS:
                stop(key, name, last_on)
            continue
        if kind == "monthly" and len(items) < 3 and not known:
            ask(key, name, f"{name}：最近两次扣款相隔约一个月、金额相近（{fmt(last_amount)}），疑似月付订阅，请确认。")
            continue
        out[kind].append(_row(key, name, kind, items, None, cutoff, view))

    cancelled.sort(key=lambda c: c.get("lastPostedOn") or c.get("endsOn") or "", reverse=True)
    _log_missing(view, out, cancelled, review_items)
    return {
        "version": snap.version,
        "asOf": cutoff.isoformat(),
        "monthly": out["monthly"],
        "annual": out["annual"],
        "cancelled": cancelled,
        "needsReview": review,
        "reviewItems": review_items,
    }


def _log_missing(view: LedgerView, out: dict, cancelled: list, review_items: list) -> None:
    """只写服务器日志：已知订阅服务（公开品牌名）有交易、却没出现在订阅页任何一栏时，记下原因线索。
    只记品牌、笔数、判定类型、类别和扣款间隔天数，不记金额、账户或其他商户。"""
    shown = {r["key"] for rows in out.values() for r in rows} | {c["key"] for c in cancelled} | {
        i["key"] for i in review_items}
    tx_by_id = {t.id: t for t in view.snapshot.transactions}
    seen: dict[str, list] = {}
    for d in view.decisions:
        t = tx_by_id.get(d.tx_id)
        if t is None or t.amount_cents <= 0:
            continue
        text = f"{t.merchant or ''} {t.description or ''}"
        brand = _brand(text)
        match = KNOWN_SUBSCRIPTION.search(text)
        key = brand[0] if brand else (match.group(0).lower() if match else None)
        if key is None or key in shown or merchant_key(t.merchant or t.description) in shown:
            continue
        seen.setdefault(key, []).append((d.posted_on or t.posted_on, d.kind, d.category))
    for key, rows in seen.items():
        rows.sort(key=lambda r: r[0] or date.min)
        days = [r[0] for r in rows if r[0]]
        gaps = [(b - a).days for a, b in zip(days, days[1:])][-4:]
        logger.info("订阅诊断：%s 有 %d 笔未列入订阅页；判定 %s；类别 %s；最近间隔 %s 天；最后一笔 %s", key, len(rows),
                    dict(Counter(r[1] for r in rows)), dict(Counter(r[2] for r in rows)), gaps,
                    days[-1].isoformat() if days else None)


def _detect_cadence(items: list, known: bool) -> str | None:
    """月付：最近几次扣款间隔 25–35 天；金额要相近（最近两次相差 10% 以内），已知订阅服务允许改过价格。
    年付：某两次扣款相隔 350–380 天、金额相近。"""
    if len(items) < 2:
        return None
    recent = items[-3:]
    gaps = [(b[0] - a[0]).days for a, b in zip(recent, recent[1:])]
    if all(25 <= g <= 35 for g in gaps) and (known or _similar(recent[-2][1], recent[-1][1])):
        return "monthly"
    if any(350 <= (b[0] - a[0]).days <= 380 and (known or _similar(a[1], b[1])) for a, b in zip(items, items[1:])):
        return "annual"
    return None


def _guess_cadence(found: list) -> str:
    if len(found) >= 2 and (found[-1][0] - found[-2][0]).days > 200:
        return "annual"
    return "monthly"


def fmt(cents: int) -> str:
    from ..money import fmt_usd
    return fmt_usd(cents)
