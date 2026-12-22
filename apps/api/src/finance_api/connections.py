"""连接银行（契约 /connections/*）：link token、Link 完成、撤销。

两种提供方：
- Plaid：真实（Sandbox/生产）。access token 只在服务端加密保存，响应里只有连接摘要和作业。
- 演示：仅 demo-user（合成数据测试实例）。返回 contracts/examples 中的固定样例，
  让 check_contract.py --fixture-port 能对本服务原样执行 Link 正反例；不访问任何银行。
  演示连接中 canRequestUpdate=true 的（demo-a）视作“银行授权连接”，固定快照连接（demo-b）不可重新授权。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import services
from .api.errors import ApiError
from .config import DEMO_USER_ID, Settings
from .crypto import TokenUnreadable, TokenVault
from .db.models import AuditLog, PlaidAccount, SourceConnection, SourceTransaction, SyncCursor, User, WebhookEvent
from .ai_labels import rules_for_user
from .ledger.rules import Rules, rules_from_settings
from .plaid_service import DuplicateInstitution, PlaidNotConfigured, create_link_token, exchange_public_token, make_client, publish_connected
from .sources.plaid_client import PlaidClient, PlaidError

DEMO_PUBLIC_TOKEN = "public-sandbox-demo"
DEMO_NEW_CONNECTION = ("demo-c", "示例银行 C")
INVALID_TOKEN_CODES = {"INVALID_PUBLIC_TOKEN", "INVALID_FIELD", "INVALID_INPUT"}


def _demo(user_id: str, settings: Settings) -> bool:
    return settings.demo_mode and user_id == DEMO_USER_ID


def _linkable(conn: SourceConnection) -> bool:
    return conn.source_kind == "plaid" or (conn.source_kind == "demo" and conn.can_request_update)


def _owned(db: Session, user_id: str, connection_id) -> SourceConnection:
    conn = db.get(SourceConnection, connection_id) if isinstance(connection_id, str) and connection_id else None
    if conn is None or conn.user_id != user_id:
        raise ApiError(404, "NOT_FOUND", "没有该连接。")
    return conn


def _plaid(settings: Settings, client: PlaidClient | None) -> tuple[PlaidClient, TokenVault]:
    try:
        return client or make_client(settings), TokenVault(settings.token_encryption_key)
    except (PlaidNotConfigured, RuntimeError, ValueError):
        raise ApiError(503, "SOURCE_UNAVAILABLE", "暂不能连接银行：服务端尚未配置银行连接。")


def link_token(db: Session, user_id: str, payload: dict, settings: Settings, client: PlaidClient | None) -> dict:
    if set(payload) - {"connectionId"}:
        raise ApiError(400, "BAD_REQUEST", "只接受 connectionId。")
    conn = None
    if "connectionId" in payload:
        conn = _owned(db, user_id, payload["connectionId"])
        if not _linkable(conn):
            raise ApiError(409, "UNSUPPORTED", "该连接不是银行授权连接，无法重新授权。")
    mode = "update" if conn else "create"
    if mode == "create":
        from .accounts import bank_limit, banks_used
        user = db.get(User, user_id)
        limit = bank_limit(settings, user, db) if user is not None else None
        if limit is not None and banks_used(db, user_id) >= limit:
            raise ApiError(409, "INVALID_STATE", f"这个账号最多连 {limit} 家银行。可以在“账号与隐私”里向管理员申请多一家。")
        from .accounts import banks_total
        if limit is not None and banks_total(db) >= settings.plaid_item_budget:
            raise ApiError(409, "INVALID_STATE", "账本的银行连接总名额已经用完，请在“账号与隐私”里向管理员申请。")
    if _demo(user_id, settings):
        return {"linkToken": f"link-sandbox-demo-{mode}", "expiration": "2026-03-07T20:00:00Z", "mode": mode,
                "connectionId": conn.id if conn else None, "environment": "sandbox"}
    if conn is not None and conn.source_kind != "plaid":
        raise ApiError(409, "UNSUPPORTED", "该连接不是银行授权连接，无法重新授权。")
    plaid, vault = _plaid(settings, client)
    try:
        data = plaid.link_token_create(user_id, webhook=settings.plaid_webhook_url,
                                       days_requested=settings.plaid_days_requested,
                                       redirect_uri=settings.plaid_redirect_uri,
                                       access_token=vault.decrypt(conn.access_token_enc) if conn else None)
    except PlaidError:
        raise ApiError(503, "SOURCE_UNAVAILABLE", "银行连接服务暂不可用，请稍后再试。")
    expiration = data.get("expiration") or (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
    db.add(AuditLog(user_id=user_id, action="link.token", detail={"mode": mode, "connection": conn.id if conn else None}))
    return {"linkToken": data["link_token"], "expiration": expiration.replace("+00:00", "Z"), "mode": mode,
            "connectionId": conn.id if conn else None, "environment": plaid.env}


def complete(db: Session, user_id: str, payload: dict, settings: Settings, client: PlaidClient | None) -> dict:
    keys = set(payload)
    if keys == {"publicToken"}:
        token = payload["publicToken"]
        if not isinstance(token, str) or not 1 <= len(token) <= 512:
            raise ApiError(400, "BAD_REQUEST", "publicToken 格式不正确。")
        if _demo(user_id, settings):
            conn = _demo_exchange(db, user_id, token)
        else:
            plaid, vault = _plaid(settings, client)
            if public_token_seen(db, token):  # 一次性：不依赖上游是否拒绝（Sandbox 实测会接受重复交换）
                raise ApiError(400, "BAD_REQUEST", "public token 无效、过期或已使用，请重新打开 Link。")
            try:
                conn = exchange_public_token(db, plaid, vault, settings, user_id, token)
            except PlaidError as error:
                if error.error_code in INVALID_TOKEN_CODES:
                    raise ApiError(400, "BAD_REQUEST", "public token 无效、过期或已使用，请重新打开 Link。")
                raise ApiError(503, "SOURCE_UNAVAILABLE", "银行连接服务暂不可用，请稍后再试。")
            except PermissionError:
                raise ApiError(403, "FORBIDDEN", "该银行授权属于其他用户。")
            except DuplicateInstitution as dup:
                raise ApiError(409, "UNSUPPORTED",
                               f"{dup.institution} 已经连接（{dup.connection_id}）。如需更新授权，请使用“重新连接”。")
    elif keys == {"connectionId"}:
        conn = _owned(db, user_id, payload["connectionId"])
        if not _linkable(conn):
            raise ApiError(409, "UNSUPPORTED", "该连接不是银行授权连接，无法重新授权。")
        conn.status, conn.last_error_code = "syncing", None
        db.add(AuditLog(user_id=user_id, action="link.repaired", detail={"connection": conn.id}))
    else:
        raise ApiError(400, "BAD_REQUEST", "需要 publicToken 或 connectionId 之一。")
    db.flush()
    status = conn.status
    job = services.enqueue_sync(db, conn, refresh=False)
    return {"connection": {"id": conn.id, "institution": conn.institution, "status": status}, "job": services.job_api(job)}


def public_token_seen(db: Session, token: str) -> bool:
    """记录 public token 的 SHA-256（不保存原文）。已出现过返回 True。"""
    key = "public_token:" + hashlib.sha256(token.encode()).hexdigest()
    if db.get(WebhookEvent, key) is not None:
        return True
    db.add(WebhookEvent(id=key, connection_id="-"))
    try:
        db.flush()
    except IntegrityError:  # 并发的同一 token：另一请求已登记
        db.rollback()
        return True
    return False


def _demo_exchange(db: Session, user_id: str, token: str) -> SourceConnection:
    cid, institution = DEMO_NEW_CONNECTION
    if token != DEMO_PUBLIC_TOKEN or db.get(SourceConnection, cid) is not None:
        raise ApiError(400, "BAD_REQUEST", "public token 无效、过期或已使用，请重新打开 Link。")
    conn = SourceConnection(id=cid, user_id=user_id, institution=institution, source_kind="demo",
                            can_request_update=True, status="syncing")
    db.add(conn)
    db.add(AuditLog(user_id=user_id, action="link.exchange", detail={"connection": cid, "demo": True}))
    return conn


def remove(db: Session, user_id: str, connection_id: str, settings: Settings, client: PlaidClient | None,
           now: datetime | None = None) -> None:
    conn = _owned(db, user_id, connection_id)
    if conn.source_kind == "snapshot" or (conn.source_kind == "demo" and not conn.can_request_update):
        raise ApiError(409, "UNSUPPORTED", "固定快照的连接随快照版本变化，不能单独撤销。")
    revoked = True
    if conn.source_kind == "plaid":
        plaid, vault = _plaid(settings, client)
        try:
            plaid.item_remove(vault.decrypt(conn.access_token_enc))
        except TokenUnreadable:
            # 凭据已无法解密（密钥已更换）：无法在 Plaid 侧撤销，只删除本地连接，让本人可以重新连接
            revoked = False
        except PlaidError as error:
            if error.error_code not in ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"):
                raise ApiError(503, "SOURCE_UNAVAILABLE", "暂时无法在银行侧撤销授权，连接未删除，请稍后再试。")
        for model in (PlaidAccount, SourceTransaction, SyncCursor):
            db.execute(delete(model).where(model.connection_id == conn.id))
    db.delete(conn)
    db.add(AuditLog(user_id=user_id, action="link.removed",
                    detail={"connection": connection_id, **({} if revoked else {"plaidRevoked": False})}))
    db.flush()
    if conn.source_kind == "plaid":
        publish_connected(db, user_id, settings, rules_for_user(db, user_id, settings),
                          now or datetime.now(timezone.utc), allow_empty=True)
