"""本人身份。生产只认会话 cookie；演示模式下未登录请求视为合成用户（与 tools/mock_api.py 一致）。"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy.orm import Session

from ..config import DEMO_USER_ID, Settings
from ..db.models import SessionToken, User
from .errors import ApiError

COOKIE_NAME = "finance_session"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_session(db: Session, user_id: str, ttl_hours: int) -> str:
    token = secrets.token_urlsafe(32)
    db.add(SessionToken(token_hash=hash_token(token), user_id=user_id,
                        expires_at=datetime.now(timezone.utc) + timedelta(hours=ttl_hours)))
    db.flush()
    return token


def resolve_user(request: Request, db: Session, settings: Settings) -> User:
    if settings.demo_mode:
        scenario = request.headers.get("X-Demo-Scenario")
        if scenario == "signed-out":
            raise ApiError(401, "UNAUTHENTICATED", "请先登录。")
        if scenario == "forbidden":
            raise ApiError(403, "FORBIDDEN", "当前身份无权限。")
    token = request.cookies.get(COOKIE_NAME)
    if token:
        row = db.get(SessionToken, hash_token(token))
        now = datetime.now(timezone.utc)
        if row is None or row.revoked_at is not None or _aware(row.expires_at) <= now:
            raise ApiError(401, "UNAUTHENTICATED", "登录已失效，请重新登录。")
        user = db.get(User, row.user_id)
    elif settings.demo_mode:
        user = db.get(User, DEMO_USER_ID)
        if user is None:
            raise ApiError(503, "SOURCE_UNAVAILABLE", "演示数据尚未导入，请先运行 finance-api import-demo。")
    else:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录。")
    if user is None:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录。")
    if not _allowed(user, settings, db):
        raise ApiError(403, "FORBIDDEN", "当前身份无权限。")
    return user


def _allowed(user: User, settings: Settings, db: Session | None = None) -> bool:
    if user.role == "member":
        # 邀请来的朋友：有账号且没被停用就放行（各自只能读写自己的数据）
        from ..accounts import active_member
        return db is not None and active_member(db, user.id)
    if settings.app_env == "production":
        # 生产只允许配置的本人；测试身份在生产中一律拒绝
        return user.role == "owner" and user.id in settings.allowed_user_ids
    if user.role == "test":
        return True
    return settings.owner_user_id is None or user.id == settings.owner_user_id


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
