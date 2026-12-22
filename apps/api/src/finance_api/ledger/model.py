"""与来源无关的标准化账本输入。

金额方向沿用 Plaid：交易 amountCents 为正表示钱从本人账户流出，负数表示流入。
余额按来源原值保存，并记录借贷方向约定，由引擎逐账户规范化为“本人视角”。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..timeutil import posted_date

LIABILITY_KINDS = {"credit_card", "other_liability"}


@dataclass(frozen=True)
class Account:
    id: str
    connection_id: str
    label: str
    kind: str  # cash | credit_card | investment | other_asset | other_liability
    source_balance_cents: int | None
    # owed_positive：来源的正数表示欠款（Plaid 信用卡 current）；asset_positive：正数表示资产
    balance_convention: str
    balance_as_of: str | None
    credit_limit_cents: int | None = None  # 信用卡额度（来源给出时）

    @property
    def position_cents(self) -> int | None:
        """本人视角：资产为正、负债为负；信用卡溢缴为正。"""
        if self.source_balance_cents is None:
            return None
        if self.balance_convention == "owed_positive":
            return -self.source_balance_cents
        if self.balance_convention == "asset_positive":
            return self.source_balance_cents
        raise ValueError(f"未知余额方向约定 {self.balance_convention!r}（账户 {self.id}）")


@dataclass(frozen=True)
class Connection:
    id: str
    institution: str
    status: str
    coverage_from: date | None
    coverage_through: date | None
    transaction_source_updated_at: str | None
    app_last_successful_read_at: str | None
    can_request_update: bool
    accounts: tuple[Account, ...]

    def covers(self, start: date, end: date) -> bool:
        return (
            self.status in ("ready", "stale", "syncing")
            and self.coverage_from is not None
            and self.coverage_through is not None
            and self.coverage_from <= start
            and end <= self.coverage_through
        )

    def overlaps(self, start: date, end: date) -> bool:
        return (
            self.coverage_from is not None
            and self.coverage_through is not None
            and self.coverage_from <= end
            and start <= self.coverage_through
        )


@dataclass(frozen=True)
class Transaction:
    id: str
    account_id: str
    status: str  # posted | pending
    amount_cents: int
    posted_on: date | None
    currency: str = "USD"
    merchant: str | None = None
    counterparty: str | None = None
    channel: str | None = None  # card | zelle | ach | transfer | check | other
    description: str | None = None
    category: str | None = None
    tags: tuple[str, ...] = ()
    dining_channel: str | None = None  # restaurant | delivery
    purchase_channel: str | None = None  # online | in_store（购物渠道）
    ownership: str = "self"  # self | self_for_partner | partner | unknown
    pending_transaction_id: str | None = None
    refund_of: str | None = None
    duplicate_of: str | None = None
    nature: str | None = None  # own_transfer | card_payment | internal | tuition | vehicle_purchase | daily | non_daily | income
    nature_evidence: str | None = None
    confirmed_spend: bool = False
    occurred_on: date | None = None  # 消费发生日（Plaid authorized_date / 待入账的 date）
    occurred_at: str | None = None   # 消费发生时间点（Plaid authorized_datetime / datetime），来源给出时才有

    @property
    def label(self) -> str:
        return self.description or self.merchant or self.counterparty or self.id


@dataclass(frozen=True)
class SubscriptionRule:
    name: str
    cadence: str  # monthly | annual
    merchant: str
    amount_cents: int | None = None
    owner: str = "self"  # self | partner
    status: str = "active"  # active | cancelled | unknown
    ends_on: date | None = None


@dataclass(frozen=True)
class ReportMeta:
    id: str
    kind: str  # weekly | monthly
    revision: int
    approved_at: str
    highlights: tuple[str, ...]
    extra_sections: tuple[dict, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    version: str
    source_mode: str  # demo | verified_snapshot | connected
    rules_version: str
    cutoff: date
    includes_partial_today: bool
    connections: tuple[Connection, ...]
    transactions: tuple[Transaction, ...]
    subscriptions: tuple[SubscriptionRule, ...]
    reports: tuple[ReportMeta, ...] = ()
    previous_balances: dict[str, int] | None = None  # 上一份可比余额快照：账户 id → 本人视角美分
    can_ask_gpt: bool = False
    source: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def accounts(self) -> dict[str, Account]:
        return {a.id: a for c in self.connections for a in c.accounts}


def _d(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def snapshot_from_dict(raw: dict[str, Any]) -> Snapshot:
    """读取 JSON 快照（合成样例或本人核对过的快照，格式见 fixtures/demo/snapshot.json）。"""
    connections = []
    for c in raw["connections"]:
        coverage = c.get("coverage") or {}
        accounts = tuple(
            Account(
                id=a["id"],
                connection_id=c["id"],
                label=a["label"],
                kind=a["kind"],
                source_balance_cents=a.get("sourceBalanceCents"),
                balance_convention=a.get(
                    "balanceConvention",
                    "owed_positive" if a["kind"] in LIABILITY_KINDS else "asset_positive",
                ),
                balance_as_of=a.get("balanceAsOf"),
                credit_limit_cents=a.get("creditLimitCents"),
            )
            for a in c["accounts"]
        )
        connections.append(
            Connection(
                id=c["id"],
                institution=c["institution"],
                status=c["status"],
                coverage_from=_d(coverage.get("from")),
                coverage_through=_d(coverage.get("through")),
                transaction_source_updated_at=c.get("transactionSourceUpdatedAt"),
                app_last_successful_read_at=c.get("appLastSuccessfulReadAt"),
                can_request_update=bool(c.get("canRequestUpdate", False)),
                accounts=accounts,
            )
        )
    transactions = tuple(
        Transaction(
            id=t["id"],
            account_id=t["accountId"],
            status=t.get("status", "posted"),
            amount_cents=int(t["amountCents"]),
            posted_on=posted_date(t.get("postedAt"), t.get("postedOn")) if t.get("status", "posted") == "posted" else None,
            occurred_on=date.fromisoformat(t["occurredOn"]) if t.get("occurredOn") else None,
            occurred_at=t.get("occurredAt"),
            currency=t.get("currency", "USD"),
            merchant=t.get("merchant"),
            counterparty=t.get("counterparty"),
            channel=t.get("channel"),
            description=t.get("description"),
            category=t.get("category"),
            tags=tuple(t.get("tags", ())),
            dining_channel=t.get("diningChannel"),
            purchase_channel=t.get("purchaseChannel"),
            ownership=t.get("ownership", "self"),
            pending_transaction_id=t.get("pendingTransactionId"),
            refund_of=t.get("refundOf"),
            duplicate_of=t.get("duplicateOf"),
            nature=t.get("nature"),
            nature_evidence=t.get("natureEvidence"),
            confirmed_spend=bool(t.get("confirmedSpend", False)),
        )
        for t in raw["transactions"]
    )
    subscriptions = tuple(
        SubscriptionRule(
            name=s["name"],
            cadence=s["cadence"],
            merchant=s.get("merchant", s["name"]),
            amount_cents=s.get("amountCents"),
            owner=s.get("owner", "self"),
            status=s.get("status", "active"),
            ends_on=_d(s.get("endsOn")),
        )
        for s in raw.get("subscriptions", ())
    )
    reports = tuple(
        ReportMeta(
            id=r["id"],
            kind=r["kind"],
            revision=int(r["revision"]),
            approved_at=r["approvedAt"],
            highlights=tuple(r.get("highlights", ())),
            extra_sections=tuple(r.get("extraSections", ())),
        )
        for r in raw.get("reports", ())
    )
    accounts = {a.id for c in connections for a in c.accounts}
    for t in transactions:
        if t.account_id not in accounts:
            raise ValueError(f"交易 {t.id} 引用了不存在的账户 {t.account_id}")
    return Snapshot(
        version=raw["version"],
        source_mode=raw["sourceMode"],
        rules_version=raw.get("rulesVersion", "1.0.0"),
        cutoff=date.fromisoformat(raw["cutoff"]),
        includes_partial_today=bool(raw.get("includesPartialToday", False)),
        connections=tuple(connections),
        transactions=transactions,
        subscriptions=subscriptions,
        reports=reports,
        previous_balances=raw.get("previousBalances"),
        can_ask_gpt=bool(raw.get("canAskGpt", False)),
        source=raw,
    )
