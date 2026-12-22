"""由一个快照计算看板与订阅（契约 v1 的 Dashboard / Subscriptions）。

同一份 Decision 列表驱动周、月、同期序列、饼图和待核实项，保证各处口径一致。
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from ..money import fmt_usd, mean_cents
from ..timeutil import add_months, days_in_month, daterange
from .classify import INCOME_REASON, Decision, Issue, classify_all
from .model import Snapshot
from .rules import Rules, merchant_key

logger = logging.getLogger("finance_api.ledger")
MERGEABLE_ISSUES = ("classification", "ownership", "refund_unmatched")

MONTH_ABBR = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


@dataclass
class LedgerView:
    snapshot: Snapshot
    rules: Rules
    decisions: list[Decision]

    def __post_init__(self):
        self.daily_net: dict[date, int] = defaultdict(int)
        self.by_day_category: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.by_day_breakdown: dict[date, dict[tuple[str, str], int]] = defaultdict(lambda: defaultdict(int))
        self.daily_split: dict[date, int] = defaultdict(int)
        for d in self.decisions:
            if d.counts_in_categories:
                self.daily_net[d.posted_on] += d.amount_cents
                for category, breakdown, amount, _ in d.parts():
                    self.by_day_category[d.posted_on][category] += amount
                    if breakdown:
                        self.by_day_breakdown[d.posted_on][(category, breakdown)] += amount
            elif d.kind == "split":
                self.daily_net[d.posted_on] -= d.amount_cents
                self.daily_split[d.posted_on] += d.amount_cents

    # ---- 覆盖 ----
    def coverage(self, start: date, end: date) -> str:
        conns = self.snapshot.connections
        if conns and all(c.covers(start, end) for c in conns):
            return "complete"
        if any(c.overlaps(start, end) for c in conns):
            return "partial"
        return "unavailable"

    def day_covered(self, day: date) -> bool:
        return self.coverage(day, day) == "complete"

    # ---- 期间合计 ----
    def totals(self, start: date, end: date) -> dict:
        coverage = self.coverage(start, end)
        period = {"from": start.isoformat(), "through": end.isoformat()}
        if coverage == "unavailable":
            return {"period": period, "categoryNetCents": None, "zelleSplitCents": None,
                    "personalNetCents": None, "coverage": coverage}
        category_net = sum(v for day in daterange(start, end) for v in self.by_day_category.get(day, {}).values())
        split = sum(self.daily_split.get(day, 0) for day in daterange(start, end))
        return {"period": period, "categoryNetCents": category_net, "zelleSplitCents": split,
                "personalNetCents": category_net - split, "coverage": coverage}

    def categories(self, start: date, end: date) -> list[dict]:
        net: dict[str, int] = defaultdict(int)
        parts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        seen: set[str] = set()
        for day in daterange(start, end):
            for cat, v in self.by_day_category.get(day, {}).items():
                net[cat] += v
                seen.add(cat)
            for (cat, label), v in self.by_day_breakdown.get(day, {}).items():
                parts[cat][label] += v
        rows = []
        for cat in seen:
            breakdown = [{"label": k, "netCents": v} for k, v in parts[cat].items() if v != 0]
            breakdown.sort(key=lambda r: (-r["netCents"], r["label"]))
            rows.append({"id": cat, "label": self.rules.category_label(cat), "netCents": net[cat], "breakdown": breakdown})
        rows.sort(key=lambda r: (-r["netCents"], r["id"]))
        return rows

    # ---- 日序列 ----
    def month_points(self, year: int, month: int, last_day: int) -> list[dict] | None:
        """1..last_day 的逐日累计；任一日不在完整覆盖内返回 None（该月不可作已核实同期）。"""
        points, running = [], 0
        for day in range(1, last_day + 1):
            d = date(year, month, day)
            if not self.day_covered(d):
                return None
            running += self.daily_net.get(d, 0)
            points.append({"day": day, "date": d.isoformat(), "cumulativeCents": running, "sampleCount": 1})
        return points

    def current_points(self, year: int, month: int, last_day: int) -> list[dict]:
        """本月线：缺覆盖的日子留 null，之后的累计也未知。"""
        points, running, known = [], 0, True
        for day in range(1, last_day + 1):
            d = date(year, month, day)
            known = known and self.day_covered(d)
            running += self.daily_net.get(d, 0)
            points.append({"day": day, "date": d.isoformat(),
                           "cumulativeCents": running if known else None, "sampleCount": 1 if known else 0})
        return points

    def month_complete(self, year: int, month: int) -> bool:
        return self.coverage(date(year, month, 1), date(year, month, days_in_month(year, month))) == "complete"


def series_id(year: int, month: int, report_year: int) -> str:
    abbr = MONTH_ABBR[month - 1]
    return abbr if year == report_year else f"{abbr}{year}"


def series_label(year: int, month: int) -> str:
    return f"{year} 年 {month} 月"


def build_spending(view: LedgerView) -> dict:
    cutoff = view.snapshot.cutoff
    y, m, n = cutoff.year, cutoff.month, cutoff.day
    month_start = date(y, m, 1)
    categories = view.categories(month_start, cutoff)
    current_id = series_id(y, m, y)
    series: dict[str, dict] = {}
    current = {"id": current_id, "label": series_label(y, m), "sourceMonths": [f"{y}-{m:02d}"],
               "points": view.current_points(y, m, n)}

    def month_series(yy: int, mm: int) -> dict | None:
        sid = series_id(yy, mm, y)
        if sid in series:
            return series[sid]
        points = view.month_points(yy, mm, min(n, days_in_month(yy, mm)))
        if points is None:
            return None
        series[sid] = {"id": sid, "label": series_label(yy, mm), "sourceMonths": [f"{yy}-{mm:02d}"], "points": points}
        return series[sid]

    def option(oid: str, label: str, s: dict | None, reason: str) -> dict:
        if s is None:
            return {"id": oid, "label": label, "seriesId": None, "commonDays": 0, "unavailableReason": reason}
        common = sum(
            1 for a, b in zip(current["points"], s["points"])
            if a["cumulativeCents"] is not None and b["cumulativeCents"] is not None
        )
        return {"id": oid, "label": label, "seriesId": s["id"], "commonDays": common, "unavailableReason": None}

    missing = "该月缺已核实的日序列"
    options = []
    py, pm = add_months(y, m, -1)
    options.append(option("previous", "上月同期", month_series(py, pm), missing))
    jy = y - 1 if m == 1 else y
    options.append(option("january", "1 月同期", month_series(jy, 1), missing))

    # 历史同期平均：报告月之前、覆盖完整的月份
    sources = []
    first = min((c.coverage_from for c in view.snapshot.connections if c.coverage_from), default=None)
    if first is not None:
        yy, mm = first.year, first.month
        while (yy, mm) < (y, m):
            if view.month_complete(yy, mm):
                sources.append((yy, mm))
            yy, mm = add_months(yy, mm, 1)
    avg = None
    if sources:
        source_series = [month_series(yy, mm) for yy, mm in sources]
        points = []
        for day in range(1, n + 1):
            values = [p["cumulativeCents"] for s in source_series for p in s["points"] if p["day"] == day]
            if not values:
                break
            points.append({"day": day, "date": None, "cumulativeCents": mean_cents(values), "sampleCount": len(values)})
        avg = {"id": "avg", "label": "历史同期平均",
               "sourceMonths": sorted(f"{yy}-{mm:02d}" for yy, mm in sources), "points": points}
    options.append(option("historical_mean", "历史同期平均", avg, "缺少可比且完整的历史月份"))

    for mm in range(1, 13):
        oid, label = f"{y}-{mm:02d}", series_label(y, mm)
        if mm == m:
            options.append(option(oid, label, None, "报告当月"))
        elif mm > m:
            options.append(option(oid, label, None, "报告时尚未到该月"))
        else:
            options.append(option(oid, label, month_series(y, mm), missing))

    ordered = [current] + sorted(series.values(), key=lambda s: s["sourceMonths"][0], reverse=True)
    if avg:
        ordered.append(avg)

    # 自选月份：报告月之前、有覆盖的每个月附完整自然月序列（1 日到月末），报告当月沿用本月线
    month_refs, full_series = [], []
    if first is not None:
        yy, mm = first.year, first.month
        while (yy, mm) < (y, m):
            points = view.current_points(yy, mm, days_in_month(yy, mm))
            if any(p["cumulativeCents"] is not None for p in points):
                sid = f"full-{yy}-{mm:02d}"
                full_series.append({"id": sid, "label": series_label(yy, mm) + "（整月）",
                                    "sourceMonths": [f"{yy}-{mm:02d}"], "points": points})
                month_refs.append({"month": f"{yy}-{mm:02d}", "seriesId": sid,
                                   "coverage": view.coverage(date(yy, mm, 1), date(yy, mm, days_in_month(yy, mm))),
                                   "isReportMonth": False})
            yy, mm = add_months(yy, mm, 1)
    month_refs.append({"month": f"{y}-{m:02d}", "seriesId": current_id,
                       "coverage": view.coverage(month_start, cutoff), "isReportMonth": True})
    ordered.extend(full_series)
    positive = [c["netCents"] for c in categories if c["netCents"] > 0]
    negative = [c["netCents"] for c in categories if c["netCents"] < 0]
    month_coverage = view.coverage(month_start, cutoff)
    return {
        "categories": categories,
        "pieDenominatorCents": sum(positive) if month_coverage != "unavailable" else None,
        "negativeCategoryNetCents": sum(negative) if month_coverage != "unavailable" else None,
        "currentSeriesId": current_id,
        "defaultOptionId": "previous",
        "series": ordered,
        "options": options,
        "monthSeries": month_refs,
        "dayItems": build_day_items(view, month_start, cutoff),
        "monthCategories": [month_categories(view, ref["month"]) for ref in month_refs
                            if not ref["isReportMonth"] and ref["coverage"] != "unavailable"],
        **({"incomeDays": income_days} if (income_days := build_income_days(view, month_start, cutoff)) else {}),
        **({"pendingDays": pending_days} if (pending_days := build_pending_days(
            view, month_start, date(month_start.year, month_start.month, days_in_month(month_start.year, month_start.month))))
           else {}),
    }


RECENT_DAYS = 90


def build_recent_days(view: LedgerView, cutoff: date) -> list[dict]:
    """截至报告日最近 90 天每天的个人净消费（已扣 Zelle 分摊，只含已入账），旧到新。
    供总览卡片选“昨日 / 近三日 / 近七日 / 某一日”；覆盖不可用的日子金额为 null。"""
    out = []
    for offset in range(RECENT_DAYS - 1, -1, -1):
        day = cutoff - timedelta(days=offset)
        t = view.totals(day, day)
        out.append({"date": day.isoformat(), "personalNetCents": t["personalNetCents"], "coverage": t["coverage"]})
    return out


def month_categories(view: LedgerView, month: str) -> dict:
    """往月的分类（整月）和逐笔明细，供“本月消费分类”切换月份。结构同 categoryPeriods 加 month 与 dayItems。"""
    yy, mm = int(month[:4]), int(month[5:7])
    start, end = date(yy, mm, 1), date(yy, mm, days_in_month(yy, mm))
    return {"month": month, **category_period(view, start, end), "dayItems": build_day_items(view, start, end)}


def build_pending_days(view: LedgerView, start: date, end: date) -> list[dict]:
    """待入账按消费日期分组（只含像消费的：刷卡或有类别的支出、转给固定收款人的 Zelle；不含其他转账和还款），供月度趋势画虚线占位、
    本月消费分类“含待入账”时按类别加上。不计入任何正式合计。categoryId 是银行给的初判类别，可能为空。"""
    rules = view.rules
    tx = {t.id: t for t in view.snapshot.transactions}
    days: dict[date, list[dict]] = defaultdict(list)
    for d in view.decisions:
        t = tx.get(d.tx_id)
        if d.kind != "pending" or t is None or t.occurred_on is None or not start <= t.occurred_on <= end:
            continue
        category = t.category
        if (t.channel or "") in rules.transfer_channels:
            # 转账一般不算消费；转给固定收款人（例如房租）的照常计入，类别用固定收款人的类别
            payee = rules.payee_category(t.counterparty) if t.amount_cents > 0 else None
            if payee is None or (t.counterparty or "").strip() in rules.self_names:
                continue
            category = payee[1]
        elif t.nature in rules.ignored_natures or not (t.category or t.channel == "card"):
            continue
        days[t.occurred_on].append({"merchant": t.merchant or t.counterparty or t.description or "未知商户",
                                    "amountCents": t.amount_cents, "categoryId": category})
    return [{"date": day.isoformat(), "totalCents": sum(i["amountCents"] for i in items),
             "items": sorted(items, key=lambda i: -i["amountCents"])} for day, items in sorted(days.items())]


def build_income_days(view: LedgerView, start: date, end: date) -> list[dict]:
    """本月已入账的收入（工资、利息等流入；不含本人互转、退款、朋友转来的分摊 Zelle），按入账日分组，金额为正数。
    只供月度趋势画“本月收入”线，不计入任何消费合计。"""
    tx = {t.id: t for t in view.snapshot.transactions}
    days: dict[date, list[dict]] = defaultdict(list)
    for d in view.decisions:
        t = tx.get(d.tx_id)
        if (d.kind != "ignored" or d.reason != INCOME_REASON or t is None or d.posted_on is None
                or not start <= d.posted_on <= end or t.amount_cents >= 0):
            continue
        days[d.posted_on].append({"merchant": t.counterparty or t.merchant or t.description or "收入", "amountCents": -t.amount_cents})
    return [{"date": day.isoformat(), "totalCents": sum(i["amountCents"] for i in items),
             "items": sorted(items, key=lambda i: -i["amountCents"])} for day, items in sorted(days.items())]


def build_day_items(view: LedgerView, start: date, end: date) -> list[dict]:
    """本月每天计入分类的逐笔消费（含退款冲减），供趋势图下方“当天花在哪”。每天各项之和 = 当天分类净额。"""
    tx = {t.id: t for t in view.snapshot.transactions}
    days: dict[date, list[dict]] = defaultdict(list)
    for d in view.decisions:
        if d.counts_in_categories and d.posted_on and start <= d.posted_on <= end:
            t = tx.get(d.tx_id)
            name = (t.merchant or t.counterparty or t.description) if t else None
            for category, _, amount, note in d.parts():
                label = (name or "未知商户") + (f"（{note}）" if note else "")
                days[d.posted_on].append({"merchant": label, "categoryId": category, "amountCents": amount,
                                          "reason": d.reason})
    return [{"date": day.isoformat(), "items": sorted(items, key=lambda i: (-i["amountCents"], i["merchant"]))}
            for day, items in sorted(days.items())]


def category_period(view: LedgerView, start: date, end: date) -> dict:
    """某期间的分类汇总，与本月 spending.categories 同一结构、同一规则（近 7 日、本年）。"""
    coverage = view.coverage(start, end)
    period = {"from": start.isoformat(), "through": end.isoformat()}
    if coverage == "unavailable":
        return {"period": period, "coverage": coverage, "categories": [],
                "pieDenominatorCents": None, "negativeCategoryNetCents": None}
    categories = view.categories(start, end)
    return {"period": period, "coverage": coverage, "categories": categories,
            "pieDenominatorCents": sum(c["netCents"] for c in categories if c["netCents"] > 0),
            "negativeCategoryNetCents": sum(c["netCents"] for c in categories if c["netCents"] < 0)}


def build_category_periods(view: LedgerView) -> dict:
    cutoff = view.snapshot.cutoff
    return {"week": category_period(view, cutoff - timedelta(days=6), cutoff),
            "year": category_period(view, date(cutoff.year, 1, 1), cutoff)}


def pending_charges(snapshot: Snapshot, kind: str) -> int:
    """某类账户（credit_card 或 cash）上待入账的净流出：银行余额里还没算进去、但已经花出去的钱。已被入账记录取代的不计。"""
    superseded = {t.pending_transaction_id for t in snapshot.transactions
                  if t.status == "posted" and t.pending_transaction_id}
    ids = {a.id for a in snapshot.accounts.values() if a.kind == kind}
    total = sum(t.amount_cents for t in snapshot.transactions
                if t.status == "pending" and t.account_id in ids and t.id not in superseded)
    return max(0, total)


def pending_card_charges(snapshot: Snapshot) -> int:
    return pending_charges(snapshot, "credit_card")


def build_balances(snapshot: Snapshot) -> tuple[dict, list[Issue]]:
    accounts = list(snapshot.accounts.values())
    known = [a for a in accounts if a.position_cents is not None]
    issues = []
    ready = all(c.status == "ready" for c in snapshot.connections)
    if not known:
        coverage = "unavailable"
    elif len(known) == len(accounts) and ready:
        coverage = "complete"
    else:
        coverage = "partial"
        for a in accounts:
            if a.position_cents is None:
                issues.append(Issue("balance", f"{a.label}：来源未提供余额，净资产与欠款为部分覆盖。", None, False, None))
    positions = [a.position_cents for a in known]
    cards = [a.position_cents for a in known if a.kind == "credit_card"]
    pending_cards = pending_charges(snapshot, "credit_card")
    pending_cash = pending_charges(snapshot, "cash")
    if coverage == "unavailable":
        assets = liabilities = net = outstanding = overpay = None
    else:
        assets = sum(max(0, p) for p in positions)
        liabilities = -sum(min(0, p) for p in positions)
        # 净资产 = 已有的钱 − 所有还没还的钱：余额上的欠款，加上信用卡和支票/储蓄上还没正式入账（不在余额里）的支出
        net = assets - liabilities - pending_cards - pending_cash
        outstanding = sum(max(0, -p) for p in cards)
        overpay = sum(max(0, p) for p in cards)
    change = None
    prev = snapshot.previous_balances
    if prev is not None and coverage == "complete" and set(prev) == {a.id for a in accounts}:
        change = (net + pending_cards + pending_cash) - sum(prev.values())   # 同期变化只比余额，口径与上期一致
    return {
        "pendingCardChargesCents": pending_cards,
        **({"pendingCashChargesCents": pending_cash} if pending_cash else {}),
        "outstandingCreditCardCents": outstanding,
        "creditOverpaymentCents": overpay,
        "assetsCents": assets,
        "liabilitiesCents": liabilities,
        "netWorthCents": net,
        "comparableNetWorthChangeCents": change,
        "balanceCoverage": coverage,
    }, issues


def _account(a) -> dict:
    out = {"label": a.label, "kind": a.kind, "positionCents": a.position_cents, "balanceAsOf": a.balance_as_of}
    if a.kind == "credit_card" and a.credit_limit_cents:   # 只在来源给出额度时出现，旧数据和样例不变
        out["creditLimitCents"] = a.credit_limit_cents
    return out


def connection_api(c) -> dict:
    return {
        "id": c.id,
        "institution": c.institution,
        "status": c.status,
        "coverage": None if c.coverage_from is None else {"from": c.coverage_from.isoformat(), "through": c.coverage_through.isoformat()},
        "transactionSourceUpdatedAt": c.transaction_source_updated_at,
        "appLastSuccessfulReadAt": c.app_last_successful_read_at,
        "canRequestUpdate": c.can_request_update,
        "accounts": [_account(a) for a in c.accounts],
    }


def build_dashboard(snapshot: Snapshot, rules: Rules | None = None) -> tuple[dict, LedgerView]:
    rules = rules or Rules()
    view = LedgerView(snapshot, rules, classify_all(snapshot, rules))
    cutoff = snapshot.cutoff
    week = view.totals(cutoff - timedelta(days=6), cutoff)
    month = view.totals(cutoff.replace(day=1), cutoff)
    balances, balance_issues = build_balances(snapshot)
    issues = collect_issues(view, cutoff)
    if snapshot.source_mode == "connected":
        logger.info("待核实统计 %s", dict(issue_stats(view, cutoff)))
    for label, totals in (("近 7 日", week), ("本月", month)):
        if totals["coverage"] != "complete":
            p = totals["period"]
            start, end = date.fromisoformat(p["from"]), date.fromisoformat(p["through"])
            gaps = [f"{c.institution}（数据截至 {c.coverage_through.isoformat()}）" if c.coverage_through
                    else f"{c.institution}（还没有可用数据）"
                    for c in snapshot.connections if not c.covers(start, end)]
            who = "：" + "、".join(gaps) + " 没覆盖到期末" if gaps else ""
            issues.append(Issue("coverage", f"{label}（{p['from']} 至 {p['through']}）交易覆盖不完整{who}，合计只含已知部分。",
                                None, False, None))
    issues.extend(balance_issues)
    dashboard = {
        "version": snapshot.version,
        "rulesVersion": snapshot.rules_version,
        "sourceMode": snapshot.source_mode,
        "timezone": "America/Los_Angeles",
        "currency": "USD",
        "cutoff": cutoff.isoformat(),
        "includesPartialToday": snapshot.includes_partial_today,
        "week": week,
        "month": month,
        "year": view.totals(date(cutoff.year, 1, 1), cutoff),   # 本年至今个人净消费（总览卡片用）
        "recentDays": build_recent_days(view, cutoff),
        **balances,
        "connections": [connection_api(c) for c in snapshot.connections],
        "spending": build_spending(view),
        "categoryPeriods": build_category_periods(view),
        "issues": [i.to_api() for i in issues],
        "canAskGpt": snapshot.can_ask_gpt,
    }
    return dashboard, view


def _tx_map(view: LedgerView) -> dict:
    return {t.id: t for t in view.snapshot.transactions}


def collect_issues(view: LedgerView, cutoff: date) -> list[Issue]:
    """当前范围内的待核实项。同一商户（或收款人）同一类问题合并成一条，只影响显示条数，不影响金额。
    末尾追加熟食区潜在提示（每个超市一条）。"""
    txs = _tx_map(view)
    order: list = []  # 每项是单条 Issue，或某个合并组的键
    groups: dict[tuple[str, str], list[tuple[Decision, Issue]]] = {}
    for d in view.decisions:
        if d.issue is None or not _in_scope(d, cutoff):
            continue
        t = txs.get(d.tx_id)
        key = merchant_key((t.merchant or t.counterparty or t.description) if t else None)
        if d.issue.kind in MERGEABLE_ISSUES and key:
            gk = (d.issue.kind, key)
            if gk not in groups:
                groups[gk] = []
                order.append(gk)
            groups[gk].append((d, d.issue))
        else:
            order.append(d.issue)
    out = []
    for item in order:
        if isinstance(item, Issue):
            out.append(item)
        else:
            members = groups[item]
            out.append(members[0][1] if len(members) == 1 else _merged_issue(item[0], members, txs))
    return out + deli_hints(view, cutoff)


def _merged_issue(kind: str, members: list, txs: dict) -> Issue:
    first_d, first = members[0]
    t = txs.get(first_d.tx_id)
    name = (t.merchant or t.counterparty or t.description) if t else first.text.split("：")[0]
    dates = sorted({d.posted_on for d, _ in members if d.posted_on})
    when = (f"{dates[0].month}/{dates[0].day}–{dates[-1].month}/{dates[-1].day}" if len(dates) > 1
            else f"{dates[0].month}/{dates[0].day}" if dates else "日期不明")
    amounts = [i.amount_cents for _, i in members if i.amount_cents is not None]
    total = sum(amounts) if amounts else None
    reason = first.text.split("：", 1)[1] if "：" in first.text else first.text
    if kind == "refund_unmatched":
        reason = "疑似退款，没找到可配对的原支出，暂不计入。"
    text = f"{name}：共 {len(members)} 笔（{when}）" + (f"，合计 {fmt_usd(abs(total))}" if total is not None else "") + f"，{reason}"
    impacts = [i.current_impact_cents for _, i in members if i.current_impact_cents is not None]
    return Issue(kind, text, total, first.included_in_spending, sum(impacts) if impacts else None)


def deli_hints(view: LedgerView, cutoff: date) -> list[Issue]:
    """有熟食区的超市里的小额杂货：可能是熟食，照常计入杂货，每个超市给一条提示。被商户规则改过归类的不提示。"""
    rules, txs = view.rules, _tx_map(view)
    hits: dict[str, list[int]] = {}
    for d in view.decisions:
        if d.kind != "spend" or d.category != "groceries" or not _in_scope(d, cutoff):
            continue
        t = txs.get(d.tx_id)
        if t is None or d.amount_cents > rules.deli_hint_max_cents:
            continue
        name = rules.deli_hint(t.merchant)
        rule = rules.merchant_rule(f"{t.merchant or ''} {t.description or ''}", t.amount_cents)
        confirmed = rules.label_for(t.merchant, t.description)
        if confirmed is not None and confirmed[4] == "user":
            continue                                                 # 本人已确认这家的类别（杂货或熟食），不再提示
        if name and (rule is None or rule.source == "directory"):   # 本人设过规则的不再提示
            hits.setdefault(name, []).append(d.amount_cents)
    limit = fmt_usd(rules.deli_hint_max_cents)
    return [Issue("classification",
                  f"{name}：有 {len(amounts)} 笔 {limit} 以下的消费，可能是熟食区；已按杂货计入。"
                  f"如果是熟食，可以设商户规则“{name}=dining:restaurant@<金额”。",
                  sum(amounts), True, 0) for name, amounts in hits.items()]


def issue_stats(view: LedgerView, cutoff: date) -> Counter:
    """只用于服务器日志：按问题类型、Plaid 细类和渠道计数，不含商户名、金额或姓名。"""
    txs = _tx_map(view)
    stats: Counter = Counter()
    for d in view.decisions:
        if d.issue is None or not _in_scope(d, cutoff):
            continue
        t = txs.get(d.tx_id)
        pfc = next((x[4:] for x in (t.tags if t else ()) if x.startswith("pfc:")), "-")
        direction = "in" if t and t.amount_cents < 0 else "out"
        stats[f"{d.issue.kind}|{pfc}|{t.channel if t else '-'}|{direction}"] += 1
    return stats


def _in_scope(d: Decision, cutoff: date) -> bool:
    """待核实项只列与本期（近 7 日或本月）相关或尚无入账日的记录。"""
    if d.posted_on is None:
        return True
    start = min(cutoff - timedelta(days=6), cutoff.replace(day=1))
    return start <= d.posted_on <= cutoff
