"""持久化模型。SQLite（本地默认）与 PostgreSQL（建议生产）共用同一套迁移。

银行 access token 只以加密密文保存（connections.access_token_enc），密钥来自环境变量 TOKEN_ENCRYPTION_KEY。
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(16))  # owner | test
    email: Mapped[str | None] = mapped_column(String(254), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SessionToken(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginToken(Base):
    """邮箱登录链接的一次性令牌。只存 SHA-256。"""
    __tablename__ = "login_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginRequest(Base):
    """登录链接请求记录（邮箱只存哈希），用于不区分邮箱是否被允许的统一限频。"""
    __tablename__ = "login_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email_hash: Mapped[str] = mapped_column(String(64), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class SourceConnection(Base):
    __tablename__ = "connections"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    institution: Mapped[str] = mapped_column(String(200))
    source_kind: Mapped[str] = mapped_column(String(32))  # demo | snapshot | plaid
    can_request_update: Mapped[bool] = mapped_column(Boolean, default=False)
    # 以下仅 Plaid 连接使用。access token 只以 TokenVault 加密后的密文保存。
    plaid_env: Mapped[str | None] = mapped_column(String(16), nullable=True)
    item_id: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    institution_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    access_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="ready")
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    linked_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    days_requested: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transactions_update_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    transactions_last_successful_update: Mapped[str | None] = mapped_column(String(40), nullable=True)
    transactions_last_failed_update: Mapped[str | None] = mapped_column(String(40), nullable=True)
    app_last_successful_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class LedgerVersion(Base):
    """一个原子发布的看板版本。内容不可修改；被回收后客户端收到 409 VERSION_EXPIRED。"""
    __tablename__ = "ledger_versions"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    source_mode: Mapped[str] = mapped_column(String(32))
    rules_version: Mapped[str] = mapped_column(String(32))
    cutoff: Mapped[date] = mapped_column(Date)
    digest: Mapped[str] = mapped_column(String(64))
    # 下面四列很大（逐笔判定可达数 MB）：延迟加载，用到哪列才读哪列。
    # 否则每次查“最新版本”、清理旧版本都会把整行从数据库传出来，曾经因此用完数据库的每月流量额度。
    dashboard: Mapped[dict] = mapped_column(JSON, deferred=True)
    subscriptions: Mapped[dict] = mapped_column(JSON, deferred=True)
    decisions: Mapped[list] = mapped_column(JSON, deferred=True)  # 逐笔判定依据，供核账与追溯
    checks: Mapped[list] = mapped_column(JSON, deferred=True)
    is_latest: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FrozenReport(Base):
    __tablename__ = "reports"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(Integer)
    version: Mapped[str] = mapped_column(String(128))
    period_from: Mapped[date] = mapped_column(Date)
    period_through: Mapped[date] = mapped_column(Date)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    body: Mapped[dict] = mapped_column(JSON)


class ReportJob(Base):
    """周报/月报作业：Plan 待放行 → 生成中 → 草稿 / 核账失败 → 验收冻结。每个用户每期只有一项。"""
    __tablename__ = "report_jobs"
    __table_args__ = (UniqueConstraint("user_id", "kind", "period_from", "period_through"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    period_from: Mapped[date] = mapped_column(Date)
    period_through: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16))
    plan: Mapped[dict] = mapped_column(JSON)
    draft: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # 契约 ReportJobDraft
    body: Mapped[dict | None] = mapped_column(JSON, nullable=True)   # 冻结时写入报告的看板、订阅与重点
    report_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorized_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SyncJob(Base):
    __tablename__ = "sync_jobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    connection_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(16), default="refresh")  # refresh：请银行更新；pull：只取 Plaid 已有数据
    previous_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    result_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency"
    __table_args__ = (UniqueConstraint("user_id", "route", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64))
    route: Mapped[str] = mapped_column(String(128))
    key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    body: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GeneratedAnswer(Base):
    __tablename__ = "answers"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    body: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SavedAnalysis(Base):
    __tablename__ = "saved_analyses"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    origin: Mapped[str] = mapped_column(String(16))
    body: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlaidAccount(Base):
    """/accounts/get 的最新余额（本人视角规范化在账本引擎里做）。不保存完整账号，只存尾号后 4 位用于区分同名卡。"""
    __tablename__ = "plaid_accounts"
    connection_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    mask: Mapped[str | None] = mapped_column(String(8), nullable=True)
    type: Mapped[str] = mapped_column(String(32))
    subtype: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    available_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limit_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    iso_currency_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    last_updated_datetime: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SourceTransaction(Base):
    """增量同步落地的来源交易（Plaid transactions/sync 的 added/modified/removed 结果）。"""
    __tablename__ = "source_transactions"
    connection_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SyncCursor(Base):
    __tablename__ = "sync_cursors"
    connection_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    applied_batches: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WebhookEvent(Base):
    """已处理的 webhook，用于重复投递去重。"""
    __tablename__ = "webhook_events"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MerchantLabel(Base):
    """规则识别不出的商户，由模型联网判断出的类别（或以后本人确认的类别）。按规范化商户名缓存，不重复调用。"""
    __tablename__ = "merchant_labels"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    merchant_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)  # None：模型没给出或调用失败
    dining_channel: Mapped[str | None] = mapped_column(String(16), nullable=True)
    confidence: Mapped[float] = mapped_column(default=0.0)
    source: Mapped[str] = mapped_column(String(16), default="ai")  # ai | user
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence: Mapped[str | None] = mapped_column(String(200), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class EmailEvidence(Base):
    """订单邮件里解析出的结构化证据（只存字段，不存邮件原文）。银行流水仍是金额与入账日的主事实。"""
    __tablename__ = "email_evidence"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    merchant: Mapped[str | None] = mapped_column(String(120), nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    order_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    total_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    items: Mapped[list] = mapped_column(JSON, default=list)  # [{name, amountCents, category, confidence}]
    status: Mapped[str] = mapped_column(String(16), default="parsed")  # parsed | not_order | failed
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvidenceToken(Base):
    """收据推送令牌：每个账号一个，只存 SHA-256。"""
    __tablename__ = "evidence_tokens"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WidgetToken(Base):
    """手机小组件的只读令牌：每个账号一个，只存 SHA-256，只能读看板摘要。"""
    __tablename__ = "widget_tokens"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SubscriptionMark(Base):
    """本人在订阅页手动标记：stopped 已停、active 是订阅（可手动添加）、ignore 不是订阅。按规范化商户名。"""
    __tablename__ = "subscription_marks"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    merchant_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    action: Mapped[str] = mapped_column(String(16))
    name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    cadence: Mapped[str | None] = mapped_column(String(16), nullable=True)
    amount_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    marked_on: Mapped[date] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserPayee(Base):
    """本人在网站对话里确认的转账收款人类别（例如某人的 Zelle 是赠予）。名字只存在本人的数据库里。"""
    __tablename__ = "user_payees"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    category: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserAccount(Base):
    """邀请注册的朋友账号（role=member）。密码只存 scrypt 哈希；本人和 LOGIN_ACCOUNTS 里的账号不在这张表。"""
    __tablename__ = "user_accounts"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    invited_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)


class Invite(Base):
    """管理员生成的一次性邀请链接，只存邀请码的 SHA-256。"""
    __tablename__ = "invites"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    used_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserSetting(Base):
    """每人的设置。ai_consent：None 还没选，True 同意把交易发给 OpenAI，False 不用 AI。"""
    __tablename__ = "user_settings"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ai_consent: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra_banks: Mapped[int] = mapped_column(Integer, default=0)  # 管理员批准的额外银行名额
    # 收到订单邮件后不立即重算看板，只记这个标记；下次读看板、小组件读摘要或每日定时任务时合并重算一次
    evidence_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class AccessRequest(Base):
    """名额满了时发给管理员的申请：join（注册时朋友名额已满）或 bank（朋友想多连一家银行）。
    join 申请暂存用户名和密码哈希，批准后直接建账号；不存密码原文。"""
    __tablename__ = "access_requests"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    username: Mapped[str] = mapped_column(String(32))
    password_hash: Mapped[str | None] = mapped_column(String(200), nullable=True)
    invite_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | approved | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PasswordReset(Base):
    """管理员给朋友生成的一次性重置密码链接（24 小时内有效），只存链接码的 SHA-256。"""
    __tablename__ = "password_resets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
