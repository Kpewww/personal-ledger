"""可疑支付提示。只作提醒，不改变任何金额口径；阈值由用户确认，可在 AlertRules 中调整。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median

from ..money import fmt_usd
from ..ledger.engine import LedgerView
from .periods import Period


@dataclass(frozen=True)
class AlertRules:
    large_charge_cents: int = 30_000          # 单笔 ≥ $300
    merchant_multiple: int = 3                # 或 ≥ 该商户平时（中位数）的 3 倍
    merchant_multiple_min_cents: int = 2_000  # 倍数规则只看 ≥ $20 的扣款，避免小额噪声
    merchant_history_min: int = 3             # 倍数规则至少需要 3 笔历史
    duplicate_days: int = 3                   # 同商户同金额 3 天内重复
    duplicate_min_cents: int = 1_000          # 只看 ≥ $10，避免咖啡类日常重复
    new_merchant_cents: int = 10_000          # 首次出现的商户且 ≥ $100
    new_merchant_lookback_days: int = 60      # 判断“首次出现”需要此前 60 天覆盖完整
    price_change_ratio: float = 0.05          # 固定周期扣款变化 ≥ 5%
    spike_ratio: float = 1.5                  # 类别比平时高 50% 以上
    spike_min_delta_cents: int = 5_000        # 且至少多 $50


ALERT_LABELS = {
    "large_charge": "大额支付", "duplicate_charge": "疑似重复扣款", "new_merchant_large": "新商户大额",
    "subscription_price_change": "固定扣款金额变化", "refund_unmatched": "退款没配上", "category_spike": "某类花得比平时多",
}


def merchant_key(name: str | None) -> str:
    return " ".join((name or "").lower().split())


@dataclass
class _Charge:
    tx_id: str
    on: date
    cents: int
    merchant: str | None
    key: str


def _charges(view: LedgerView) -> list[_Charge]:
    tx = {t.id: t for t in view.snapshot.transactions}
    out = []
    for d in view.decisions:
        if d.kind != "spend" or d.posted_on is None or d.posted_on > view.snapshot.cutoff:
            continue
        t = tx.get(d.tx_id)
        name = (t.merchant or t.counterparty) if t else None
        out.append(_Charge(d.tx_id, d.posted_on, d.amount_cents, name, merchant_key(name)))
    out.sort(key=lambda c: (c.on, c.tx_id))
    return out


def _alert(id_, kind, severity, text, cents=None, on=None, merchant=None) -> dict:
    return {"id": id_, "kind": kind, "severity": severity, "text": text, "amountCents": cents,
            "postedOn": on.isoformat() if on else None, "merchant": merchant}


def _md(on: date) -> str:
    return f"{on.month} 月 {on.day} 日"


def build_alerts(view: LedgerView, period: Period, rules: AlertRules | None = None) -> list[dict]:
    rules = rules or AlertRules()
    charges = _charges(view)
    inside = [c for c in charges if period.start <= c.on <= period.end]
    history: dict[str, list[_Charge]] = defaultdict(list)
    for c in charges:
        if c.on < period.start and c.key:
            history[c.key].append(c)
    alerts: list[dict] = []
    flagged: set[str] = set()

    # 1. 大额：绝对阈值，或远高于该商户平时
    for c in inside:
        name = c.merchant or "未知商户"
        past = [h.cents for h in history.get(c.key, []) if h.cents > 0]
        if c.cents >= rules.large_charge_cents:
            why = f"超过 {fmt_usd(rules.large_charge_cents)}"
        elif (len(past) >= rules.merchant_history_min and c.cents >= rules.merchant_multiple_min_cents
              and c.cents >= rules.merchant_multiple * median(past)):
            why = f"约为该商户平时 {fmt_usd(round(median(past)))} 的 {c.cents / median(past):.1f} 倍"
        else:
            continue
        flagged.add(c.tx_id)
        alerts.append(_alert(f"large_charge-{c.tx_id}", "large_charge", "warn",
                             f"{_md(c.on)} {name} 单笔 {fmt_usd(c.cents)}，{why}。", c.cents, c.on, c.merchant))

    # 2. 疑似重复扣款：同商户、同金额、相隔不超过 N 天，至少一笔在本期
    seen_pairs: set[tuple[str, str]] = set()
    for i, a in enumerate(charges):
        if not a.key or a.cents < rules.duplicate_min_cents:
            continue
        for b in charges[i + 1:]:
            if (b.on - a.on).days > rules.duplicate_days:
                break
            if b.key == a.key and b.cents == a.cents and (period.start <= a.on <= period.end or period.start <= b.on <= period.end):
                if (a.tx_id, b.tx_id) in seen_pairs:
                    continue
                seen_pairs.add((a.tx_id, b.tx_id))
                flagged.add(b.tx_id)
                when = _md(a.on) if a.on == b.on else f"{_md(a.on)}和{_md(b.on)}"
                alerts.append(_alert(f"duplicate_charge-{b.tx_id}", "duplicate_charge", "warn",
                                     f"{a.merchant or '未知商户'} 在{when}各扣 {fmt_usd(a.cents)}，可能是重复扣款。",
                                     b.cents, b.on, b.merchant))

    # 3. 首次出现的商户且金额较大（此前覆盖完整才能说“首次”）
    lookback = view.coverage(period.start - timedelta(days=rules.new_merchant_lookback_days), period.start - timedelta(days=1))
    if lookback == "complete":
        first_in_period: dict[str, _Charge] = {}
        for c in inside:
            if c.key and c.key not in history and c.key not in first_in_period:
                first_in_period[c.key] = c
        for c in first_in_period.values():
            if c.cents >= rules.new_merchant_cents and c.tx_id not in flagged:
                flagged.add(c.tx_id)
                alerts.append(_alert(f"new_merchant_large-{c.tx_id}", "new_merchant_large", "info",
                                     f"{_md(c.on)} 首次在 {c.merchant} 消费 {fmt_usd(c.cents)}，请确认是本人。",
                                     c.cents, c.on, c.merchant))

    # 4. 固定周期扣款金额变化（同商户此前至少两笔、间隔约一个月且金额相同）
    for c in inside:
        past = history.get(c.key, [])
        if len(past) < 2 or c.tx_id in flagged:
            continue
        last, prev = past[-1], past[-2]
        monthly = 25 <= (last.on - prev.on).days <= 35 and 25 <= (c.on - last.on).days <= 35
        if monthly and last.cents == prev.cents and last.cents > 0 and abs(c.cents - last.cents) >= rules.price_change_ratio * last.cents:
            direction = "上涨" if c.cents > last.cents else "下降"
            flagged.add(c.tx_id)
            alerts.append(_alert(f"subscription_price_change-{c.tx_id}", "subscription_price_change", "info",
                                 f"{_md(c.on)} {c.merchant} 扣了 {fmt_usd(c.cents)}，之前每月都是 {fmt_usd(last.cents)}，金额{direction}了。",
                                 c.cents, c.on, c.merchant))

    # 5. 退款没有配上原支出（复用逐笔判定的待核实项）
    for d in view.decisions:
        if d.issue is not None and d.issue.kind == "refund_unmatched" and d.posted_on and period.start <= d.posted_on <= period.end:
            alerts.append(_alert(f"refund_unmatched-{d.tx_id}", "refund_unmatched", "info", d.issue.text,
                                 d.issue.amount_cents, d.posted_on, None))

    # 6. 类别明显高于平时：与此前同长度、覆盖完整的期间平均比较
    length = (period.end - period.start).days + 1
    windows = []
    for k in range(1, (3 if period.kind == "monthly" else 8) + 1):
        if period.kind == "monthly":
            end = period.start - timedelta(days=1)
            for _ in range(k - 1):
                end = end.replace(day=1) - timedelta(days=1)
            start = end.replace(day=1)
        else:
            start, end = period.start - timedelta(days=length * k), period.end - timedelta(days=length * k)
        if view.coverage(start, end) == "complete":
            windows.append((start, end))
    if len(windows) >= 2 and view.coverage(period.start, period.end) == "complete":
        now = {c["id"]: c for c in view.categories(period.start, period.end)}
        # 已单独提示的扣款不再重复算进类别异常（例如一笔大额已经解释了这类的增长）
        explained: dict[str, int] = defaultdict(int)
        for d in view.decisions:
            if d.tx_id in flagged and d.category:
                explained[d.category] += d.amount_cents
        for cat_id, row in now.items():
            base = sum(next((c["netCents"] for c in view.categories(s, e) if c["id"] == cat_id), 0) for s, e in windows) / len(windows)
            rest = row["netCents"] - explained[cat_id]
            if base > 0 and rest >= rules.spike_ratio * base and rest - base >= rules.spike_min_delta_cents:
                pct = round((row["netCents"] / base - 1) * 100)
                this, unit = ("这个月", "每月") if period.kind == "monthly" else ("这周", "每周")
                alerts.append(_alert(f"category_spike-{cat_id}", "category_spike", "info",
                                     f"{row['label']}{this}花了 {fmt_usd(row['netCents'])}，平时{unit}大约 {fmt_usd(round(base))}，高了 {pct}%。",
                                     row["netCents"], None, None))

    order = {"warn": 0, "info": 1}
    alerts.sort(key=lambda a: (order[a["severity"]], -(abs(a["amountCents"] or 0)), a["id"]))
    return alerts
