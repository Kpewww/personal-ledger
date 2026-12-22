"""邮箱登录链接（contracts：/session/*）。

- 请求链接一律 202；只有 OWNER_EMAIL 会真的收到邮件，其他地址静默忽略（不透露账号是否存在）。
- 限频按邮箱哈希统一计数，与是否被允许无关，避免借 429 判断哪个邮箱有效。
- 令牌 32 字节随机，只存 SHA-256，15 分钟有效，一次性；用 POST 换会话，避免邮件扫描器预取用掉令牌。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .api.auth import hash_token, issue_session
from .api.errors import ApiError
from .config import DEMO_USER_ID, Settings
from .db.models import AuditLog, LoginRequest, LoginToken, SessionToken, User
from .store import ensure_user

LINK_TTL = timedelta(minutes=15)
MAX_REQUESTS_PER_EMAIL = 5      # 每 15 分钟
MAX_REQUESTS_GLOBAL = 30        # 每小时
DEMO_LOGIN_TOKEN = "demo-login-token-0123456789"   # 仅演示模式；与 contracts/examples/session.json 一致
DEMO_EMAIL = "owner@example.com"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v: datetime) -> datetime:
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def normalize_email(value) -> str:
    if not isinstance(value, str):
        raise ApiError(400, "BAD_REQUEST", "需要 email。")
    email = value.strip().lower()
    if not (3 <= len(email) <= 254) or email.count("@") != 1 or email.startswith("@") or email.endswith("@"):
        raise ApiError(400, "BAD_REQUEST", "邮箱格式不正确。")
    return email


class Mailer:
    """Resend HTTP 接口。测试可替换为假实现（app.state.mailer）。"""

    def __init__(self, api_key: str | None, sender: str):
        self.api_key, self.sender = api_key, sender

    def send(self, to: str, subject: str, text: str) -> bool:
        """发一封纯文本邮件；没配置或发送失败返回 False（不抛错，调用方只记日志）。"""
        if not self.api_key:
            return False
        try:
            response = httpx.post("https://api.resend.com/emails", timeout=15,
                                  headers={"Authorization": f"Bearer {self.api_key}"},
                                  json={"from": self.sender, "to": [to], "subject": subject, "text": text})
        except httpx.HTTPError:
            return False
        return response.status_code < 400

    def send_login_link(self, to: str, url: str) -> None:
        if not self.api_key:
            raise ApiError(503, "SOURCE_UNAVAILABLE", "登录邮件服务尚未配置。")
        text = f"点击下面的链接登录个人账本（15 分钟内有效，只能使用一次）：\n\n{url}\n\n如果不是你本人操作，忽略这封邮件即可。"
        response = httpx.post("https://api.resend.com/emails", timeout=15, headers={"Authorization": f"Bearer {self.api_key}"},
                              json={"from": self.sender, "to": [to], "subject": "个人账本登录链接", "text": text})
        if response.status_code >= 400:
            raise ApiError(503, "SOURCE_UNAVAILABLE", "登录邮件暂时无法发送，请稍后再试。")


def request_link(db: Session, payload: dict, settings: Settings, mailer: Mailer) -> dict:
    if set(payload) != {"email"}:
        raise ApiError(400, "BAD_REQUEST", "只接受 email。")
    email = normalize_email(payload["email"])
    email_hash = hashlib.sha256(email.encode()).hexdigest()
    now = _now()
    recent = db.scalar(select(func.count()).select_from(LoginRequest).where(
        LoginRequest.email_hash == email_hash, LoginRequest.at >= now - LINK_TTL))
    total = db.scalar(select(func.count()).select_from(LoginRequest).where(LoginRequest.at >= now - timedelta(hours=1)))
    if recent >= MAX_REQUESTS_PER_EMAIL or total >= MAX_REQUESTS_GLOBAL:
        raise ApiError(429, "RATE_LIMITED", "请求登录链接过于频繁，请稍后再试。")
    db.add(LoginRequest(email_hash=email_hash, at=now))
    db.flush()
    accepted = {"accepted": True, "expiresInSeconds": int(LINK_TTL.total_seconds())}
    if settings.demo_mode:
        return accepted
    owner = settings.owner_email
    if not owner or not hmac.compare_digest(email, owner):
        return accepted  # 非本人邮箱：静默忽略
    if not settings.app_base_url:
        raise ApiError(503, "SOURCE_UNAVAILABLE", "登录服务尚未配置站点地址。")
    user = _owner_user(db, settings)
    token = secrets.token_urlsafe(32)
    db.add(LoginToken(token_hash=hash_token(token), user_id=user.id, expires_at=now + LINK_TTL))
    db.add(AuditLog(user_id=user.id, action="session.link_requested", detail={}))
    db.flush()
    mailer.send_login_link(email, f"{settings.app_base_url}/?login_token={token}")
    return accepted


def _owner_user(db: Session, settings: Settings) -> User:
    user_id = settings.owner_user_id or "owner"
    user = ensure_user(db, user_id, "owner")
    if user.email != settings.owner_email:
        user.email = settings.owner_email
    return user


def verify(db: Session, payload: dict, settings: Settings) -> tuple[dict, str]:
    """返回 (SessionInfo, 会话令牌)。"""
    token = payload.get("token")
    if set(payload) != {"token"} or not isinstance(token, str) or not 16 <= len(token) <= 256:
        raise ApiError(400, "BAD_REQUEST", "令牌格式错误。")
    now = _now()
    if settings.demo_mode and token == DEMO_LOGIN_TOKEN:
        row = db.get(LoginToken, hash_token(token))
        if row is not None:
            raise ApiError(401, "UNAUTHENTICATED", "登录链接无效、已过期或已使用，请重新获取。")
        ensure_user(db, DEMO_USER_ID, "test")
        db.add(LoginToken(token_hash=hash_token(token), user_id=DEMO_USER_ID, expires_at=now, used_at=now))
        user_id, email = DEMO_USER_ID, DEMO_EMAIL
    else:
        row = db.get(LoginToken, hash_token(token))
        if row is None or row.used_at is not None or _aware(row.expires_at) <= now:
            raise ApiError(401, "UNAUTHENTICATED", "登录链接无效、已过期或已使用，请重新获取。")
        row.used_at = now
        user = db.get(User, row.user_id)
        user_id, email = user.id, user.email or ""
    session_token = issue_session(db, user_id, settings.session_ttl_hours)
    db.add(AuditLog(user_id=user_id, action="session.login", detail={}))
    db.flush()
    expires = now + timedelta(hours=settings.session_ttl_hours)
    return {"email": email, "expiresAt": expires.isoformat().replace("+00:00", "Z")}, session_token


PASSWORD_ATTEMPTS_PER_USER = 5     # 每 15 分钟
PASSWORD_ATTEMPTS_GLOBAL = 30      # 每小时
DEMO_ACCOUNT = ("demo-owner", "demo-password-synthetic")   # 仅演示模式；与 contracts/examples/session.json 一致


def password_login(db: Session, payload: dict, settings: Settings) -> tuple[dict, str]:
    """用户名密码换会话。先查配置（LOGIN_ACCOUNTS，本人和配置里的账号），再查邀请注册的朋友账号；
    用户名不存在与密码错误同样返回 401。"""
    username, password = payload.get("username"), payload.get("password")
    if (set(payload) != {"username", "password"} or not isinstance(username, str) or not isinstance(password, str)
            or not 1 <= len(username) <= 64 or not 1 <= len(password) <= 256):
        raise ApiError(400, "BAD_REQUEST", "需要 username 和 password。")
    username = username.strip().lower()
    now = _now()
    key = "pw:" + hashlib.sha256(username.encode()).hexdigest()[:61]   # 只记哈希，不记用户名
    recent = db.scalar(select(func.count()).select_from(LoginRequest).where(
        LoginRequest.email_hash == key, LoginRequest.at >= now - LINK_TTL))
    total = db.scalar(select(func.count()).select_from(LoginRequest).where(
        LoginRequest.email_hash.like("pw:%"), LoginRequest.at >= now - timedelta(hours=1)))
    if recent >= PASSWORD_ATTEMPTS_PER_USER or total >= PASSWORD_ATTEMPTS_GLOBAL:
        raise ApiError(429, "RATE_LIMITED", "尝试太多次，请稍后再试。")
    accounts = list(settings.login_accounts)
    if settings.demo_mode and not accounts:
        accounts = [(DEMO_ACCOUNT[0], DEMO_ACCOUNT[1], DEMO_USER_ID)]
    matched = None
    for name, secret, user_id in accounts:
        # 逐个做常量时间比较，不因用户名是否存在而提前返回
        ok_name = hmac.compare_digest(name.encode(), username.encode())
        ok_pass = hmac.compare_digest(secret.encode(), password.encode())
        if ok_name and ok_pass and matched is None:
            matched = user_id
    if not accounts:
        hmac.compare_digest(b"x" * 16, password.encode())
    role = "test" if matched == DEMO_USER_ID else "owner"
    if matched is None:
        # 配置里没有：再查邀请注册的朋友账号（密码是 scrypt 哈希）
        from .accounts import member_login
        matched = member_login(db, username, password)
        role = "member"
    if matched is None:
        db.add(LoginRequest(email_hash=key, at=now))
        db.flush()
        raise ApiError(401, "UNAUTHENTICATED", "用户名或密码不对。")
    user = ensure_user(db, matched, role)
    session_token = issue_session(db, matched, settings.session_ttl_hours)
    db.add(AuditLog(user_id=matched, action="session.password_login", detail={}))
    db.flush()
    expires = now + timedelta(hours=settings.session_ttl_hours)
    return {"email": user.email or username, "expiresAt": expires.isoformat().replace("+00:00", "Z")}, session_token


def session_info(db: Session, user: User, cookie_token: str | None, settings: Settings) -> dict:
    expires = None
    if cookie_token:
        row = db.get(SessionToken, hash_token(cookie_token))
        expires = _aware(row.expires_at) if row else None
    expires = expires or (_now() + timedelta(hours=settings.session_ttl_hours))
    email = user.email or (DEMO_EMAIL if user.id == DEMO_USER_ID else "")
    return {"email": email, "expiresAt": expires.isoformat().replace("+00:00", "Z")}


def end(db: Session, cookie_token: str | None) -> None:
    if cookie_token:
        row = db.get(SessionToken, hash_token(cookie_token))
        if row is not None and row.revoked_at is None:
            row.revoked_at = _now()
            db.add(AuditLog(user_id=row.user_id, action="session.logout", detail={}))
            db.flush()
