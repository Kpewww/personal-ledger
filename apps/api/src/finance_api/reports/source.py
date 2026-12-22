"""报告草稿的数据来源：按报告期末截止重新计算一份看板（不改动“最新版本”）。"""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import DEMO_SNAPSHOT, Settings
from ..db.models import SourceConnection
from ..ledger.model import Snapshot, snapshot_from_dict
from ..store import canonical_digest, latest_version
from .periods import Period


class SourceGap(Exception):
    """数据不足以生成该期草稿（作业标为 check_failed，说明原因）。"""


def has_plaid(db: Session, user_id: str) -> bool:
    return db.scalars(select(SourceConnection.id).where(
        SourceConnection.user_id == user_id, SourceConnection.source_kind == "plaid")).first() is not None


def load_snapshot(db: Session, user_id: str, settings: Settings, period: Period, now: datetime) -> Snapshot:
    if has_plaid(db, user_id):
        from ..plaid_service import build_connected_raw
        raw = build_connected_raw(db, user_id, settings, now)
        if raw is None:
            raise SourceGap("没有已连接的银行。")
        if period.end.isoformat() > raw["cutoff"]:
            raise SourceGap(f"数据截至 {raw['cutoff']}，报告截止日 {period.end.isoformat()} 还没过完。")
        raw["cutoff"] = period.end.isoformat()
        data_view = {**raw, "connections": [{k: v for k, v in c.items() if k != "appLastSuccessfulReadAt"} for c in raw["connections"]]}
        raw["version"] = f"connected-{raw['cutoff']}-{canonical_digest(data_view)[:12]}"
        return snapshot_from_dict(raw)
    current = latest_version(db, user_id)
    if current is not None and current.source_mode == "demo":
        raw = json.loads(DEMO_SNAPSHOT.read_text(encoding="utf-8"))
        raw.pop("reports", None)
        if period.end.isoformat() > raw["cutoff"]:
            raise SourceGap(f"合成数据截至 {raw['cutoff']}，报告截止日 {period.end.isoformat()} 还没过完。")
        if raw["cutoff"] != period.end.isoformat():
            raw["version"] = f"{raw['version']}@{period.end.isoformat()}"
            raw["cutoff"] = period.end.isoformat()
        return snapshot_from_dict(raw)
    raise SourceGap("固定快照没有逐笔来源，请导入含这份报告的快照。")
