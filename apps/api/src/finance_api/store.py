"""账本版本、冻结报告和来源连接的持久化。发布前必须核账通过。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import date, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .db.models import AuditLog, FrozenReport, LedgerVersion, SourceConnection, User
from .ledger.checks import verify
from .ledger.engine import build_dashboard
from .ledger.model import Snapshot
from .ledger.rules import Rules
from .ledger.subscriptions import build_subscriptions


class VersionConflict(Exception):
    pass


def canonical_digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def ensure_user(db: Session, user_id: str, role: str, display_name: str | None = None) -> User:
    user = db.get(User, user_id)
    if user is None:
        user = User(id=user_id, role=role, display_name=display_name or user_id)
        db.add(user)
        db.flush()
    return user


def compute(snapshot: Snapshot, rules: Rules) -> dict:
    dashboard, view = build_dashboard(snapshot, rules)
    subscriptions = build_subscriptions(view)
    checks = verify(dashboard, view)
    decisions = [
        {k: (v.isoformat() if isinstance(v, date) else v) for k, v in asdict(d).items() if k != "issue"}
        for d in view.decisions
    ]
    return {"dashboard": dashboard, "subscriptions": subscriptions, "decisions": decisions, "checks": checks}


def publish_snapshot(db: Session, user_id: str, snapshot: Snapshot, rules: Rules, retention: int = 20) -> tuple[LedgerVersion, bool]:
    """核账后原子发布一个版本并冻结其中的已验收报告。返回 (版本, 是否新建)。"""
    result = compute(snapshot, rules)
    digest = canonical_digest({"dashboard": result["dashboard"], "subscriptions": result["subscriptions"]})
    existing = db.get(LedgerVersion, snapshot.version)
    if existing is not None:
        if existing.user_id != user_id or existing.digest != digest:
            raise VersionConflict(f"版本 {snapshot.version} 已存在且内容不同；版本不可修改，请使用新版本号。")
        created = False
        version = existing
        if not existing.is_latest:  # 内容与一个旧版本完全相同（例如撤销连接后回到之前的状态）：重新指向它
            db.execute(update(LedgerVersion).where(LedgerVersion.user_id == user_id).values(is_latest=False))
            existing.is_latest = True
            db.add(AuditLog(user_id=user_id, action="ledger.repoint", detail={"version": existing.id}))
    else:
        db.execute(update(LedgerVersion).where(LedgerVersion.user_id == user_id).values(is_latest=False))
        version = LedgerVersion(
            id=snapshot.version, user_id=user_id, source_mode=snapshot.source_mode,
            rules_version=snapshot.rules_version, cutoff=snapshot.cutoff, digest=digest,
            dashboard=result["dashboard"], subscriptions=result["subscriptions"],
            decisions=result["decisions"], checks=result["checks"], is_latest=True,
        )
        db.add(version)
        created = True
    kind = "demo" if snapshot.source_mode == "demo" else "snapshot"
    for c in snapshot.connections:
        row = db.get(SourceConnection, c.id)
        if row is None:
            db.add(SourceConnection(id=c.id, user_id=user_id, institution=c.institution,
                                    source_kind=kind, can_request_update=c.can_request_update))
        elif row.user_id == user_id:
            row.institution, row.can_request_update = c.institution, c.can_request_update
    for meta in snapshot.reports:
        if db.get(FrozenReport, meta.id) is not None:
            continue  # 冻结报告不可覆盖；修订必须使用新 ID
        totals = result["dashboard"]["week" if meta.kind == "weekly" else "month"]
        header = {"id": meta.id, "kind": meta.kind, "period": totals["period"], "revision": meta.revision,
                  "version": snapshot.version, "approvedAt": meta.approved_at}
        body = {"header": header, "dashboard": result["dashboard"], "subscriptions": result["subscriptions"],
                "highlights": list(meta.highlights), "extraSections": list(meta.extra_sections)}
        db.add(FrozenReport(
            id=meta.id, user_id=user_id, kind=meta.kind, revision=meta.revision, version=snapshot.version,
            period_from=date.fromisoformat(totals["period"]["from"]),
            period_through=date.fromisoformat(totals["period"]["through"]),
            approved_at=datetime.fromisoformat(meta.approved_at.replace("Z", "+00:00")), body=body,
        ))
    if created:
        db.add(AuditLog(user_id=user_id, action="ledger.publish",
                        detail={"version": snapshot.version, "sourceMode": snapshot.source_mode, "checks": result["checks"]}))
        db.flush()
        prune_versions(db, user_id, retention)
    db.flush()
    return version, created


def repoint_latest(db: Session, user_id: str, version: LedgerVersion) -> bool:
    """把一个已存在的版本设为最新；返回最新版本是否因此改变。"""
    if version.is_latest:
        return False
    db.execute(update(LedgerVersion).where(LedgerVersion.user_id == user_id).values(is_latest=False))
    version.is_latest = True
    db.add(AuditLog(user_id=user_id, action="ledger.repoint", detail={"version": version.id}))
    db.flush()
    return True


def prune_versions(db: Session, user_id: str, retention: int) -> None:
    rows = db.scalars(
        select(LedgerVersion).where(LedgerVersion.user_id == user_id).order_by(LedgerVersion.created_at.desc())
    ).all()
    for row in rows[retention:]:
        if not row.is_latest:
            db.delete(row)


def latest_version(db: Session, user_id: str) -> LedgerVersion | None:
    return db.scalars(select(LedgerVersion).where(LedgerVersion.user_id == user_id, LedgerVersion.is_latest)).first()


def get_version(db: Session, user_id: str, version_id: str) -> LedgerVersion | None:
    row = db.get(LedgerVersion, version_id)
    return row if row is not None and row.user_id == user_id else None


def list_reports(db: Session, user_id: str) -> list[FrozenReport]:
    return db.scalars(
        select(FrozenReport).where(FrozenReport.user_id == user_id)
        .order_by(FrozenReport.period_through.desc(), FrozenReport.revision.desc(), FrozenReport.approved_at.desc())
    ).all()
