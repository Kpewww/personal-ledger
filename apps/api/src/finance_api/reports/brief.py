"""简报：固定槽位 + 账本事实，管家当面口头汇报的口吻。

数字永远来自账本：事实表里每个值都已由服务端格式化；文稿（无论规则还是模型写的）只能用 {{名字}} 引用。
模型稿里出现任何阿拉伯数字、中文写的金额或百分比、货币符号、“本期/这期”之类说不清时间的词，
或未知占位符，整稿作废，改用规则稿。
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta

from ..money import fmt_usd
from ..ledger.engine import LedgerView
from ..timeutil import add_months, days_in_month
from .alerts import ALERT_LABELS, merchant_key
from .periods import Period, is_full_month

SLOTS = ("spending", "categories", "subscriptions", "watch", "closing")
SLOT_HEADINGS = {"spending": "先说花了多少", "categories": "钱去哪儿了", "subscriptions": "订阅这边",
                 "watch": "有几笔请您过目", "closing": "最后"}
PLACEHOLDER = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")
FORBIDDEN = re.compile(
    r"[0-9０-９$＄%％]"                                       # 阿拉伯数字与符号
    r"|[零〇一二两三四五六七八九十百千万亿]+\s*[多来余]?\s*(?:美元|美金|块|元|刀|分钱)"  # 中文写的金额
    r"|百分之"                                                # 中文写的百分比
    r"|[本这上下每该同]一?期"                                   # “本期/这期/上期”听不出是哪段时间
)
LIMITS = {"lede": 160, "heading": 16, "body": 320}
DEFAULT_ADDRESS = "先生"


class BriefInvalid(ValueError):
    pass


def _md(d) -> str:
    return f"{d.month} 月 {d.day} 日"


WEEKDAYS = "一二三四五六日"


def _mdw(d) -> str:
    """带星期的日期：2 月 6 日（周五）。"""
    return f"{d.month} 月 {d.day} 日（周{WEEKDAYS[d.weekday()]}）"


def report_title(period: Period, generated_on=None) -> str:
    """正式标题，由服务端确定：汇总的日期范围（带星期）+ 生成日期。
    周报“11 月 12 日（周四）到 18 日（周三）账目 · 11 月 19 日生成”；整月“2026 年 10 月账目 · 11 月 1 日生成”；
    本月至今“11 月 1 日（周日）到 18 日（周三）账目（本月至今） · 11 月 19 日生成”。"""
    s, e = period.start, period.end
    if period.kind == "monthly" and is_full_month(s, e):
        head = f"{s.year} 年 {s.month} 月账目"
    else:
        end_day = f"{e.day} 日（周{WEEKDAYS[e.weekday()]}）"
        if s.year != e.year:
            head = f"{s.year} 年 {_mdw(s)}到 {e.year} 年 {_mdw(e)}账目"
        elif s.month != e.month:
            head = f"{_mdw(s)}到 {_mdw(e)}账目"
        else:
            head = f"{_mdw(s)}到 {end_day}账目"
        if period.kind == "monthly":
            head += "（本月至今）"
    if generated_on is not None:
        head += f" · {generated_on.month} 月 {generated_on.day} 日生成"
    return head


def period_label(period: Period) -> str:
    """说得出是哪段时间：周报“11 月 7 日到 13 日这周”，月报“2026 年 10 月”，本月至今“11 月 1 日到 18 日”。"""
    if period.kind == "monthly" and is_full_month(period.start, period.end):
        return f"{period.start.year} 年 {period.start.month} 月"
    if period.kind == "monthly":
        return f"{_md(period.start)}到 {period.end.day} 日"
    if period.start.year != period.end.year:
        return f"{period.start.year} 年 {_md(period.start)}到 {period.end.year} 年 {_md(period.end)}这周"
    if period.start.month != period.end.month:
        return f"{_md(period.start)}到 {_md(period.end)}这周"
    return f"{_md(period.start)}到 {period.end.day} 日这周"


def time_words(period: Period) -> dict:
    weekly = period.kind == "weekly"
    return {"this": "这周" if weekly else "这个月", "last": "上周" if weekly else "上个月",
            "next": "下周" if weekly else "下个月"}


def previous_period(period: Period) -> Period:
    if period.kind == "weekly":
        return Period("weekly", period.start - timedelta(days=7), period.end - timedelta(days=7))
    y, m = add_months(period.start.year, period.start.month, -1)
    return Period("monthly", period.start.replace(year=y, month=m, day=1),
                  period.start.replace(year=y, month=m, day=days_in_month(y, m)))


def _pct(part: int, whole: int) -> str:
    return f"{round(part * 100 / whole)}%" if whole else "—"


def build_facts(view: LedgerView, dashboard: dict, subscriptions: dict, period: Period, alerts: list[dict],
                previous: dict | None, send_merchants: bool = True, address: str = DEFAULT_ADDRESS,
                generated_on=None) -> dict:
    """返回 {"values": {名字: 展示文本}, "context": {...供模型理解的非数字说明}}。"""
    totals = dashboard["week" if period.kind == "weekly" else "month"]
    words = time_words(period)
    v: dict[str, str] = {"period": period_label(period)}
    ctx: dict = {"kind": "周报" if period.kind == "weekly" else "月报", "coverage": totals["coverage"],
                 "address": address, "时间说法": words}
    tx = {t.id: t for t in view.snapshot.transactions}

    def name_of(tx_id: str) -> str | None:
        t = tx.get(tx_id)
        return (t.merchant or t.counterparty) if t else None

    net = totals["personalNetCents"]
    if net is not None:
        v["net"] = fmt_usd(net)
        v["category_net"] = fmt_usd(totals["categoryNetCents"])
        if totals["zelleSplitCents"]:
            v["zelle_split"] = fmt_usd(totals["zelleSplitCents"])
    if net is not None and previous and previous.get("personalNetCents") is not None:
        prev = previous["personalNetCents"]
        v["prev_net"] = fmt_usd(prev)
        diff = net - prev
        ctx["change"] = "持平" if diff == 0 else (f"比{words['last']}多" if diff > 0 else f"比{words['last']}少")
        if diff:
            v["change_amount"] = fmt_usd(abs(diff))
            if prev > 0:
                v["change_pct"] = _pct(abs(diff), prev)

    cats = [c for c in view.categories(period.start, period.end) if c["netCents"] > 0]
    positive = sum(c["netCents"] for c in cats)
    prev_cats: dict[str, int] = {}
    if previous is not None:
        prev = previous_period(period)
        prev_cats = {c["id"]: c["netCents"] for c in view.categories(prev.start, prev.end)}
    ctx["categories"] = []
    for i, c in enumerate(cats[:3], start=1):
        v[f"cat_{i}"] = c["label"]
        v[f"cat_{i}_amount"] = fmt_usd(c["netCents"])
        v[f"cat_{i}_share"] = _pct(c["netCents"], positive)
        if previous is not None:
            v[f"cat_{i}_prev_amount"] = fmt_usd(prev_cats.get(c["id"], 0))
        ctx["categories"].append(f"cat_{i}")

    # 单笔最大的一笔（口头汇报最常被问到）
    spends = [d for d in view.decisions if d.kind == "spend" and d.posted_on and period.start <= d.posted_on <= period.end]
    if spends:
        big = max(spends, key=lambda d: (d.amount_cents, d.posted_on))
        v["big_amount"] = fmt_usd(big.amount_cents)
        v["big_date"] = _mdw(big.posted_on)
        if send_merchants and name_of(big.tx_id):
            v["big_merchant"] = name_of(big.tx_id)
        v["tx_count"] = f"{len(spends)} 笔"

    monthly = [s for s in subscriptions.get("monthly", []) if s.get("amountCents") is not None]
    if monthly:
        v["subs_count"] = f"{len(monthly)} 项"
        v["subs_monthly_total"] = fmt_usd(sum(s["amountCents"] for s in monthly))
    if subscriptions.get("needsReview"):
        v["subs_review_count"] = f"{len(subscriptions['needsReview'])} 项"

    if alerts:
        v["alert_count"] = f"{len(alerts)} 笔"
        top = alerts[0]
        ctx["alerts"] = [ALERT_LABELS[a["kind"]] for a in alerts]
        ctx["最要紧的一条"] = ALERT_LABELS[top["kind"]]
        if top.get("amountCents") is not None:
            v["alert_top_amount"] = fmt_usd(abs(top["amountCents"]))
        if send_merchants and top.get("merchant"):
            v["alert_top_merchant"] = top["merchant"]

    if send_merchants:
        by_merchant: dict[str, int] = defaultdict(int)
        names: dict[str, str] = {}
        for d in view.decisions:
            if d.counts_in_categories and d.posted_on and period.start <= d.posted_on <= period.end:
                name = name_of(d.tx_id)
                if name:
                    by_merchant[merchant_key(name)] += d.amount_cents
                    names.setdefault(merchant_key(name), name)
        top_m = sorted((k for k in by_merchant if by_merchant[k] > 0), key=lambda k: (-by_merchant[k], k))[:3]
        ctx["merchants"] = []
        for i, k in enumerate(top_m, start=1):
            v[f"merchant_{i}"] = names[k]
            v[f"merchant_{i}_amount"] = fmt_usd(by_merchant[k])
            ctx["merchants"].append(f"merchant_{i}")
    return {"title": report_title(period, generated_on), "values": v, "context": ctx}


def _fill(text: str, values: dict[str, str]) -> str:
    def sub(m):
        name = m.group(1)
        if name not in values:
            raise BriefInvalid(f"未知占位符 {name}")
        return values[name]
    return PLACEHOLDER.sub(sub, text)


def render(draft: dict, facts: dict, *, strict: bool) -> dict:
    """校验并填入数字。strict=True（模型稿）时禁止文稿自带数字、符号和“本期”之类的说法。"""
    values = facts["values"]

    def clean(text, limit, field):
        if not isinstance(text, str) or not text.strip():
            raise BriefInvalid(f"{field} 为空")
        text = text.strip()
        if strict:
            found = FORBIDDEN.search(PLACEHOLDER.sub("", text))
            if found:
                raise BriefInvalid(f"{field} 自带数字或不清楚的时间说法（{found.group(0)}）")
        out = _fill(text, values)
        if len(out) > limit:
            raise BriefInvalid(f"{field} 过长")
        return out

    if not isinstance(draft, dict):
        raise BriefInvalid("文稿不是对象")
    sections = draft.get("sections")
    if not isinstance(sections, list) or not sections:
        raise BriefInvalid("缺少段落")
    seen, rows = set(), []
    for s in sections:
        if not isinstance(s, dict) or s.get("slot") not in SLOTS or s["slot"] in seen:
            raise BriefInvalid("段落槽位无效或重复")
        seen.add(s["slot"])
        rows.append({"slot": s["slot"], "heading": clean(s.get("heading"), LIMITS["heading"], "heading"),
                     "body": clean(s.get("body"), LIMITS["body"], "body")})
    if "spending" not in seen:
        raise BriefInvalid("缺少“花了多少”段落")
    if "alert_count" in values and "watch" not in seen:
        raise BriefInvalid("有提示却没有“请您过目”段落")
    rows.sort(key=lambda r: SLOTS.index(r["slot"]))
    # 标题由服务端按日期范围确定（正式、带星期），模型或规则稿里的 title 一律忽略
    return {"title": facts["title"], "lede": clean(draft.get("lede"), LIMITS["lede"], "lede"), "sections": rows}


def rules_draft(facts: dict) -> dict:
    """规则稿：同一套槽位与占位符，管家口吻，零成本、总是可用。"""
    v, ctx = facts["values"], facts["context"]
    w, who = ctx["时间说法"], ctx.get("address", DEFAULT_ADDRESS)
    sections = []
    if "net" in v:
        if "change_amount" in v:
            lede = f"{who}，{w['this']}一共花了 {{{{net}}}}，{ctx['change']} {{{{change_amount}}}}。"
        elif ctx.get("change") == "持平":
            lede = f"{who}，{w['this']}一共花了 {{{{net}}}}，和{w['last']}一样。"
        else:
            lede = f"{who}，{w['this']}一共花了 {{{{net}}}}。"
        if "zelle_split" in v:
            body = "各类加起来是 {{category_net}}，朋友转回来的分摊 {{zelle_split}} 已经扣掉，您自己实际承担 {{net}}。"
        else:
            body = f"{w['this']}没有朋友转回来的分摊，{{{{net}}}} 就是您自己承担的部分。"
        if ctx["coverage"] == "partial":
            body += "有几天银行的数据还没到，这个数只算了已经到的部分。"
        sections.append({"slot": "spending", "heading": SLOT_HEADINGS["spending"], "body": body})
    else:
        lede = f"{who}，{w['this']}银行的数据还没到齐，总数我暂时算不出来。"
        sections.append({"slot": "spending", "heading": SLOT_HEADINGS["spending"],
                         "body": "这段时间没有可用的交易数据，金额先空着，不按零算。"})
    cats = ctx.get("categories", [])
    if cats:
        if len(cats) == 1:
            body = "钱全花在{{cat_1}}上了"
        else:
            body = "大头在{{cat_1}}，{{cat_1_amount}}，占了 {{cat_1_share}}"
        if "cat_1_prev_amount" in v:
            body += f"（{w['last']}这一类是 {{{{cat_1_prev_amount}}}}）"
        if len(cats) > 1:
            body += "；其次是" + "、".join(f"{{{{{c}}}}} {{{{{c}_amount}}}}" for c in cats[1:])
        body += "。"
        if "big_merchant" in v:
            body += "单笔最大的是 {{big_date}}在{{big_merchant}}的 {{big_amount}}。"
        elif "big_amount" in v:
            body += "单笔最大的是 {{big_date}} 的 {{big_amount}}。"
        sections.append({"slot": "categories", "heading": SLOT_HEADINGS["categories"], "body": body})
    if "subs_count" in v:
        body = "月付订阅还是 {{subs_count}}，每月 {{subs_monthly_total}}。"
        if "subs_review_count" in v:
            body += "另有 {{subs_review_count}}状态我还没核实清楚。"
        sections.append({"slot": "subscriptions", "heading": SLOT_HEADINGS["subscriptions"], "body": body})
    if "alert_count" in v:
        sections.append({"slot": "watch", "heading": SLOT_HEADINGS["watch"],
                         "body": "另外有 {{alert_count}}我觉得您最好亲自看一眼，都列在下面了，确认是您本人的就好。"})
    sections.append({"slot": "closing", "heading": SLOT_HEADINGS["closing"],
                     "body": f"就这些，{who}。{w['next']}我再来跟您汇报。"})
    return {"lede": lede, "sections": sections}
