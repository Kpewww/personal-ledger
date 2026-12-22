"""发布前核账：requirements.md 的对账恒等式与余额口径。任何一条失败都不发布新版本。"""
from __future__ import annotations

import calendar
from datetime import date

from ..timeutil import daterange
from .engine import LedgerView


class ReconciliationError(AssertionError):
    pass


def _check(cond: bool, message: str, failures: list[str]):
    if not cond:
        failures.append(message)


def verify(dashboard: dict, view: LedgerView) -> list[str]:
    """返回通过的检查名称；失败时抛 ReconciliationError（列出全部失败项）。"""
    failures: list[str] = []
    passed: list[str] = []
    decisions = view.decisions

    for key in ("week", "month"):
        t = dashboard[key]
        if t["coverage"] == "unavailable":
            continue
        start, end = date.fromisoformat(t["period"]["from"]), date.fromisoformat(t["period"]["through"])
        inside = [d for d in decisions if d.posted_on and start <= d.posted_on <= end]
        spend = sum(d.amount_cents for d in inside if d.kind == "spend")
        refunds = sum(d.amount_cents for d in inside if d.kind == "refund")
        split = sum(d.amount_cents for d in inside if d.kind == "split")
        # 1. 分类净额 = 已纳入日常支出 − 已配对退款（退款为负数）
        _check(t["categoryNetCents"] == spend + refunds, f"{key}: 分类净额 ≠ 支出 + 退款", failures)
        # 3. 分类净额 − Zelle 分摊 = 本人净消费
        _check(t["zelleSplitCents"] == split, f"{key}: Zelle 分摊不一致", failures)
        _check(t["personalNetCents"] == t["categoryNetCents"] - split, f"{key}: 本人净消费 ≠ 分类净额 − 分摊", failures)
        # 待入账不进正文
        _check(all(d.kind != "pending" or d.posted_on is None for d in decisions), "pending 进入了正文", failures)
    passed.append("分类净额 = 支出 − 退款；本人净消费 = 分类净额 − Zelle 分摊（周、月）")

    sp = dashboard["spending"]
    cats = [c["netCents"] for c in sp["categories"]]
    if dashboard["month"]["coverage"] != "unavailable":
        _check(sum(cats) == dashboard["month"]["categoryNetCents"], "分类合计 ≠ 本月分类净额", failures)
        # 2. 正扇区分母 + 净负分类合计 = 全部分类净额
        _check(sp["pieDenominatorCents"] == sum(v for v in cats if v > 0), "饼图分母错误", failures)
        _check(sp["negativeCategoryNetCents"] == sum(v for v in cats if v < 0), "负分类合计错误", failures)
        _check(sp["pieDenominatorCents"] + sp["negativeCategoryNetCents"] == sum(cats), "正扇区 + 负分类 ≠ 分类净额", failures)
        for c in sp["categories"]:
            if c["breakdown"]:
                _check(sum(r["netCents"] for r in c["breakdown"]) == c["netCents"], f"{c['id']} 构成合计不等于类别净额", failures)
        passed.append("正扇区分母 + 负分类 = 分类净额；构成细则合计 = 类别净额")

        series = {s["id"]: s for s in sp["series"]}
        current = series[sp["currentSeriesId"]]["points"]
        if current and current[-1]["cumulativeCents"] is not None:
            _check(current[-1]["cumulativeCents"] == dashboard["month"]["personalNetCents"],
                   "本月曲线最后累计 ≠ 本月净消费", failures)
            passed.append("本月曲线最后累计 = 本月净消费")
        for s in sp["series"]:
            if len(s["sourceMonths"]) == 1 and s["points"] and s["points"][0]["date"]:
                first = date.fromisoformat(s["points"][0]["date"])
                last = date.fromisoformat(s["points"][-1]["date"])
                expected = sum(view.daily_net.get(d, 0) for d in daterange(first, last))
                if s["points"][-1]["cumulativeCents"] is not None:
                    _check(s["points"][-1]["cumulativeCents"] == expected, f"序列 {s['id']} 累计与逐笔不符", failures)

    for key, cp in (dashboard.get("categoryPeriods") or {}).items():
        if cp["coverage"] == "unavailable":
            continue
        start, end = date.fromisoformat(cp["period"]["from"]), date.fromisoformat(cp["period"]["through"])
        inside = [d for d in decisions if d.counts_in_categories and d.posted_on and start <= d.posted_on <= end]
        values = [c["netCents"] for c in cp["categories"]]
        _check(sum(values) == sum(d.amount_cents for d in inside), f"categoryPeriods.{key}: 分类合计与逐笔不符", failures)
        _check(cp["pieDenominatorCents"] == sum(v for v in values if v > 0), f"categoryPeriods.{key}: 饼图分母错误", failures)
        _check(cp["negativeCategoryNetCents"] == sum(v for v in values if v < 0), f"categoryPeriods.{key}: 负分类错误", failures)
        for c in cp["categories"]:
            if c["breakdown"]:
                _check(sum(r["netCents"] for r in c["breakdown"]) == c["netCents"], f"categoryPeriods.{key}.{c['id']} 构成合计错误", failures)
    if "week" in (dashboard.get("categoryPeriods") or {}) and dashboard["week"]["coverage"] != "unavailable":
        _check(sum(c["netCents"] for c in dashboard["categoryPeriods"]["week"]["categories"]) == dashboard["week"]["categoryNetCents"],
               "近 7 日分类汇总 ≠ 近 7 日分类净额", failures)
    if dashboard.get("categoryPeriods"):
        passed.append("近 7 日、本年分类汇总与逐笔一致；近 7 日分类合计 = 近 7 日分类净额")

    sp_series = {x["id"]: x for x in dashboard["spending"]["series"]}
    for ref in dashboard["spending"].get("monthSeries", []):
        one = sp_series.get(ref["seriesId"])
        _check(one is not None, f"monthSeries {ref['month']} 引用的序列不存在", failures)
        if one is None or ref["isReportMonth"]:
            continue
        yy, mm = map(int, ref["month"].split("-"))
        _check(len(one["points"]) == calendar.monthrange(yy, mm)[1], f"{one['id']} 不是完整自然月", failures)
        last = one["points"][-1]["cumulativeCents"]
        if ref["coverage"] == "complete":
            start, end = date(yy, mm, 1), date(yy, mm, calendar.monthrange(yy, mm)[1])
            _check(last == sum(view.daily_net.get(d, 0) for d in daterange(start, end)), f"{one['id']} 月末累计与逐笔不符", failures)
    if dashboard["spending"].get("monthSeries"):
        passed.append("完整自然月序列：长度为该月天数，覆盖完整的月末累计与逐笔一致")

    for day in dashboard["spending"].get("dayItems", []):
        on = date.fromisoformat(day["date"])
        _check(sum(i["amountCents"] for i in day["items"]) == sum(view.by_day_category.get(on, {}).values()),
               f"dayItems {day['date']} 合计 ≠ 当天分类净额", failures)
    if dashboard["spending"].get("dayItems"):
        passed.append("逐日消费明细合计 = 当天分类净额")

    if dashboard["balanceCoverage"] != "unavailable":
        accounts = [a for c in dashboard["connections"] for a in c["accounts"] if a["positionCents"] is not None]
        pos = [a["positionCents"] for a in accounts]
        cards = [a["positionCents"] for a in accounts if a["kind"] == "credit_card"]
        _check(dashboard["assetsCents"] == sum(max(0, p) for p in pos), "资产合计错误", failures)
        _check(dashboard["liabilitiesCents"] == -sum(min(0, p) for p in pos), "负债合计错误", failures)
        _check(dashboard["netWorthCents"] == dashboard["assetsCents"] - dashboard["liabilitiesCents"]
               - (dashboard.get("pendingCardChargesCents") or 0) - (dashboard.get("pendingCashChargesCents") or 0),
               "净资产错误", failures)
        _check(dashboard["outstandingCreditCardCents"] == sum(max(0, -p) for p in cards), "未还信用卡错误", failures)
        _check(dashboard["creditOverpaymentCents"] == sum(max(0, p) for p in cards), "溢缴错误", failures)
        passed.append("净资产 = 资产 − 负债 − 待入账支出；未还信用卡按卡取欠款正值，溢缴单列")

    if failures:
        raise ReconciliationError("核账失败：" + "；".join(failures))
    return passed
