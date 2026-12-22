"""逐笔判定：每笔交易得到一个可追溯的 Decision（类别、计入方式、依据）。

判定类型
- spend：已入账、本人承担的日常支出，计入分类与净消费
- refund：已配对退款，在退款入账日冲减原支出类别（可跨月，可使类别为负）
- split：他人转给本人的已入账 Zelle，只在总消费和累计曲线上抵扣
- ignored：互转、信用卡还款、内部划拨、收入等不属于消费的流水（无需提示）
- excluded：按口径排除但需要在待核实/特殊项里列明（学费、购车、超大额）
- pending：待入账，单列，不进正文
- superseded：已由对应的已入账记录或明确重复标记取代
- review：归属、渠道、类别或日期不清，列为待核实，不计入
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from ..money import fmt_usd
from .model import Snapshot, Transaction
from .rules import CATEGORY_LABELS, Rules, breakdown_label, is_amazon, is_dessert_merchant, merchant_key

CATEGORY_IDS = frozenset(k for k in CATEGORY_LABELS if k != "confirmed_uncategorized")
INCOME_REASON = "收入或其他流入，不在消费统计范围"  # 月度趋势的“本月收入”按这个理由挑出流入


@dataclass(frozen=True)
class Issue:
    kind: str
    text: str
    amount_cents: int | None
    included_in_spending: bool
    current_impact_cents: int | None
    occurred_on: str | None = None   # 待入账：消费发生的日期（来源给出时）
    occurred_at: str | None = None   # 待入账：消费发生的时间点（来源给出时，带时区）

    def to_api(self) -> dict:
        out = {
            "kind": self.kind,
            "text": self.text,
            "amountCents": self.amount_cents,
            "includedInSpending": self.included_in_spending,
            "currentImpactCents": self.current_impact_cents,
        }
        if self.occurred_on:
            out["occurredOn"] = self.occurred_on
        if self.occurred_at:
            out["occurredAt"] = self.occurred_at
        return out


@dataclass(frozen=True)
class Decision:
    tx_id: str
    kind: str
    reason: str
    posted_on: date | None = None
    category: str | None = None
    breakdown: str | None = None
    amount_cents: int = 0  # spend/refund：支出方向（退款为负）；split：正数抵扣额
    issue: Issue | None = None
    # 按订单邮件拆到多个类别时的明细：((类别, 构成标签, 金额, 说明), …)，金额之和等于 amount_cents
    splits: tuple = ()

    def parts(self) -> list[tuple]:
        """(类别, 构成标签, 金额, 说明)。没有拆分时就是整笔一项。"""
        return list(self.splits) if self.splits else [(self.category, self.breakdown, self.amount_cents, None)]

    @property
    def counts_in_categories(self) -> bool:
        return self.kind in ("spend", "refund")


def classify_all(snapshot: Snapshot, rules: Rules) -> list[Decision]:
    txs = snapshot.transactions
    by_id = {t.id: t for t in txs}
    superseding = {t.pending_transaction_id: t.id for t in txs if t.status == "posted" and t.pending_transaction_id}
    liability_accounts = {a.id for a in snapshot.accounts.values() if a.kind == "other_liability"}
    decisions: dict[str, Decision] = {}
    if rules.merchant_rules or rules.multi_use_merchants:  # 商户规则优先于来源给的类别
        txs = tuple(_apply_merchant_rule(t, rules) for t in txs)
        by_id = {t.id: t for t in txs}
    txs = _pair_refunds(txs, rules)
    by_id = {t.id: t for t in txs}
    # 先判定非退款，再判定退款（退款需要知道原支出的判定结果）
    ordered = [t for t in txs if not _is_refund_candidate(t)] + [t for t in txs if _is_refund_candidate(t)]
    for t in ordered:
        if t.account_id in liability_accounts:
            # 贷款等负债账户自身的流水（还款入账、利息、放款）由余额体现，不进消费也不进待核实
            decisions[t.id] = Decision(t.id, "ignored", "贷款账户流水只通过余额体现", posted_on=t.posted_on)
            continue
        decisions[t.id] = _classify(t, rules, superseding, by_id, decisions)
    if rules.evidence:
        for tx_id, ev in match_evidence(txs, decisions, rules).items():
            decisions[tx_id] = _split_by_evidence(by_id[tx_id], decisions[tx_id], ev, rules)
    return [decisions[t.id] for t in txs]


EVIDENCE_WINDOW = (-10, 3)   # 订单日相对银行入账日的天数窗口


def _family(text: str | None) -> str:
    """商户“家族”：只取规范化名的第一个词，例如 Amazon Mktpl / AMZN → amazon（AMZN 视为 amazon）。"""
    key = merchant_key(text)
    first = key.split(" ")[0] if key else ""
    return {"amzn": "amazon", "amazon.com": "amazon", "wholefds": "whole", "wfm": "whole"}.get(first, first)


def match_evidence(txs, decisions: dict, rules: Rules) -> dict:
    """订单邮件 ↔ 银行流水：同商户家族、金额完全相同、订单日在入账日前 10 天到后 3 天内。
    两边都必须唯一，否则不匹配（同额多笔、拆单等留给以后人工处理）。"""
    cands: dict[str, list] = {}
    for t in txs:
        d = decisions.get(t.id)
        if d is None or t.amount_cents <= 0 or t.posted_on is None:
            continue
        if not (d.kind == "spend" or (d.kind == "review" and d.issue is not None and d.issue.kind == "classification")):
            continue
        fam = _family(t.merchant or t.description)
        for ev in rules.evidence:
            if ev.total_cents != t.amount_cents or not ev.items or _family(ev.merchant) != fam or not fam:
                continue
            if ev.order_date is not None:
                delta = (ev.order_date - t.posted_on).days
                if not EVIDENCE_WINDOW[0] <= delta <= EVIDENCE_WINDOW[1]:
                    continue
            cands.setdefault(t.id, []).append(ev)
    used: dict[str, list[str]] = {}
    for tx_id, evs in cands.items():
        for ev in evs:
            used.setdefault(ev.message_id, []).append(tx_id)
    return {tx_id: evs[0] for tx_id, evs in cands.items()
            if len(evs) == 1 and len(used[evs[0].message_id]) == 1}


def _split_by_evidence(t: Transaction, d: Decision, ev, rules: Rules) -> Decision:
    """按邮件里各商品的金额比例，把银行这笔拆到各类别；合计不变（税和运费按比例分摊）。
    把握不够的商品留在原类别；原来没有类别时，有不确定商品就不拆。"""
    base = d.category if d.kind == "spend" else None
    groups: dict[str, list] = {}
    for item in ev.items:
        cat = item.get("category") if item.get("confidence", 0) >= rules.label_min_confidence else None
        cat = cat if cat in CATEGORY_IDS else None
        cat = cat or base
        if cat is None:
            return d
        groups.setdefault(cat, []).append(item)
    weights = {cat: sum(max(0, int(i.get("amountCents") or 0)) for i in items) for cat, items in groups.items()}
    total_w = sum(weights.values())
    if total_w <= 0:
        return d
    order = sorted(weights, key=lambda c: -weights[c])
    alloc = {c: t.amount_cents * weights[c] // total_w for c in order}
    alloc[order[0]] += t.amount_cents - sum(alloc.values())   # 取整余数给占比最大的类别
    parts = []
    for cat in order:
        names = "、".join(str(i.get("name", ""))[:20] for i in groups[cat][:3])
        more = f"等 {len(groups[cat])} 件" if len(groups[cat]) > 3 else ""
        breakdown = breakdown_label(cat, t.merchant, t.dining_channel, t.purchase_channel)
        parts.append((cat, breakdown, alloc[cat], names + more))
    if len(parts) == 1 and parts[0][0] == base:
        return replace(d, reason=d.reason + "（订单邮件已核对）")
    main = parts[0]
    desc = "；".join(f"{rules.category_label(c)} {fmt_usd(a)}" for c, _, a, _ in parts)
    return Decision(t.id, "spend", f"按订单邮件拆分：{desc}", posted_on=t.posted_on, category=main[0],
                    breakdown=main[1], amount_cents=t.amount_cents, splits=tuple(parts))


def _apply_merchant_rule(t: Transaction, rules: Rules) -> Transaction:
    if t.amount_cents <= 0:
        return t
    text = f"{t.merchant or ''} {t.description or ''}"
    multi = rules.multi_use(text)
    if multi:
        t = replace(t, tags=(*t.tags, f"multi_use:{multi}"))
    rule = rules.merchant_rule(text, t.amount_cents)
    if rule is None:
        return t
    return replace(t, category=rule.category, dining_channel=rule.dining_channel or t.dining_channel,
                   tags=(*t.tags, "merchant_rule", f"rule:{rule.source}:{rule.keyword}"),
                   nature=None if t.nature in (None, "daily") else t.nature)


def multi_use_of(t: Transaction) -> str | None:
    return next((x.split(":", 1)[1] for x in t.tags if x.startswith("multi_use:")), None)


def _rule_reason(t: Transaction, rules: Rules, category: str) -> str | None:
    """商户规则或多用途商户的说明，写进明细的“为什么这样归类”。"""
    rule = next((x.split(":", 2) for x in t.tags if x.startswith("rule:")), None)
    label = rules.category_label(category)
    why = None
    if rule is not None:
        _, source, keyword = rule
        why = (f"常见商户名单：{keyword} → {label}" if source == "directory" else f"本人设定的商户规则：{keyword} → {label}")
    multi = multi_use_of(t)
    if multi:
        how = why or f"按银行给的类别归为{label}"
        why = f"多用途商户 {multi}（同一家可能是饮料零食、加油或日用品）：{how}；有订单收据时按收据逐项拆分"
    return why


AUTO_REFUND_TAG = "auto_refund_match"


def _auto_refund_eligible(t: Transaction, rules: Rules) -> bool:
    return (t.amount_cents < 0 and t.refund_of is None and t.status == "posted" and t.posted_on is not None
            and (t.channel or "") not in rules.transfer_channels
            and t.nature not in ("income", "benefit_credit", "tax", *rules.ignored_natures)
            and (t.channel == "card" or bool(t.category))   # 只处理原本会被当成“未配对退款”的消费类流入
            and bool(merchant_key(t.merchant)))


def _pair_refunds(txs: tuple, rules: Rules) -> tuple:
    """来源没给 refundOf 时（Plaid 从不提供），把流入自动配对到同账户、同商户、此前 N 天内金额不小于它的支出。

    优先金额完全相等的；否则选日期最近的（部分退款）。每笔支出的可冲减额度只能用一次，不会被重复冲减。
    配对后仍要求原支出被判为 spend 才按原类别冲减，否则照旧列为未配对退款。
    """
    refunds = sorted((t for t in txs if _auto_refund_eligible(t, rules)), key=lambda t: (t.posted_on, t.id))
    if not refunds:
        return txs
    spends: dict[tuple[str, str], list[Transaction]] = {}
    for t in txs:
        if t.amount_cents > 0 and t.status == "posted" and t.posted_on is not None and merchant_key(t.merchant):
            spends.setdefault((t.account_id, merchant_key(t.merchant)), []).append(t)
    left = {t.id: t.amount_cents for group in spends.values() for t in group}
    for t in txs:   # 来源已明确配对的退款先占用额度
        if t.amount_cents < 0 and t.refund_of in left:
            left[t.refund_of] += t.amount_cents
    paired: dict[str, str] = {}
    for r in refunds:
        need = -r.amount_cents
        window_start = r.posted_on - timedelta(days=rules.refund_match_days)
        pool = [s for s in spends.get((r.account_id, merchant_key(r.merchant)), [])
                if window_start <= s.posted_on <= r.posted_on and left[s.id] >= need]
        if not pool:
            continue
        exact = [s for s in pool if s.amount_cents == need]
        pick = max(exact or pool, key=lambda s: (s.posted_on, s.id))
        left[pick.id] -= need
        paired[r.id] = pick.id
    if not paired:
        return txs
    return tuple(replace(t, refund_of=paired[t.id], tags=(*t.tags, AUTO_REFUND_TAG)) if t.id in paired else t
                 for t in txs)


def _is_refund_candidate(t: Transaction) -> bool:
    return t.amount_cents < 0 and t.refund_of is not None


def _classify(t: Transaction, rules: Rules, superseding: dict, by_id: dict, done: dict) -> Decision:
    if t.duplicate_of:
        if t.duplicate_of not in by_id:
            return _review(t, "classification", f"{t.label}：标记的重复对象不存在，待核实。")
        return Decision(t.id, "superseded", f"明确标记为 {t.duplicate_of} 的重复记录，同一笔只记一次")
    if t.status == "pending":
        if t.id in superseding:
            return Decision(t.id, "superseded", f"已由入账记录 {superseding[t.id]} 取代")
        issue = Issue("pending", f"{t.label}，尚无已入账记录。", t.amount_cents, False, 0,
                      t.occurred_on.isoformat() if t.occurred_on else None, t.occurred_at)
        return Decision(t.id, "pending", "待入账，正文不计", category=t.category, amount_cents=t.amount_cents, issue=issue)
    if t.currency != "USD":
        return _review(t, "classification", f"{t.label}：{t.currency} 交易缺少美元换算依据，待核实。", amount=None)
    if t.posted_on is None:
        return _review(t, "coverage", f"{t.label}：缺少可确定的入账日，单列。")
    if t.nature in rules.ignored_natures:
        return Decision(t.id, "ignored", f"{t.nature} 不属于消费", posted_on=t.posted_on)
    if t.nature == "tax":
        return Decision(t.id, "ignored", "预扣或缴纳的税款，不属于日常消费", posted_on=t.posted_on)
    if t.nature == "benefit_credit" and t.amount_cents < 0 and t.category:
        return Decision(
            t.id, "refund", f"信用卡权益报销额度，按{rules.category_label(t.category)}冲减",
            posted_on=t.posted_on, category=t.category,
            breakdown=breakdown_label(t.category, t.merchant, t.dining_channel, t.purchase_channel),
            amount_cents=t.amount_cents,
        )
    if t.ownership == "partner":
        return Decision(t.id, "ignored", "家人自己承担的款项，不计入本人", posted_on=t.posted_on)
    if t.ownership == "unknown":
        return _review(t, "ownership", f"{t.label}：责任归属不明，待核实。")

    party = (t.counterparty or "").strip()
    is_transfer = (t.channel or "") in rules.transfer_channels

    if t.amount_cents < 0:  # 流入
        if t.refund_of is not None and AUTO_REFUND_TAG in t.tags and getattr(done.get(t.refund_of), "kind", None) != "spend":
            t = replace(t, refund_of=None)   # 自动配到的支出没计入消费：按普通流入处理，不当成已配对
        if t.refund_of is not None:
            original = done.get(t.refund_of)
            if original is not None and original.kind == "spend":
                auto = AUTO_REFUND_TAG in t.tags
                return Decision(
                    t.id, "refund",
                    f"自动配对 {original.posted_on.isoformat()} 的同商户支出，按原类别在退款入账日冲减" if auto
                    else f"配对原支出 {t.refund_of}，按原类别在退款入账日冲减",
                    posted_on=t.posted_on, category=original.category, breakdown=original.breakdown,
                    amount_cents=t.amount_cents,
                )
            issue = Issue(
                "refund_unmatched",
                f"{t.label}：退款 {fmt_usd(-t.amount_cents)} 无法配对原支出，暂不计入；若确认将冲减对应类别。",
                t.amount_cents, False, 0,
            )
            return Decision(t.id, "review", "退款无法配对", posted_on=t.posted_on, amount_cents=t.amount_cents, issue=issue)
        if t.channel == "zelle":
            if party in rules.self_names:
                return Decision(t.id, "ignored", "本人互转", posted_on=t.posted_on)
            if not party:
                return _review(t, "ownership", f"{t.label}：Zelle 收款来源不明，待核实。")
            if rules.payee_category(party):
                return _review(t, "ownership", f"{t.label}：来自固定收款人 {party} 的转入，方向不符，待核实。")
            return Decision(
                t.id, "split", f"{party} 转给本人的 Zelle，按分摊仅抵扣总消费",
                posted_on=t.posted_on, amount_cents=-t.amount_cents,
            )
        if is_transfer and party in rules.self_names:
            return Decision(t.id, "ignored", "本人互转", posted_on=t.posted_on)
        if is_transfer and not party:
            return _review(t, "ownership", f"{t.label}：转入渠道或来源不清，待核实。")
        if t.nature != "income" and (t.channel == "card" or t.category):
            issue = Issue(
                "refund_unmatched",
                f"{t.label}：入账 {fmt_usd(-t.amount_cents)} 疑似退款，但近 {rules.refund_match_days} 天没找到同账户、同商户的原支出，暂不计入。",
                t.amount_cents, False, 0,
            )
            return Decision(t.id, "review", "消费类流入未配对", posted_on=t.posted_on, amount_cents=t.amount_cents, issue=issue)
        return Decision(t.id, "ignored", INCOME_REASON, posted_on=t.posted_on)

    # 流出
    if is_transfer:
        if party in rules.self_names:
            return Decision(t.id, "ignored", "本人互转", posted_on=t.posted_on)
        payee = rules.payee_category(party)
        if payee:
            name, category = payee
            return Decision(
                t.id, "spend", f"固定收款人 {name} → {rules.category_label(category)}",
                posted_on=t.posted_on, category=category, amount_cents=t.amount_cents,
            )
        near = [p for p in rules.fixed_payees if party and (p.split()[0].lower() in party.lower())]
        if near:
            return _review(t, "ownership", f"{t.label}：收款人 “{party}” 与固定收款人 {near[0]} 相近但不一致，待核实。")
        if not t.category:
            return _review(t, "ownership", f"{t.label}：转出用途或归属待核实。")

    if t.nature == "tuition":
        return _excluded(t, "学费，从日常支出排除。")
    if t.nature == "vehicle_purchase":
        if t.nature_evidence:
            return _excluded(t, f"已确认的非日常购车（依据：{t.nature_evidence}），从日常支出排除。")
        return _review(t, "excluded", f"{t.label}：疑似购车但缺少确认依据，待核实，暂不计入。")
    if t.amount_cents > rules.large_threshold_cents and t.nature != "daily":
        return _excluded(t, "单笔超过 $10,000.00 的非日常大额，从日常支出排除。")
    if t.amount_cents == rules.large_threshold_cents and t.nature not in ("daily",):
        if t.nature == "non_daily":
            return _excluded(t, "恰好 $10,000.00，按交易性质为非日常，排除。")
        return _review(t, "excluded", f"{t.label}：恰好 $10,000.00，需确认交易性质，暂不计入。")

    category, dining_channel = t.category, t.dining_channel
    if category == "groceries" and is_amazon(t.merchant) and "grocery" not in t.tags:
        category = "shopping"  # 普通 Amazon 订单不能凭商户名归杂货
    if category in (None, "dining") and is_dessert_merchant(t.merchant):
        category, dining_channel = "dining", "treats"  # 专门甜品茶饮商户：并入餐饮的“甜品茶饮”细分
    if category == "dining" and "mixed_order" in t.tags:
        return _review(t, "classification", f"{t.label}：餐饮与甜品茶饮混合订单缺少明细，暂待核实，不计入。")
    # 本人写的商户规则优先于一切标签；常见商户名单只让位于本人在网站上确认的类别
    user_rule = any(x.startswith("rule:user:") for x in t.tags)
    label = None if user_rule else rules.label_for(t.merchant, t.description)
    if label is not None and label[4] != "user" and "merchant_rule" in t.tags:
        label = None
    if label is not None and category and label[0] != category and (
            label[4] == "user" or label[2] >= rules.label_override_confidence):
        # 银行（Plaid）给的类别和联网核实的结果不一致，且把握足够高：以核实结果为准
        l_category, l_channel, confidence, evidence, source = label
        dining_channel = l_channel or (dining_channel if l_category == "dining" else None)
        why = ("本人确认的商户类别" if source == "user" else
               f"模型联网识别为{rules.category_label(l_category)}（把握 {round(confidence * 100)}%），"
               f"覆盖了银行给的{rules.category_label(category)}" + (f"：{evidence}" if evidence else ""))
        return Decision(t.id, "spend", why, posted_on=t.posted_on, category=l_category,
                        breakdown=breakdown_label(l_category, t.merchant, dining_channel, t.purchase_channel),
                        amount_cents=t.amount_cents)
    label = label if not category else None
    if label is not None:
        l_category, l_channel, confidence, evidence, source = label
        pct = f"{round(confidence * 100)}%"
        if source == "user" or confidence >= rules.label_min_confidence:
            category, dining_channel = l_category, l_channel or dining_channel
            why = "本人确认的商户类别" if source == "user" else f"模型联网识别为{rules.category_label(l_category)}（把握 {pct}）"
            return Decision(
                t.id, "spend", why + (f"：{evidence}" if evidence and source != "user" else ""),
                posted_on=t.posted_on, category=category,
                breakdown=breakdown_label(category, t.merchant, dining_channel, t.purchase_channel),
                amount_cents=t.amount_cents,
            )
        return _review(t, "classification", f"{t.label}：商户或类别不明，模型猜测是{rules.category_label(l_category)}"
                                            f"（把握 {pct}，不到 {round(rules.label_min_confidence * 100)}%），请您决定；暂不计入。")
    if not category:
        if t.confirmed_spend:
            issue = Issue(
                "classification", f"{t.label}：已确认属于消费，类别待核实；计入分类分母。",
                t.amount_cents, True, t.amount_cents,
            )
            return Decision(
                t.id, "spend", "已确认消费·类别待核实", posted_on=t.posted_on,
                category="confirmed_uncategorized", amount_cents=t.amount_cents, issue=issue,
            )
        if multi_use_of(t):
            return _review(t, "classification", f"{t.label}：多用途商户 {multi_use_of(t)}，银行没给类别，"
                                                f"只看名字分不出是饮料、加油还是日用品，请您决定；暂不计入。")
        return _review(t, "classification", f"{t.label}：商户或类别不明，待核实，暂不计入。")
    reason = ("本人替家人承担，计入本人" if t.ownership == "self_for_partner"
              else _rule_reason(t, rules, category) or "已入账日常支出")
    return Decision(
        t.id, "spend", reason, posted_on=t.posted_on, category=category,
        breakdown=breakdown_label(category, t.merchant, dining_channel, t.purchase_channel), amount_cents=t.amount_cents,
    )


def _review(t: Transaction, kind: str, text: str, amount: int | None | object = ...) -> Decision:
    value = t.amount_cents if amount is ... else amount
    return Decision(t.id, "review", text, posted_on=t.posted_on, amount_cents=0, issue=Issue(kind, text, value, False, 0))


def _excluded(t: Transaction, why: str) -> Decision:
    text = f"{t.label}：{why}"
    return Decision(t.id, "excluded", why, posted_on=t.posted_on, issue=Issue("excluded", text, t.amount_cents, False, 0))
