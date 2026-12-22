"""给朋友用的账号体系：邀请注册、密码哈希、AI 同意、导出与删除、管理员视图。

- 本人（OWNER_USER_ID）和 LOGIN_ACCOUNTS 里的账号保持原样：密码仍在运行环境配置里，不在本表；
  默认视为已同意 AI，不受银行数量限制，不能用“删除我的账本”。
- 邀请来的朋友是 role=member：密码只存 scrypt 哈希；首次登录自己选是否用 AI；最多连
  PLAID_MAX_ITEMS_PER_MEMBER 家银行；写简报不走 DeepSeek。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .api.errors import ApiError
from .db import models as m

USERNAME = re.compile(r"^[a-z0-9._-]{3,32}$")
MIN_PASSWORD = 10
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
DELETE_CONFIRM = "删除我的账本"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v: datetime | None) -> datetime | None:
    return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc))


def _iso(v: datetime | None) -> str | None:
    v = _aware(v)
    return None if v is None else v.isoformat().replace("+00:00", "Z")


# ---------- 密码 ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    return "scrypt$%d$%d$%d$%s$%s" % (SCRYPT["n"], SCRYPT["r"], SCRYPT["p"],
                                      base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str | None) -> bool:
    try:
        kind, n, r, p, salt, digest = (stored or "scrypt$16384$8$1$AAAA$AAAA").split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), dklen=32, n=int(n), r=int(r), p=int(p))
        return kind == "scrypt" and stored is not None and hmac.compare_digest(got, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def _check_password(password) -> str:
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= 256:
        raise ApiError(400, "BAD_REQUEST", f"密码需要至少 {MIN_PASSWORD} 个字符。")
    return password


# ---------- 身份 ----------

def is_legacy(settings, user_id: str) -> bool:
    """本人或 LOGIN_ACCOUNTS 里的账号（本人和配置里的其他账号）：保持原有行为。"""
    return settings.is_primary(user_id) or user_id in {uid for _, _, uid in settings.login_accounts}


def is_admin(settings, user_id: str) -> bool:
    return bool(settings.owner_user_id) and user_id == settings.owner_user_id


def active_member(db: Session, user_id: str) -> bool:
    acc = db.get(m.UserAccount, user_id)
    return acc is not None and not acc.disabled


def member_login(db: Session, username: str, password: str) -> str | None:
    """邀请注册的账号登录；用户名不存在时也做一次哈希，不泄露是否存在。"""
    acc = db.scalar(select(m.UserAccount).where(m.UserAccount.username == username))
    ok = verify_password(password, acc.password_hash if acc else None)
    if acc is None or not ok or acc.disabled:
        return None
    return acc.user_id


# ---------- AI 同意 ----------

def ai_allowed(db: Session | None, user_id: str, settings) -> bool:
    if db is not None:
        row = db.get(m.UserSetting, user_id)
        if row is not None and row.ai_consent is not None:
            return bool(row.ai_consent)
    return is_legacy(settings, user_id)   # 本人和配置里的账号 没有设置时保持原样：已同意；朋友没选之前视为不同意


# ---------- 邀请与注册 ----------

def _invite_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def create_invite(db: Session, admin_id: str, settings, now: datetime | None = None) -> dict:
    now = now or _now()
    code = secrets.token_urlsafe(24)
    inv = m.Invite(id="inv_" + secrets.token_hex(8), code_hash=_invite_hash(code), created_by=admin_id,
                   created_at=now, expires_at=now + timedelta(days=settings.invite_ttl_days))
    db.add(inv)
    db.add(m.AuditLog(user_id=admin_id, action="admin.invite_created", detail={"invite": inv.id}))
    db.flush()
    base = (settings.app_base_url or "").rstrip("/")
    return {"id": inv.id, "url": f"{base}/?invite={code}", "expiresAt": _iso(inv.expires_at)}


def _invite_status(inv: m.Invite, now: datetime) -> str:
    if inv.revoked_at:
        return "revoked"
    if inv.used_at:
        return "used"
    return "expired" if _aware(inv.expires_at) <= now else "open"


def list_invites(db: Session) -> dict:
    now = _now()
    rows = db.scalars(select(m.Invite).order_by(m.Invite.created_at.desc()).limit(50)).all()
    return {"invites": [{"id": r.id, "createdAt": _iso(r.created_at), "expiresAt": _iso(r.expires_at),
                         "status": _invite_status(r, now), "usedBy": r.used_by} for r in rows]}


def revoke_invite(db: Session, admin_id: str, invite_id: str) -> None:
    inv = db.get(m.Invite, invite_id)
    if inv is None:
        raise ApiError(404, "NOT_FOUND", "没有这个邀请。")
    if inv.used_at is None and inv.revoked_at is None:
        inv.revoked_at = _now()
        db.add(m.AuditLog(user_id=admin_id, action="admin.invite_revoked", detail={"invite": invite_id}))
        db.flush()


def active_members(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(m.UserAccount).where(m.UserAccount.disabled.is_(False))) or 0


def _username_taken(db: Session, username: str, settings) -> bool:
    reserved = {name.lower() for name, _, _ in settings.login_accounts}
    return (username in reserved or db.scalar(select(m.UserAccount).where(m.UserAccount.username == username)) is not None
            or db.scalar(select(m.AccessRequest).where(m.AccessRequest.username == username,
                                                       m.AccessRequest.kind == "join",
                                                       m.AccessRequest.status == "pending")) is not None)


def register(db: Session, payload: dict, settings) -> tuple[str, str]:
    """凭邀请码注册朋友账号。返回 ("user", user_id)；朋友名额已满时改为给管理员发申请，返回 ("request", 申请 id)。
    邀请码无效、过期、已用一律 401。"""
    if not isinstance(payload, dict) or set(payload) != {"invite", "username", "password"}:
        raise ApiError(400, "BAD_REQUEST", "需要 invite、username 和 password。")
    code, username = payload["invite"], payload["username"]
    if not isinstance(code, str) or not 8 <= len(code) <= 128 or not isinstance(username, str):
        raise ApiError(400, "BAD_REQUEST", "邀请码或用户名格式不对。")
    username = username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise ApiError(400, "BAD_REQUEST", "用户名需要 3–32 位，只能用小写字母、数字和 . _ -。")
    password = _check_password(payload["password"])
    now = _now()
    inv = db.scalar(select(m.Invite).where(m.Invite.code_hash == _invite_hash(code)))
    if inv is None or _invite_status(inv, now) != "open":
        raise ApiError(401, "UNAUTHENTICATED", "邀请链接无效、已过期或已经用过，请向管理员要一个新的。")
    if _username_taken(db, username, settings):
        raise ApiError(400, "BAD_REQUEST", "这个用户名已经有人用了，换一个吧。")
    if active_members(db) >= settings.max_members:
        req = m.AccessRequest(id="req_" + secrets.token_hex(8), kind="join", username=username,
                              password_hash=hash_password(password), invite_id=inv.id, status="pending", created_at=now)
        inv.used_at, inv.used_by = now, req.id
        db.add(req)
        db.add(m.AuditLog(user_id=None, action="request.join", detail={"request": req.id}))
        db.flush()
        return "request", req.id
    return "user", _create_member(db, username, hash_password(password), inv, now)


def _create_member(db: Session, username: str, password_hash: str, inv: m.Invite | None, now: datetime) -> str:
    user_id = "m_" + secrets.token_hex(6)
    db.add(m.User(id=user_id, role="member", display_name=username))
    db.flush()
    db.add(m.UserAccount(user_id=user_id, username=username, password_hash=password_hash,
                         created_at=now, invited_by=inv.created_by if inv else None, disabled=False))
    db.add(m.UserSetting(user_id=user_id, ai_consent=None, extra_banks=0))
    if inv is not None:
        inv.used_at, inv.used_by = now, user_id
    db.add(m.AuditLog(user_id=user_id, action="session.registered", detail={"invite": inv.id if inv else None}))
    db.flush()
    return user_id


# ---------- 本人 ----------

def bank_limit(settings, user, db: Session | None = None) -> int | None:
    """朋友能连几家银行：默认上限 + 管理员批准的额外名额；本人和配置里的账号 不限（None）。"""
    if user.role != "member":
        return None
    row = db.get(m.UserSetting, user.id) if db is not None else None
    return settings.plaid_max_items_per_member + (row.extra_banks or 0 if row is not None else 0)


def banks_total(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(m.SourceConnection).where(
        m.SourceConnection.source_kind == "plaid")) or 0


def banks_used(db: Session, user_id: str) -> int:
    return db.scalar(select(func.count()).select_from(m.SourceConnection).where(
        m.SourceConnection.user_id == user_id, m.SourceConnection.source_kind == "plaid")) or 0


def me(db: Session, user, settings) -> dict:
    acc = db.get(m.UserAccount, user.id)
    row = db.get(m.UserSetting, user.id)
    consent = row.ai_consent if row is not None else (True if is_legacy(settings, user.id) else None)
    username = acc.username if acc else next((n for n, _, uid in settings.login_accounts if uid == user.id),
                                             user.display_name or user.id)
    return {"userId": user.id, "username": username, "role": "member" if user.role == "member" else "owner",
            "isAdmin": is_admin(settings, user.id), "aiConsent": consent, "canChangePassword": acc is not None,
            "bankLimit": bank_limit(settings, user, db), "banksUsed": banks_used(db, user.id),
            "pendingRequests": [r.kind for r in db.scalars(select(m.AccessRequest).where(
                m.AccessRequest.user_id == user.id, m.AccessRequest.status == "pending"))]}


def update_settings(db: Session, user, payload: dict, settings) -> dict:
    if not isinstance(payload, dict) or set(payload) != {"aiConsent"} or not isinstance(payload["aiConsent"], bool):
        raise ApiError(400, "BAD_REQUEST", "只接受 aiConsent（true 或 false）。")
    row = db.get(m.UserSetting, user.id) or m.UserSetting(user_id=user.id)
    row.ai_consent, row.consent_at = payload["aiConsent"], _now()
    db.add(row)
    db.add(m.AuditLog(user_id=user.id, action="settings.ai_consent", detail={"aiConsent": payload["aiConsent"]}))
    db.flush()
    return me(db, user, settings)


def change_password(db: Session, user, payload: dict) -> None:
    acc = db.get(m.UserAccount, user.id)
    if acc is None:
        raise ApiError(409, "INVALID_STATE", "这个账号的密码由管理员在 Vercel 里管理，不能在网页上改。")
    if not isinstance(payload, dict) or set(payload) != {"current", "new"} or not isinstance(payload["current"], str):
        raise ApiError(400, "BAD_REQUEST", "需要 current 和 new。")
    new = _check_password(payload["new"])
    if not verify_password(payload["current"], acc.password_hash):
        raise ApiError(401, "UNAUTHENTICATED", "当前密码不对。")
    acc.password_hash = hash_password(new)
    db.add(m.AuditLog(user_id=user.id, action="settings.password_changed", detail={}))
    db.flush()


def export(db: Session, user, settings) -> dict:
    """本人数据的 JSON 导出：看板、逐笔判定、订阅、本人确认的规则、收据摘要。不含任何令牌或邮件原文。"""
    from .store import latest_version
    v = latest_version(db, user.id)
    labels = db.scalars(select(m.MerchantLabel).where(m.MerchantLabel.user_id == user.id)).all()
    payees = db.scalars(select(m.UserPayee).where(m.UserPayee.user_id == user.id)).all()
    marks = db.scalars(select(m.SubscriptionMark).where(m.SubscriptionMark.user_id == user.id)).all()
    receipts = db.scalars(select(m.EmailEvidence).where(m.EmailEvidence.user_id == user.id)).all()
    conns = db.scalars(select(m.SourceConnection).where(m.SourceConnection.user_id == user.id)).all()
    return {
        "exportedAt": _iso(_now()), "user": me(db, user, settings),
        "connections": [{"id": c.id, "institution": c.institution, "status": c.status} for c in conns],
        "dashboard": v.dashboard if v else None, "subscriptions": v.subscriptions if v else None,
        "decisions": v.decisions if v else [],
        "merchantLabels": [{"merchant": r.merchant_key, "category": r.category, "diningChannel": r.dining_channel,
                            "source": r.source, "confidence": r.confidence} for r in labels],
        "payees": [{"name": r.name, "category": r.category} for r in payees],
        "subscriptionMarks": [{"key": r.merchant_key, "action": r.action, "name": r.name, "cadence": r.cadence}
                              for r in marks],
        "receipts": [{"merchant": r.merchant, "orderDate": r.order_date.isoformat() if r.order_date else None,
                      "totalCents": r.total_cents, "items": r.items} for r in receipts if r.status == "parsed"],
    }


USER_TABLES = (m.PasswordReset, m.AccessRequest, m.IdempotencyRecord, m.ReportJob, m.FrozenReport, m.SyncJob, m.GeneratedAnswer, m.SavedAnalysis, m.MerchantLabel,
               m.EmailEvidence, m.EvidenceToken, m.SubscriptionMark, m.UserPayee, m.UserSetting, m.SessionToken,
               m.LoginToken, m.LedgerVersion)


def delete_me(db: Session, user, payload: dict, settings, client=None) -> None:
    """朋友删除自己的账本：先在 Plaid 侧撤销所有银行授权，再删掉这个用户的所有数据。本人和配置里的账号 不能用。"""
    if user.role != "member" or is_legacy(settings, user.id):
        raise ApiError(403, "FORBIDDEN", "这个账号不能在网页上删除。")
    if not isinstance(payload, dict) or payload.get("confirm") != DELETE_CONFIRM:
        raise ApiError(400, "BAD_REQUEST", f"请输入“{DELETE_CONFIRM}”确认。")
    from . import connections
    for conn in db.scalars(select(m.SourceConnection).where(m.SourceConnection.user_id == user.id)).all():
        if conn.source_kind == "plaid":
            connections.remove(db, user.id, conn.id, settings, client)
        else:
            db.delete(conn)
    db.flush()
    for model in USER_TABLES:
        db.execute(delete(model).where(model.user_id == user.id))
    db.execute(delete(m.UserAccount).where(m.UserAccount.user_id == user.id))
    db.execute(delete(m.AuditLog).where(m.AuditLog.user_id == user.id))
    db.add(m.AuditLog(user_id=None, action="account.deleted", detail={}))
    db.execute(delete(m.User).where(m.User.id == user.id))
    db.flush()


# ---------- 管理员 ----------

def list_users(db: Session, settings) -> dict:
    now = _now()
    day0 = now - timedelta(days=1)
    month0 = now - timedelta(days=30)
    out = []
    for u in db.scalars(select(m.User).where(m.User.role.in_(("owner", "member"))).order_by(m.User.created_at)).all():
        acc = db.get(m.UserAccount, u.id)
        banks = banks_used(db, u.id)

        def usage(since, kind="%"):
            rows = db.scalars(select(m.AuditLog.detail).where(m.AuditLog.user_id == u.id, m.AuditLog.action.like(f"ai.{kind}"),
                                                              m.AuditLog.at >= since)).all()
            return sum(int((d or {}).get("n") or 0) for d in rows)

        from .ai_budget import KINDS, limit_for, used_today
        today = {k: {"used": used_today(db, u.id, k, now), "limit": limit_for(settings, k)} for k in KINDS}
        today_pct = max((min(100, round(100 * v["used"] / v["limit"])) for v in today.values() if v["limit"]), default=0)
        month_cap = 30 * sum(v["limit"] for v in today.values())
        month_pct = min(100, round(100 * usage(month0) / month_cap)) if month_cap else 0

        last = db.scalar(select(func.max(m.AuditLog.at)).where(m.AuditLog.user_id == u.id,
                                                              m.AuditLog.action.like("session.%login")))
        out.append({"userId": u.id, "username": acc.username if acc else u.display_name,
                    "role": "member" if u.role == "member" else "owner", "createdAt": _iso(u.created_at),
                    "disabled": bool(acc.disabled) if acc else False, "banks": banks,
                    "bankLimit": bank_limit(settings, u, db),
                    "aiConsent": me(db, u, settings)["aiConsent"], "aiUsageToday": usage(day0),
                    "aiUsage30d": usage(month0), "lastLoginAt": _iso(last),
                    "aiToday": today, "aiTodayPercent": today_pct, "aiMonthPercent": month_pct})
    return {"users": out, "activeMembers": active_members(db), "maxMembers": settings.max_members,
            "bankLimitPerMember": settings.plaid_max_items_per_member, "banksTotal": banks_total(db),
            "bankBudget": settings.plaid_item_budget}


def set_disabled(db: Session, admin_id: str, user_id: str, disabled: bool) -> None:
    acc = db.get(m.UserAccount, user_id)
    if acc is None:
        raise ApiError(404, "NOT_FOUND", "只能停用或启用邀请来的朋友账号。")
    acc.disabled = disabled
    if disabled:
        db.execute(delete(m.SessionToken).where(m.SessionToken.user_id == user_id))
    db.add(m.AuditLog(user_id=admin_id, action="admin.user_disabled" if disabled else "admin.user_enabled",
                      detail={"user": user_id}))
    db.flush()


# ---------- 申请（名额满了） ----------

def _request_view(r: m.AccessRequest) -> dict:
    return {"id": r.id, "kind": r.kind, "username": r.username, "userId": r.user_id, "note": r.note,
            "status": r.status, "createdAt": _iso(r.created_at), "decidedAt": _iso(r.decided_at)}


def create_request(db: Session, user, payload: dict, settings) -> dict:
    """朋友申请多连一家银行（目前只有 bank 一种；注册时名额满了会自动生成 join 申请）。"""
    if not isinstance(payload, dict) or set(payload) - {"kind", "note"} or payload.get("kind") != "bank":
        raise ApiError(400, "BAD_REQUEST", "只接受 kind=bank 和可选的 note。")
    note = payload.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise ApiError(400, "BAD_REQUEST", "备注最多 300 字。")
    if user.role != "member":
        raise ApiError(400, "BAD_REQUEST", "你的账号没有银行数量限制。")
    pending = db.scalar(select(m.AccessRequest).where(m.AccessRequest.user_id == user.id, m.AccessRequest.kind == "bank",
                                                      m.AccessRequest.status == "pending"))
    if pending is not None:
        return _request_view(pending)
    acc = db.get(m.UserAccount, user.id)
    req = m.AccessRequest(id="req_" + secrets.token_hex(8), kind="bank", user_id=user.id,
                          username=acc.username if acc else user.id, note=(note or "").strip() or None,
                          status="pending", created_at=_now())
    db.add(req)
    db.add(m.AuditLog(user_id=user.id, action="request.bank", detail={"request": req.id}))
    db.flush()
    return _request_view(req)


def list_requests(db: Session) -> dict:
    rows = db.scalars(select(m.AccessRequest).order_by(m.AccessRequest.created_at.desc()).limit(50)).all()
    return {"requests": [_request_view(r) for r in rows]}


def decide_request(db: Session, admin_id: str, request_id: str, approve: bool) -> dict:
    req = db.get(m.AccessRequest, request_id)
    if req is None:
        raise ApiError(404, "NOT_FOUND", "没有这个申请。")
    if req.status != "pending":
        raise ApiError(409, "INVALID_STATE", "这个申请已经处理过了。")
    now = _now()
    if approve and req.kind == "join":
        if db.scalar(select(m.UserAccount).where(m.UserAccount.username == req.username)) is not None:
            raise ApiError(409, "INVALID_STATE", "这个用户名已经被占用，无法批准。")
        inv = db.get(m.Invite, req.invite_id) if req.invite_id else None
        req.user_id = _create_member(db, req.username, req.password_hash, None, now)
        if inv is not None:
            inv.used_by = req.user_id
    elif approve and req.kind == "bank":
        row = db.get(m.UserSetting, req.user_id) or m.UserSetting(user_id=req.user_id, extra_banks=0)
        row.extra_banks = (row.extra_banks or 0) + 1
        db.add(row)
    req.status, req.decided_at, req.password_hash = ("approved" if approve else "rejected"), now, None
    db.add(m.AuditLog(user_id=admin_id, action=f"admin.request_{req.status}", detail={"request": req.id, "kind": req.kind}))
    db.flush()
    return _request_view(req)


# ---------- 单独设银行上限、重置密码 ----------

def set_bank_limit(db: Session, admin_id: str, user_id: str, payload: dict, settings) -> None:
    acc = db.get(m.UserAccount, user_id)
    if acc is None:
        raise ApiError(404, "NOT_FOUND", "只能给邀请来的朋友设银行上限。")
    limit = payload.get("limit") if isinstance(payload, dict) and set(payload) == {"limit"} else None
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 20:
        raise ApiError(400, "BAD_REQUEST", "limit 需要是 0–20 的整数。")
    row = db.get(m.UserSetting, user_id) or m.UserSetting(user_id=user_id)
    row.extra_banks = limit - settings.plaid_max_items_per_member
    db.add(row)
    db.add(m.AuditLog(user_id=admin_id, action="admin.bank_limit", detail={"user": user_id, "limit": limit}))
    db.flush()


RESET_TTL = timedelta(hours=24)


def create_reset_link(db: Session, admin_id: str, user_id: str, settings) -> dict:
    if db.get(m.UserAccount, user_id) is None:
        raise ApiError(404, "NOT_FOUND", "只能给邀请来的朋友重置密码；本人和配置里的账号 的密码在 Vercel 里管理。")
    now = _now()
    for old in db.scalars(select(m.PasswordReset).where(m.PasswordReset.user_id == user_id,
                                                       m.PasswordReset.used_at.is_(None))):
        old.used_at = now   # 再生成时旧链接作废
    code = secrets.token_urlsafe(24)
    row = m.PasswordReset(id="pr_" + secrets.token_hex(8), code_hash=_invite_hash(code), user_id=user_id,
                          created_by=admin_id, created_at=now, expires_at=now + RESET_TTL)
    db.add(row)
    db.add(m.AuditLog(user_id=admin_id, action="admin.reset_link", detail={"user": user_id}))
    db.flush()
    return {"url": f"{(settings.app_base_url or '').rstrip('/')}/?reset={code}", "expiresAt": _iso(row.expires_at)}


def reset_password(db: Session, payload: dict) -> str:
    """凭重置链接设新密码，撤销旧会话，返回 user_id。链接无效、过期或用过一律 401。"""
    if not isinstance(payload, dict) or set(payload) != {"code", "password"} or not isinstance(payload["code"], str):
        raise ApiError(400, "BAD_REQUEST", "需要 code 和 password。")
    password = _check_password(payload["password"])
    now = _now()
    row = db.scalar(select(m.PasswordReset).where(m.PasswordReset.code_hash == _invite_hash(payload["code"])))
    acc = db.get(m.UserAccount, row.user_id) if row is not None else None
    if row is None or row.used_at is not None or _aware(row.expires_at) <= now or acc is None or acc.disabled:
        raise ApiError(401, "UNAUTHENTICATED", "重置链接无效、已过期或已经用过，请向管理员要一个新的。")
    acc.password_hash = hash_password(password)
    row.used_at = now
    db.execute(delete(m.SessionToken).where(m.SessionToken.user_id == acc.user_id))
    db.add(m.AuditLog(user_id=acc.user_id, action="session.password_reset", detail={}))
    db.flush()
    return acc.user_id
