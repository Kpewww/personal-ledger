"""Plaid /transactions/sync 增量落地（与 HTTP 客户端解耦，可用脚本化假客户端测试）。

依据 Plaid 文档（见 apps/api/docs/source-research.md）：
- 首次不带 cursor；之后只返回该 cursor 之后的变化。循环到 has_more=false。
- 分页期间来源数据变化会报 TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION，
  必须从“这一轮第一页的 cursor”整轮重来，不能只重试失败的那一页。
- pending 转 posted：pending 的 transaction_id 出现在 removed，posted 出现在 added 并带 pending_transaction_id。

本模块的保证：
1. 一轮分页全部取完后，才在一个事务里写交易、removed 标记和新 cursor（要么全成，要么全不成）。
2. 写入时用 cursor 做比较交换：若另一并发同步已推进 cursor，本轮结果丢弃（并发刷新只生效一次）。
3. 下游核账/发布失败时调用方回滚事务，cursor 一并回到旧值，下次从旧 cursor 重放（游标回滚）。
4. 同一 webhook 重复投递只触发一次。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..db.models import SourceTransaction, SyncCursor, WebhookEvent

MUTATION_ERROR = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"


class MutationDuringPagination(Exception):
    pass


class SyncClient(Protocol):
    def transactions_sync(self, connection_id: str, cursor: str | None, count: int) -> dict:
        """返回 {added, modified, removed, next_cursor, has_more}；分页期间数据变化时抛 MutationDuringPagination。"""


@dataclass
class SyncResult:
    added: int
    modified: int
    removed: int
    restarts: int
    applied: bool  # False 表示被并发同步抢先，本轮未写入
    cursor: str | None

    @property
    def changed(self) -> bool:
        return self.applied and (self.added + self.modified + self.removed) > 0


class SyncFailed(Exception):
    pass


def fetch_all_pages(client: SyncClient, connection_id: str, start_cursor: str | None,
                    count: int = 500, max_restarts: int = 3):
    restarts = 0
    while True:
        cursor = start_cursor
        upserts: dict[str, dict] = {}
        added_ids, modified_ids, removed_ids = set(), set(), set()
        try:
            while True:
                page = client.transactions_sync(connection_id, cursor, count)
                for t in page.get("added", []):
                    upserts[t["transaction_id"]] = t
                    added_ids.add(t["transaction_id"])
                    removed_ids.discard(t["transaction_id"])
                for t in page.get("modified", []):
                    upserts[t["transaction_id"]] = t
                    modified_ids.add(t["transaction_id"])
                    removed_ids.discard(t["transaction_id"])
                for r in page.get("removed", []):
                    upserts.pop(r["transaction_id"], None)
                    removed_ids.add(r["transaction_id"])
                cursor = page["next_cursor"]
                if not page.get("has_more"):
                    return upserts, added_ids, modified_ids, removed_ids, cursor, restarts
        except MutationDuringPagination:
            restarts += 1
            if restarts > max_restarts:
                raise SyncFailed(f"分页期间数据持续变化，已从起始 cursor 重试 {max_restarts} 次仍未完成。")


def apply_sync(db: Session, client: SyncClient, connection_id: str, count: int = 500, max_restarts: int = 3) -> SyncResult:
    """取完一轮分页并在调用方的事务内落库。调用方负责 commit / rollback。"""
    row = db.get(SyncCursor, connection_id)
    if row is None:
        row = SyncCursor(connection_id=connection_id, cursor=None, applied_batches=0)
        db.add(row)
        db.flush()
    start = row.cursor
    upserts, added, modified, removed, next_cursor, restarts = fetch_all_pages(
        client, connection_id, start, count, max_restarts)

    # 比较交换：只有 cursor 仍是本轮起点时才推进（防止并发同步重复应用）
    cond = SyncCursor.cursor.is_(None) if start is None else SyncCursor.cursor == start
    swapped = db.execute(
        update(SyncCursor).where(SyncCursor.connection_id == connection_id, cond)
        .values(cursor=next_cursor, applied_batches=SyncCursor.applied_batches + 1)
        .execution_options(synchronize_session=False)
    ).rowcount
    if swapped != 1:
        db.expire(row)
        return SyncResult(0, 0, 0, restarts, applied=False, cursor=db.get(SyncCursor, connection_id).cursor)

    for tid, payload in upserts.items():
        existing = db.get(SourceTransaction, (connection_id, tid))
        if existing is None:
            db.add(SourceTransaction(connection_id=connection_id, transaction_id=tid, payload=payload, removed=False))
        else:
            existing.payload, existing.removed = payload, False
    for tid in removed:
        existing = db.get(SourceTransaction, (connection_id, tid))
        if existing is not None:
            existing.removed = True
    db.flush()
    db.expire(row)
    return SyncResult(len(added), len(modified - added), len(removed), restarts, applied=True, cursor=next_cursor)


def active_transactions(db: Session, connection_id: str) -> list[dict]:
    # 只取 payload 一列：不需要的列不从数据库传出来
    return list(db.scalars(select(SourceTransaction.payload).where(
        SourceTransaction.connection_id == connection_id, SourceTransaction.removed.is_(False))).all())


def webhook_seen(db: Session, connection_id: str, raw_body: bytes) -> bool:
    """记录 webhook；重复投递（同一正文）返回 True，调用方不再触发同步。
    正式接入时需先校验 Plaid-Verification JWT，再调用本函数。"""
    event_id = hashlib.sha256(raw_body).hexdigest()
    if db.get(WebhookEvent, event_id) is not None:
        return True
    db.add(WebhookEvent(id=event_id, connection_id=connection_id))
    db.flush()
    return False

from ..ledger.rules import is_delivery, is_treats


# ---------- Plaid 交易 → 标准化账本交易 ----------

PFC_CATEGORY = {
    # 细类优先，其次大类（Plaid personal_finance_category v2）
    "FOOD_AND_DRINK_GROCERIES": "groceries",
    "FOOD_AND_DRINK": "dining",
    "GENERAL_MERCHANDISE": "shopping",
    "HOME_IMPROVEMENT": "shopping",
    "TRANSPORTATION": "transport",
    "GENERAL_SERVICES_AUTOMOTIVE": "transport",
    "TRAVEL": "travel",
    "MEDICAL": "health",
    "ENTERTAINMENT": "entertainment",
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": "fitness",
    "PERSONAL_CARE": "personal_care",
    "GENERAL_SERVICES": "other",
    "GOVERNMENT_AND_NON_PROFIT_DONATIONS": "other",
    "GOVERNMENT_AND_NON_PROFIT": "other",
    "BANK_FEES": "fees",
    "RENT_AND_UTILITIES_RENT": "rent",
    "RENT_AND_UTILITIES_TELEPHONE": "phone",
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "utilities",
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": "utilities",
    "RENT_AND_UTILITIES_WATER": "utilities",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "utilities",
    "RENT_AND_UTILITIES_OTHER_UTILITIES": "utilities",
    "RENT_AND_UTILITIES": "utilities",
}
PFC_NATURE = {
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "card_payment",
    "LOAN_PAYMENTS": "own_transfer",  # 还贷只体现在贷款余额上
    "TRANSFER_IN_ACCOUNT_TRANSFER": "own_transfer",
    "TRANSFER_OUT_ACCOUNT_TRANSFER": "own_transfer",
    "TRANSFER_IN_SAVINGS": "own_transfer",
    "TRANSFER_OUT_SAVINGS": "own_transfer",
    "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS": "own_transfer",
    "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS": "own_transfer",
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": "tax",
    "INCOME": "income",
}
ZELLE_PARTY = re.compile(r"zelle\s*(?:payment|transfer|pmt|xfer)?\s*(?:to|from)\s+(.+)$", re.IGNORECASE)
BENEFIT_CREDIT = re.compile(r"\bcredit\b", re.IGNORECASE)
BENEFIT_KEYWORDS = (
    (re.compile(r"hotel|travel|airline|flight|lodging|resort|lounge", re.IGNORECASE), "travel"),
    (re.compile(r"dining|restaurant|food|doordash|grubhub|uber ?eats", re.IGNORECASE), "dining"),
    (re.compile(r"entertainment|streaming|digital", re.IGNORECASE), "entertainment"),
    (re.compile(r"\buber\b|lyft|transit|rideshare", re.IGNORECASE), "transport"),
)


def _pfc_lookup(table: dict, detailed: str, primary: str):
    """细类精确匹配 → 细类按最长前缀匹配大类（如 FOOD_AND_DRINK_RESTAURANT → FOOD_AND_DRINK）→ 大类。"""
    if detailed in table:
        return table[detailed]
    prefixes = [k for k in table if detailed.startswith(k + "_")]
    if prefixes:
        return table[max(prefixes, key=len)]
    return table.get(primary)


def zelle_counterparty(text: str | None) -> str | None:
    """从 “Zelle payment to NAME 参考号” 里取出收款人，去掉结尾的参考号。"""
    m = ZELLE_PARTY.search(text or "")
    if not m:
        return None
    tokens = m.group(1).split()
    while tokens and (re.search(r"\d", tokens[-1]) and len(tokens[-1]) >= 6 or tokens[-1].lower().startswith("conf")):
        tokens.pop()
    return " ".join(tokens) or None


def benefit_category(text: str) -> str | None:
    if not BENEFIT_CREDIT.search(text):
        return None
    return next((cat for pattern, cat in BENEFIT_KEYWORDS if pattern.search(text)), None)


def to_cents(amount) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_ledger_transaction(t: dict, trust_datetime: bool = False) -> dict:
    """把一条 Plaid 交易映射为快照交易。

    记账日：按实际消费的日期（Plaid 的 authorized_date），银行没给时退回 date（入账日）；入账日另存为 bookedOn。
    例如周日吃饭、周二入账，算在周日。不使用 datetime 定日期——它可能是 00:00:00 之类的默认时间。
    类别只作为初判；Weee!/Amazon 杂货标识、餐厅/外卖等需本人规则或核对确认。
    """
    pfc = (t.get("personal_finance_category") or {})
    detailed, primary = pfc.get("detailed") or "", pfc.get("primary") or ""
    category = _pfc_lookup(PFC_CATEGORY, detailed, primary)
    nature = _pfc_lookup(PFC_NATURE, detailed, primary)
    name = t.get("name") or ""
    merchant = t.get("merchant_name") or name
    text = f"{merchant} {name}"
    pending = bool(t.get("pending"))
    channel = {"in store": "card", "online": "card"}.get(t.get("payment_channel") or "", "other")
    counterparty = None
    if "zelle" in text.lower():
        channel = "zelle"
        counterparty = zelle_counterparty(name) or zelle_counterparty(merchant)
        if nature == "own_transfer":
            nature = None  # Zelle 给他人不是本人互转，交给固定收款人与分摊规则判断
    if not counterparty:
        parties = [c.get("name") for c in (t.get("counterparties") or []) if c.get("name") and c.get("type") != "financial_institution"]
        if channel == "zelle" and parties:
            counterparty = parties[0]
    if "withholding" in text.lower():
        nature, category = "tax", None
    if to_cents(t["amount"]) < 0 and (bc := benefit_category(text)):
        nature, category = "benefit_credit", bc
    dining_channel = None
    if category == "dining":
        if is_delivery(merchant, name):
            dining_channel = "delivery"
        elif detailed == "FOOD_AND_DRINK_COFFEE" or is_treats(merchant, name):
            dining_channel = "treats"
        elif t.get("payment_channel") in ("in store", "online"):
            dining_channel = "restaurant"  # 非外卖平台的线上点单多为到店自取
    out = {
        "id": t["transaction_id"],
        "accountId": t["account_id"],
        "status": "pending" if pending else "posted",
        "amountCents": to_cents(t["amount"]),
        "currency": t.get("iso_currency_code") or t.get("unofficial_currency_code") or "USD",
        "merchant": merchant,
        "description": name,
        "counterparty": counterparty,
        "category": category,
        "nature": nature,
        "pendingTransactionId": t.get("pending_transaction_id"),
        "channel": channel,
        "purchaseChannel": {"in store": "in_store", "online": "online"}.get(t.get("payment_channel") or ""),
    }
    if detailed:
        out["tags"] = [f"pfc:{detailed}"]   # 只用于诊断统计与规则，不含商户或金额
    occurred_on = t.get("authorized_date") or (t.get("date") if pending else None)
    occurred_at = t.get("authorized_datetime") or (t.get("datetime") if pending else None)
    if occurred_on:
        out["occurredOn"] = occurred_on        # 消费发生时间：待入账显示“什么时候花的”
    if occurred_at:
        out["occurredAt"] = occurred_at
    if not pending:
        if trust_datetime and t.get("datetime"):
            out["postedAt"] = t["datetime"]
        out["postedOn"] = t.get("authorized_date") or t.get("date")   # 记在消费当天
        if t.get("authorized_date") and t.get("date") and t["authorized_date"] != t["date"]:
            out["bookedOn"] = t["date"]                                 # 银行入账日，仅供核对
    if category == "dining":
        out["diningChannel"] = dining_channel  # None 时构成显示“渠道待核实”
    return out


def canonical(payload) -> str:
    return json.dumps(payload, sort_keys=True)
