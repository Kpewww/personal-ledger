"""Plaid 相关的非契约路由。

- POST /webhooks/plaid：服务器到服务器，只认 Plaid 签名，不使用会话 cookie。
- /dev/plaid/link：仅 Sandbox 且非生产环境的临时 Link 测试页，调用契约端点 /api/v1/connections/*（需本人会话）。
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select

from .. import services
from ..db.models import AuditLog, SourceConnection
from ..plaid_service import REAUTH_CODES, make_client
from ..sources.plaid_client import PlaidError
from ..sources.plaid_sync import webhook_seen
from ..sources.plaid_webhook import WebhookRejected, WebhookVerifier
from .errors import NO_STORE, ApiError, read_limited

logger = logging.getLogger("finance_api.plaid")


def build_router(app) -> APIRouter:
    router = APIRouter()
    settings, Session = app.state.settings, app.state.Session

    def client():
        return app.state.plaid_client or make_client(settings)

    def verifier() -> WebhookVerifier:
        if getattr(app.state, "webhook_verifier", None) is None:
            app.state.webhook_verifier = WebhookVerifier(lambda kid: client().webhook_verification_key_get(kid)["key"])
        return app.state.webhook_verifier

    @router.post("/webhooks/plaid")
    async def plaid_webhook(request: Request):
        try:
            body = await read_limited(request)
        except ApiError:
            return JSONResponse({"code": "BAD_REQUEST", "message": "请求体过大"}, status_code=400, headers=NO_STORE)
        token = request.headers.get("Plaid-Verification")
        try:
            verifier().verify(token, body)
        except (WebhookRejected, PlaidError):
            return JSONResponse({"code": "FORBIDDEN", "message": "webhook 签名无效"}, status_code=401, headers=NO_STORE)
        try:
            event = json.loads(body)
            if not isinstance(event, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            return JSONResponse({"code": "BAD_REQUEST", "message": "请求体不是 JSON 对象"}, status_code=400, headers=NO_STORE)
        item_id, wtype, code = event.get("item_id"), event.get("webhook_type"), event.get("webhook_code")
        tasks = []
        with Session() as db:
            conn = db.scalars(select(SourceConnection).where(SourceConnection.item_id == item_id)).first()
            if conn is None:
                return JSONResponse({"ok": True, "ignored": "unknown item"}, headers=NO_STORE)
            if webhook_seen(db, conn.id, token.encode()):  # 同一签名请求的重放
                db.commit()
                return JSONResponse({"ok": True, "duplicate": True}, headers=NO_STORE)
            result = {"ok": True}
            logger.info("Plaid webhook %s/%s（连接 %s）", wtype, code, conn.id)  # 与 refresh 日志对照估计刷新耗时
            if wtype == "TRANSACTIONS" and code == "SYNC_UPDATES_AVAILABLE":
                job = services.enqueue_sync(db, conn, refresh=False)
                result["job"] = job.id
            elif wtype == "ITEM" and code in ("ERROR", "PENDING_EXPIRATION", "PENDING_DISCONNECT", "LOGIN_REPAIRED"):
                error_code = (event.get("error") or {}).get("error_code") or code
                if code == "LOGIN_REPAIRED":
                    conn.status, conn.last_error_code = "ready", None
                elif error_code in REAUTH_CODES or code != "ERROR":
                    conn.status, conn.last_error_code = "reauth_required", error_code
                else:
                    conn.status, conn.last_error_code = "failed", error_code
            db.add(AuditLog(user_id=conn.user_id, action="plaid.webhook", detail={"type": wtype, "code": code, "connection": conn.id}))
            tasks = db.info.pop("after_commit", [])
            db.commit()
        for task in tasks:
            app.state.dispatch(task)
        return JSONResponse(result, headers=NO_STORE)

    if settings.app_env == "production" or settings.plaid_env != "sandbox":
        return router

    @router.get("/dev/plaid/link", response_class=HTMLResponse)
    def link_page():
        return HTMLResponse(LINK_PAGE, headers=NO_STORE)

    return router


LINK_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sandbox Link 测试页</title>
<style>body{font:16px/1.5 system-ui;margin:24px;max-width:640px}button{font-size:16px;padding:8px 16px}pre{background:#f4f4f4;padding:12px;white-space:pre-wrap}</style>
</head><body>
<h1>Plaid Sandbox Link（临时测试页）</h1>
<p>仅 Sandbox。机构选 First Platypus Bank，账号 <code>user_good</code> / <code>pass_good</code>，或 <code>user_transactions_dynamic</code>。</p>
<button id="go">打开 Link</button>
<pre id="log">等待操作</pre>
<script src="https://cdn.plaid.com/link/v2/stable/link-initialize.js"></script>
<script>
const log = (m) => document.getElementById('log').textContent = m;
const post = async (path, body) => {
  const r = await fetch('/api/v1' + path, {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID()}, body: JSON.stringify(body)});
  const d = await r.json();
  if (!r.ok) throw new Error(d.message || ('HTTP ' + r.status));
  return d;
};
document.getElementById('go').onclick = async () => {
  try {
    const t = await post('/connections/link-token', {});
    Plaid.create({
      token: t.linkToken,
      onSuccess: async (publicToken) => {
        try {
          const j = await post('/connections/exchange', {publicToken});
          log(`已连接 ${j.connection.institution}，首次同步作业 ${j.job.id}。用 GET /api/v1/sync-jobs/${j.job.id} 查看。`);
        } catch (e) { log('交换失败：' + e.message); }
      },
      onExit: (err) => log(err ? `退出：${err.error_code}` : '已退出'),
    }).open();
  } catch (e) { log(e.message); }
};
</script></body></html>"""
