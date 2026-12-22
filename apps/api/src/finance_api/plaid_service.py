"""项目自有的 Plaid 接入：Link/交换、同步作业、由同步数据生成并发布 connected 版本。

事务边界：一次同步 = 取完分页 + 写交易/余额/连接时间 + 核账发布，在同一个数据库事务里完成。
任何一步失败都回滚（cursor 回到旧值），并保留上一个已发布版本；作业记为 failed。
"""
from __future__ import annotations

import logging
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .crypto import TokenUnreadable, TokenVault
from .db.models import AuditLog, LedgerVersion, PlaidAccount, SourceConnection, SyncJob
from .ledger.checks import ReconciliationError
from .ledger.model import snapshot_from_dict
from .ai_labels import label_unknown_merchants, rules_for_user
from .ledger.rules import Rules, rules_from_settings
from .sources.plaid_client import AccessTokenSync, PlaidClient, PlaidError
from .sources.plaid_sync import SyncFailed, active_transactions, apply_sync, to_cents, to_ledger_transaction
from .store import canonical_digest, ensure_user, latest_version, publish_snapshot, repoint_latest
from .timeutil import PT

logger = logging.getLogger("finance_api.plaid")
REAUTH_CODES = {"ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "PENDING_DISCONNECT", "ACCESS_NOT_GRANTED"}
TOKEN_UNREADABLE = "TOKEN_UNREADABLE"
TOKEN_UNREADABLE_MESSAGE = ("无法读取这个银行连接保存的凭据（加密密钥已更换）。请撤销这个连接后重新连接银行；"
                            "看板暂时保留上次成功同步的数据。")
ACCOUNT_KIND = {
    "depository": ("cash", "asset_positive"),
    "credit": ("credit_card", "owed_positive"),
    "loan": ("other_liability", "owed_positive"),
    "investment": ("investment", "asset_positive"),
    "brokerage": ("investment", "asset_positive"),
}


def make_client(settings: Settings) -> PlaidClient:
    if not settings.plaid_client_id or not settings.plaid_secret:
        raise PlaidNotConfigured("未配置 PLAID_CLIENT_ID / PLAID_SECRET。")
    return PlaidClient(settings.plaid_env, settings.plaid_client_id, settings.plaid_secret)


class PlaidNotConfigured(RuntimeError):
    pass


class DuplicateInstitution(Exception):
    def __init__(self, connection_id: str, institution: str):
        super().__init__(connection_id)
        self.connection_id, self.institution = connection_id, institution


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------- Link 与交换 ----------

def create_link_token(client: PlaidClient, settings: Settings, user_id: str, connection: SourceConnection | None = None,
                      vault: TokenVault | None = None) -> str:
    access_token = vault.decrypt(connection.access_token_enc) if connection is not None and vault else None
    data = client.link_token_create(user_id, webhook=settings.plaid_webhook_url,
                                    days_requested=settings.plaid_days_requested, access_token=access_token)
    return data["link_token"]


def exchange_public_token(db: Session, client: PlaidClient, vault: TokenVault, settings: Settings, user_id: str,
                          public_token: str, now: datetime | None = None) -> SourceConnection:
    now = now or utcnow()
    exchanged = client.item_public_token_exchange(public_token)
    access_token, item_id = exchanged["access_token"], exchanged["item_id"]
    existing = db.scalars(select(SourceConnection).where(SourceConnection.item_id == item_id)).first()
    if existing is not None:
        if existing.user_id != user_id:
            raise PermissionError("该 Item 已属于其他用户")
        conn = existing  # 重授权（update mode）后 token 可能不变；更新密文和状态
    else:
        # 同一用户再次连接同一机构会产生第二个 Item，账户与交易会被重复计算（浏览器联调实测）。
        # 发现重复时立即在 Plaid 侧撤销新 Item，不保存任何内容，提示改用“重新连接”。
        institution_id = client.item_get(access_token).get("item", {}).get("institution_id")
        duplicate = institution_id and db.scalars(select(SourceConnection).where(
            SourceConnection.user_id == user_id, SourceConnection.source_kind == "plaid",
            SourceConnection.institution_id == institution_id)).first()
        if duplicate:
            try:
                client.item_remove(access_token)
            except PlaidError:
                logger.warning("撤销重复 Item 失败，需人工在 Plaid 后台清理（连接 %s 的同一机构）", duplicate.id)
            # 请求会整体回滚（审计记录也随之回滚），因此另写一条日志
            logger.info("拒绝重复连接：机构 %s 已有连接 %s，新 Item 已撤销", institution_id, duplicate.id)
            raise DuplicateInstitution(duplicate.id, duplicate.institution)
        conn = SourceConnection(id=f"plaid_{secrets.token_hex(8)}", user_id=user_id, source_kind="plaid",
                                institution="Plaid 机构", item_id=item_id, linked_on=now.astimezone(PT).date(),
                                days_requested=settings.plaid_days_requested)
        db.add(conn)
    item = client.item_get(access_token).get("item", {})
    conn.institution_id = item.get("institution_id")
    if conn.institution_id:
        try:
            conn.institution = client.institution_get(conn.institution_id)["institution"]["name"]
        except PlaidError:
            pass
    conn.plaid_env = client.env
    conn.access_token_enc = vault.encrypt(access_token)
    conn.can_request_update = settings.plaid_refresh_enabled
    conn.status, conn.last_error_code = "syncing", None
    db.add(AuditLog(user_id=user_id, action="plaid.link", detail={"connection": conn.id, "env": client.env,
                                                                    "institution": conn.institution_id}))
    db.flush()
    return conn


def sandbox_link(db: Session, client: PlaidClient, vault: TokenVault, settings: Settings, user_id: str,
                 institution_id: str, username: str | None, password: str | None,
                 now: datetime | None = None) -> SourceConnection:
    created = client.sandbox_public_token_create(
        institution_id, username=username, password=password, webhook=settings.plaid_webhook_url,
        days_requested=settings.plaid_days_requested)
    return exchange_public_token(db, client, vault, settings, user_id, created["public_token"], now=now)


# ---------- 同步作业 ----------

def run_job(SessionMaker, settings: Settings, job_id: str, *, refresh: bool = False, client: PlaidClient | None = None,
            now: Callable[[], datetime] = utcnow, rules: Rules | None = None) -> str:
    """执行一个 Plaid 同步作业，返回最终状态。可在后台线程中调用。"""
    started = time.monotonic()
    explicit_rules = rules
    with SessionMaker() as db:
        job = db.get(SyncJob, job_id)
        conn = db.get(SourceConnection, job.connection_id)
        job.status = "running"
        db.commit()
        user_id, conn_id = job.user_id, conn.id
        rules = explicit_rules or rules_for_user(db, user_id, settings)
    try:
        client = client or make_client(settings)
        vault = TokenVault(settings.token_encryption_key)
    except (PlaidNotConfigured, RuntimeError) as error:
        return _fail(SessionMaker, job_id, conn_id, str(error), None)
    message = None
    with SessionMaker() as db:
        blob = db.get(SourceConnection, conn_id).access_token_enc
    try:
        token = vault.decrypt(blob)
    except TokenUnreadable:
        logger.warning("连接 %s 的 access token 无法解密（加密密钥已更换），需要重新连接", conn_id)
        return _fail(SessionMaker, job_id, conn_id, TOKEN_UNREADABLE_MESSAGE, TOKEN_UNREADABLE, settings, rules, now)
    try:
        with SessionMaker() as db:
            conn = db.get(SourceConnection, conn_id)
            if refresh:
                try:
                    client.transactions_refresh(token)
                    logger.info("Plaid refresh requested：作业 %s", job_id)
                    message = "已向银行请求更新；银行返回新数据后，webhook 会触发下一次同步。"
                except PlaidError as error:
                    if error.error_code in REAUTH_CODES:
                        raise
                    # 刷新是附加产品（Trial 可能没开通）：失败不影响本次拉取，也不改变连接状态
                    logger.warning("Plaid refresh 不可用：%s（作业 %s）", error.error_code, job_id)
                    db.add(AuditLog(user_id=user_id, action="plaid.refresh_unavailable",
                                    detail={"job": job_id, "code": error.error_code}))
                    message = f"银行刷新暂不可用（{error.error_code}），已读取 Plaid 现有的最新数据。"
            adapter = AccessTokenSync(client, token)
            result = apply_sync(db, adapter, conn_id)
            if not result.applied:
                db.rollback()
                return _finish(SessionMaker, job_id, "no_changes", None, "另一同步已更新该连接，本次未重复应用。")
            conn_before = _conn_view(conn)
            if adapter.last_page is not None:
                conn.transactions_update_status = adapter.last_page.get("transactions_update_status")
            accounts_changed = _store_accounts(db, conn_id, client.accounts_get(token))
            status = client.item_get(token).get("status", {}).get("transactions", {}) or {}
            conn.transactions_last_successful_update = status.get("last_successful_update")
            conn.transactions_last_failed_update = status.get("last_failed_update")
            conn.app_last_successful_read_at = now()
            conn.can_request_update = settings.plaid_refresh_enabled  # 开关变化后，已有连接在下一次同步时跟上
            conn.status = "syncing" if conn.transactions_update_status == "NOT_READY" else "ready"
            conn.last_error_code = None
            db.flush()
            unchanged = (result.added + result.modified + result.removed == 0 and not accounts_changed
                         and _conn_view(conn) == conn_before)
            current = _up_to_date(db, user_id, now()) if unchanged else None
            if current is not None:
                # 交易、余额、连接状态都没变，看板也是今天的：不再把全部交易从数据库读一遍（省数据库流量）
                version, created = current, False
            else:
                raw = build_connected_raw(db, user_id, settings, now())
                if explicit_rules is None:
                    rules = _label_unknown(db, user_id, settings, rules, now(), started, raw)
                version, created = publish_connected(db, user_id, settings, rules, now(), raw=raw)
            job = db.get(SyncJob, job_id)
            job.status = "updated" if created else "no_changes"
            job.result_version = version.id if version else job.previous_version
            counts = (f"新增 {result.added}、修改 {result.modified}、删除 {result.removed} 笔。"
                      if created else "数据没有变化，看板版本不变。")
            job.message = counts if message is None else (message if message.startswith("已向银行") else f"{message}{counts}")
            db.add(AuditLog(user_id=user_id, action="plaid.sync", detail={
                "job": job_id, "connection": conn_id, "added": result.added, "modified": result.modified,
                "removed": result.removed, "restarts": result.restarts, "version": job.result_version}))
            db.commit()
            return job.status
    except PlaidError as error:
        return _fail(SessionMaker, job_id, conn_id, f"Plaid 返回 {error.error_code}，已保留上次成功快照。", error.error_code,
                     settings, rules, now)
    except (SyncFailed, ReconciliationError) as error:
        return _fail(SessionMaker, job_id, conn_id, f"{error}；已保留上次成功快照。", None)
    except Exception:  # 后台作业绝不能停在 running
        logger.exception("Plaid 同步作业 %s 意外失败", job_id)
        return _fail(SessionMaker, job_id, conn_id, "同步时发生内部错误，已保留上次成功快照。", None)


def _conn_view(conn: SourceConnection) -> tuple:
    """连接上会进看板的字段（App 读取时间除外）。"""
    return (conn.status, conn.transactions_update_status, conn.transactions_last_successful_update,
            conn.can_request_update, conn.last_error_code)


def _up_to_date(db: Session, user_id: str, now: datetime):
    """最新版本是 connected、截止日就是今天该有的截止日时返回它；否则返回 None（需要重新发布）。"""
    current = latest_version(db, user_id)
    cutoff = now.astimezone(PT).date() - timedelta(days=1)
    if current is not None and current.source_mode == "connected" and current.cutoff == cutoff:
        return current
    return None


def _label_unknown(db: Session, user_id: str, settings: Settings, rules: Rules, now: datetime, started: float,
                   raw: dict | None = None) -> Rules:
    """同步后、发布前：把规则识别不出的商户交给模型判断一批，有新标签就用新规则发布。失败不影响同步。"""
    seconds = settings.ai_classify_seconds - (time.monotonic() - started)
    if not (settings.ai_classify_enabled and settings.openai_api_key) or seconds < 10:
        return rules
    from .accounts import ai_allowed
    if not ai_allowed(db, user_id, settings):
        return rules   # 本人没同意把交易发给 AI
    try:
        raw = raw if raw is not None else build_connected_raw(db, user_id, settings, now, False)
        if raw is None or not raw.get("transactions"):
            return rules
        if label_unknown_merchants(db, user_id, settings, snapshot_from_dict({**raw, "version": "labelling"}), rules, seconds, now=now):
            return rules_for_user(db, user_id, settings)
    except Exception:
        logger.exception("商户识别失败，按原规则发布")
    return rules


def _finish(SessionMaker, job_id, status, version, message) -> str:
    with SessionMaker() as db:
        job = db.get(SyncJob, job_id)
        job.status, job.message = status, message
        job.result_version = version or job.previous_version
        db.commit()
    return status


def _fail(SessionMaker, job_id, conn_id, message, code, settings=None, rules=None, now=utcnow) -> str:
    with SessionMaker() as db:
        job = db.get(SyncJob, job_id)
        job.status, job.result_version, job.message = "failed", None, message
        conn = db.get(SourceConnection, conn_id)
        if conn is not None:
            conn.last_error_code = code
            conn.status = "reauth_required" if code in REAUTH_CODES else ("failed" if code else conn.status)
        db.add(AuditLog(user_id=job.user_id, action="plaid.sync_failed", detail={"job": job_id, "code": code}))
        db.commit()
        # 连接状态（如 reauth_required）属于看板内容：用已保存的上次成功数据重发一个版本，金额与来源时间不变
        if settings is not None:
            try:
                version, created = publish_connected(db, job.user_id, settings, rules or rules_for_user(db, job.user_id, settings), now())
                if created:
                    job.message += f" 看板已更新连接状态（版本 {version.id}），数据仍为上次成功同步。"
                db.commit()
            except Exception:  # 状态版本发布失败不影响失败结论
                db.rollback()
    return "failed"


def _account_view(row: PlaidAccount) -> tuple:
    """看板会用到的账户字段（不含每次读取都变的 updated_at）。"""
    return (row.name, row.mask, row.type, row.subtype, row.current_cents, row.available_cents, row.limit_cents,
            row.iso_currency_code, row.last_updated_datetime)


def _store_accounts(db: Session, conn_id: str, data: dict) -> bool:
    """写入账户与余额，返回看板会用到的内容有没有变化（新增、删除或任一字段不同）。"""
    seen, changed = set(), False
    for a in data.get("accounts", []):
        b = a.get("balances") or {}
        row = db.get(PlaidAccount, (conn_id, a["account_id"]))
        before = _account_view(row) if row is not None else None
        row = row or PlaidAccount(connection_id=conn_id, account_id=a["account_id"])
        row.name = a.get("official_name") or a.get("name") or "账户"  # 优先卡的正式名称，例如具体的卡种
        mask = (a.get("mask") or "").strip()
        row.mask = mask[-4:] if mask else None
        row.type, row.subtype = a.get("type") or "other", a.get("subtype")
        row.current_cents = None if b.get("current") is None else to_cents(b["current"])
        row.available_cents = None if b.get("available") is None else to_cents(b["available"])
        row.limit_cents = None if b.get("limit") is None else to_cents(b["limit"])
        row.iso_currency_code = b.get("iso_currency_code") or b.get("unofficial_currency_code")
        row.last_updated_datetime = b.get("last_updated_datetime")
        row.updated_at = utcnow()   # 每次读取都更新：银行不给余额时间时，用这个作为余额读取时间
        changed = changed or before != _account_view(row)
        db.add(row)
        seen.add(a["account_id"])
    for row in db.scalars(select(PlaidAccount).where(PlaidAccount.connection_id == conn_id)):
        if row.account_id not in seen:
            db.delete(row)
            changed = True
    return changed


# ---------- connected 快照 ----------

def coverage_for(conn: SourceConnection, cutoff: date, earliest: date | None = None) -> dict | None:
    """覆盖区间（规则待 Sandbox/真实机构实测）：
    起点：历史回填完成后 = 连接日 − days_requested；仅首批完成 = 连接日 − 30 天；否则未知。
    终点：Plaid 最近一次成功联系机构的 PT 日期的前一天（当天可能仍有未入账），且不超过截止日。
    下限：不早于这家银行现金/信用卡账户里最早一笔交易的日期（贷款账户不计）。Sandbox 实测：历史回填完成，
    但消费账户只有几十天数据，学生贷款却有两年按月记录，不能按 730 天或贷款账户声称消费覆盖。"""
    if not conn.linked_on or not conn.transactions_last_successful_update:
        return None
    if conn.transactions_update_status == "HISTORICAL_UPDATE_COMPLETE":
        start = conn.linked_on - timedelta(days=conn.days_requested or 30)
    elif conn.transactions_update_status == "INITIAL_UPDATE_COMPLETE":
        start = conn.linked_on - timedelta(days=30)
    else:
        return None
    if earliest is None:
        return None
    start = max(start, earliest)
    last = datetime.fromisoformat(conn.transactions_last_successful_update.replace("Z", "+00:00")).astimezone(PT).date()
    end = min(last - timedelta(days=1), cutoff)
    if end < start:
        return None
    return {"from": start.isoformat(), "through": end.isoformat()}


# 常见卡种的简称（只按公开的产品名，不含尾号）；本人可用 LEDGER_CARD_NICKNAMES 按尾号指定
CARD_PRODUCTS = (
    (r"sapphire\s+preferred", "CSP"), (r"sapphire\s+reserve", "CSR"), (r"freedom\s+unlimited", "CFU"),
    (r"freedom\s+flex", "CFF"), (r"freedom", "CF"), (r"prime\s+visa|amazon", "Amazon"),
    (r"customized\s+cash", "BoA CCR"), (r"unlimited\s+cash", "BoA UCR"), (r"travel\s+rewards", "BoA TR"),
    (r"premium\s+rewards", "BoA PR"), (r"blue\s+cash\s+preferred", "BCP"), (r"blue\s+cash\s+everyday", "BCE"),
    (r"gold\s+card|american express gold", "Amex Gold"), (r"platinum\s+card", "Amex Plat"),
    (r"venture\s*x", "Venture X"), (r"savor", "Savor"), (r"double\s+cash", "Double Cash"),
)


def parse_card_nicknames(raw: str | None) -> dict[str, str]:
    out = {}
    for item in (raw or "").split(";"):
        mask, sep, nick = item.partition("=")
        if sep and mask.strip()[-4:] and nick.strip():
            out[mask.strip()[-4:]] = nick.strip()[:20]
    return out


BANK_SHORT = ((r"bank of america|\bboa\b", "BOA"), (r"chase", "Chase"), (r"wells fargo", "Wells Fargo"),
              (r"citi", "Citi"), (r"capital one", "Capital One"), (r"american express|\bamex\b", "Amex"),
              (r"discover", "Discover"), (r"\bally\b", "Ally"), (r"marcus", "Marcus"), (r"schwab", "Schwab"))
DEPOSIT_KIND = {"checking": "Checking", "savings": "Savings", "money market": "Money Market", "cd": "CD",
                "hsa": "HSA", "cash management": "Cash"}


def bank_short(institution: str | None) -> str | None:
    if not institution or institution == "Plaid 机构":
        return None
    return next((short for pattern, short in BANK_SHORT if re.search(pattern, institution, re.IGNORECASE)), institution)


def account_label(name: str, mask: str | None, nicknames: dict[str, str] | None = None,
                  institution: str | None = None, subtype: str | None = None) -> str:
    """账户显示名：本人指定的简称 > 常见卡种简称 > 银行 + 账户类型（如 “Chase Savings”）> 正式名称。
    信用卡附尾号，例如 “CSP · 2515”；存款账户同名时由调用方再附尾号区分。"""
    nick = (nicknames or {}).get(mask or "")
    deposit = DEPOSIT_KIND.get((subtype or "").lower())
    if nick is None and deposit and bank_short(institution):
        return f"{bank_short(institution)} {deposit}"
    if nick is None:
        nick = next((short for pattern, short in CARD_PRODUCTS if re.search(pattern, name or "", re.IGNORECASE)), None)
    if nick:
        return f"{nick} · {mask}" if mask else nick
    return f"{name} · 尾号 {mask}" if mask else name


def _read_at(value: datetime | None) -> str | None:
    """银行没给余额时间时，用 App 上次从 Plaid 读到这笔余额的时间（Plaid 的 current 余额是读取时的值）。"""
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _disambiguate(accounts: list[dict], masks: dict) -> None:
    """同一家银行有两个同名账户（例如两个 Chase Checking）时附上尾号区分。"""
    seen: dict[str, int] = {}
    for a in accounts:
        seen[a["label"]] = seen.get(a["label"], 0) + 1
    for a in accounts:
        if seen[a["label"]] > 1 and masks.get(a["id"]) and masks[a["id"]] not in a["label"]:
            a["label"] = f"{a['label']} · {masks[a['id']]}"


def build_connected_raw(db: Session, user_id: str, settings: Settings, now: datetime, allow_empty: bool = False) -> dict | None:
    conns = db.scalars(select(SourceConnection).where(
        SourceConnection.user_id == user_id, SourceConnection.source_kind == "plaid")
        .order_by(SourceConnection.id)).all()
    if not conns and not allow_empty:
        return None
    cutoff = now.astimezone(PT).date() - timedelta(days=1)
    nicknames = parse_card_nicknames(getattr(settings.for_user(user_id), "ledger_card_nicknames", None))
    connections, transactions = [], []
    for c in conns:
        accounts, masks = [], {}
        for a in db.scalars(select(PlaidAccount).where(PlaidAccount.connection_id == c.id).order_by(PlaidAccount.account_id)):
            masks[a.account_id] = a.mask
            kind, convention = ACCOUNT_KIND.get(a.type, ("other_asset", "asset_positive"))
            usd = (a.iso_currency_code or "USD") == "USD"
            label = account_label(a.name, a.mask, nicknames, c.institution, a.subtype)
            accounts.append({"id": a.account_id, "label": label, "kind": kind, "balanceConvention": convention,
                             "sourceBalanceCents": a.current_cents if usd else None,
                             **({"creditLimitCents": a.limit_cents} if usd and kind == "credit_card" and a.limit_cents else {}),
                             "balanceAsOf": a.last_updated_datetime or _read_at(a.updated_at),
                             **({} if a.last_updated_datetime else {"balanceAsOfIsReadTime": True})})
        _disambiguate(accounts, masks)
        known = {a["id"] for a in accounts}
        spending_accounts = {a["id"] for a in accounts if a["kind"] in ("cash", "credit_card")}
        first_seen: dict[str, date] = {}
        for t in active_transactions(db, c.id):
            if t.get("account_id") in known:
                transactions.append(to_ledger_transaction(t, trust_datetime=settings.plaid_trust_datetime))
                if t.get("date") and t["account_id"] in spending_accounts:
                    d0 = date.fromisoformat(t["date"])
                    first_seen[t["account_id"]] = min(first_seen.get(t["account_id"], d0), d0)
        # 覆盖起点：这家银行各现金/信用卡账户中最早一笔交易的日期。Plaid 对同一连接下的所有账户回填同样长的历史，
        # 某张卡更晚才出现交易，说明它当时没有使用（例如新卡），不代表数据缺失；贷款账户不计。
        earliest = min(first_seen.values()) if first_seen else None
        status = c.status if c.status in ("ready", "partial", "syncing", "stale", "reauth_required", "failed", "unavailable") else "ready"
        connections.append({
            "id": c.id, "institution": c.institution, "status": status, "coverage": coverage_for(c, cutoff, earliest),
            "transactionSourceUpdatedAt": c.transactions_last_successful_update,
            "appLastSuccessfulReadAt": c.app_last_successful_read_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            if c.app_last_successful_read_at else None,
            "canRequestUpdate": bool(c.can_request_update), "accounts": accounts,
        })
    transactions.sort(key=lambda t: t["id"])
    return {"sourceMode": "connected", "rulesVersion": Rules().version, "cutoff": cutoff.isoformat(),
            "includesPartialToday": False, "canAskGpt": False, "connections": connections,
            "transactions": transactions, "subscriptions": []}


def publish_connected(db: Session, user_id: str, settings: Settings, rules: Rules, now: datetime, allow_empty: bool = False,
                      initial: bool = False, raw: dict | None = None):
    """数据（交易、余额、覆盖、来源时间、截止日）不变时不发新版本。
    注：appLastSuccessfulReadAt 记录的是该版本数据首次取得的时间，之后内容相同的读取只记在连接与作业上。"""
    # raw 可由调用方传入（同一次同步里已经读过全部交易，就不再读第二遍）
    raw = raw if raw is not None else build_connected_raw(db, user_id, settings, now, allow_empty)
    if raw is None:
        return None, False
    current = latest_version(db, user_id)
    if not raw["connections"] and not initial and (current is None or current.source_mode != "connected"):
        return current, False  # 只有在已有 connected 版本时，撤销最后一个连接才发布空版本
    if initial and current is not None:
        return current, False
    # 读取时间（App 上次读取、银行没给余额时间时的余额读取时间）每次都变，不算数据变化，不触发新版本
    data_view = {**raw, "connections": [
        {**{k: v for k, v in c.items() if k != "appLastSuccessfulReadAt"},
         "accounts": [{k: v for k, v in a.items() if not (a.get("balanceAsOfIsReadTime") and k == "balanceAsOf")}
                      for a in c.get("accounts", [])]}
        for c in raw["connections"]]}
    digest = canonical_digest({**data_view, "rules": rules.fingerprint()})[:12]
    if current is not None and current.source_mode == "connected" and current.id.endswith(digest):
        return current, False
    raw["version"] = f"connected-{raw['cutoff']}-{digest}"
    existing = db.get(LedgerVersion, raw["version"])
    if existing is not None and existing.user_id == user_id:
        # 数据与一个已有版本相同（例如重新授权后恢复）：沿用该版本，读取时间保持其首次取得的时间
        return existing, repoint_latest(db, user_id, existing)
    ensure_user(db, user_id, "owner")
    return publish_snapshot(db, user_id, snapshot_from_dict(raw), rules, settings.version_retention)


def wait_until_ready(SessionMaker, settings, job_factory: Callable[[], str], attempts: int = 6, delay: float = 5.0,
                     client: PlaidClient | None = None) -> list[str]:
    """CLI 用：首批交易尚未就绪（NOT_READY）时间隔重试同步。返回每次作业状态。"""
    statuses = []
    for i in range(attempts):
        job_id = job_factory()
        statuses.append(run_job(SessionMaker, settings, job_id, client=client))
        with SessionMaker() as db:
            job = db.get(SyncJob, job_id)
            conn = db.get(SourceConnection, job.connection_id)
            if statuses[-1] == "failed" or conn.transactions_update_status not in (None, "NOT_READY"):
                return statuses
        time.sleep(delay)
    return statuses
