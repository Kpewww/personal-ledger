"""Plaid HTTP 客户端（只含本项目用到的端点）。

凭据走请求头 PLAID-CLIENT-ID / PLAID-SECRET，不写进请求体，也不进日志。
在云端开发容器里，PLAID-SECRET 由网络代理注入，进程里只放占位值。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from .plaid_sync import MUTATION_ERROR, MutationDuringPagination

BASE_URLS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}
API_VERSION = "2020-09-14"


@dataclass
class PlaidError(Exception):
    status: int
    error_type: str | None
    error_code: str | None
    message: str
    request_id: str | None = None

    def __str__(self) -> str:  # 不含任何凭据或 token
        return f"Plaid {self.error_type}/{self.error_code} (HTTP {self.status}, request {self.request_id}): {self.message}"


class PlaidClient:
    def __init__(self, env: str, client_id: str, secret: str, transport: httpx.BaseTransport | None = None,
                 timeout: float = 30.0):
        if env not in BASE_URLS:
            raise ValueError(f"未知 PLAID_ENV {env!r}")
        if not client_id or not secret:
            raise ValueError("缺少 PLAID_CLIENT_ID 或 PLAID_SECRET")
        self.env = env
        self._http = httpx.Client(
            base_url=BASE_URLS[env], transport=transport, timeout=timeout,
            headers={"PLAID-CLIENT-ID": client_id, "PLAID-SECRET": secret,
                     "Plaid-Version": API_VERSION, "Content-Type": "application/json"},
        )

    def close(self):
        self._http.close()

    def _post(self, path: str, body: dict[str, Any]) -> dict:
        response = self._http.post(path, json=body)
        try:
            data = response.json()
        except ValueError:
            raise PlaidError(response.status_code, None, None, "非 JSON 响应")
        if response.status_code >= 400 or data.get("error_code"):
            raise PlaidError(response.status_code, data.get("error_type"), data.get("error_code"),
                             data.get("error_message") or "Plaid 请求失败", data.get("request_id"))
        return data

    # ---- Link ----
    def link_token_create(self, client_user_id: str, *, webhook: str | None, days_requested: int,
                          redirect_uri: str | None = None, access_token: str | None = None) -> dict:
        body: dict[str, Any] = {
            "client_name": "个人资产简报",
            "language": "en",
            "country_codes": ["US"],
            "user": {"client_user_id": client_user_id},
        }
        if access_token:  # update mode：重授权，不再指定产品
            body["access_token"] = access_token
        else:
            body["products"] = ["transactions"]
            body["transactions"] = {"days_requested": days_requested}
        if webhook:
            body["webhook"] = webhook
        if redirect_uri:
            body["redirect_uri"] = redirect_uri
        return self._post("/link/token/create", body)

    def item_public_token_exchange(self, public_token: str) -> dict:
        return self._post("/item/public_token/exchange", {"public_token": public_token})

    # ---- 数据 ----
    def transactions_sync(self, access_token: str, cursor: str | None, count: int) -> dict:
        body: dict[str, Any] = {"access_token": access_token, "count": count}
        if cursor:
            body["cursor"] = cursor
        try:
            return self._post("/transactions/sync", body)
        except PlaidError as error:
            if error.error_code == MUTATION_ERROR:
                raise MutationDuringPagination() from error
            raise

    def accounts_get(self, access_token: str) -> dict:
        return self._post("/accounts/get", {"access_token": access_token})

    def item_get(self, access_token: str) -> dict:
        return self._post("/item/get", {"access_token": access_token})

    def transactions_refresh(self, access_token: str) -> dict:
        return self._post("/transactions/refresh", {"access_token": access_token})

    def item_remove(self, access_token: str) -> dict:
        return self._post("/item/remove", {"access_token": access_token})

    def institution_get(self, institution_id: str) -> dict:
        return self._post("/institutions/get_by_id", {"institution_id": institution_id, "country_codes": ["US"]})

    def webhook_verification_key_get(self, key_id: str) -> dict:
        return self._post("/webhook_verification_key/get", {"key_id": key_id})

    # ---- 仅 Sandbox ----
    def sandbox_public_token_create(self, institution_id: str, *, username: str | None, password: str | None,
                                    webhook: str | None, days_requested: int) -> dict:
        self._require_sandbox()
        options: dict[str, Any] = {"transactions": {"days_requested": days_requested}}
        if username:
            options["override_username"] = username
            options["override_password"] = password or "pass_good"
        if webhook:
            options["webhook"] = webhook
        return self._post("/sandbox/public_token/create", {
            "institution_id": institution_id, "initial_products": ["transactions"], "options": options})

    def sandbox_item_fire_webhook(self, access_token: str, webhook_code: str = "SYNC_UPDATES_AVAILABLE") -> dict:
        self._require_sandbox()
        return self._post("/sandbox/item/fire_webhook", {"access_token": access_token, "webhook_code": webhook_code})

    def sandbox_item_reset_login(self, access_token: str) -> dict:
        self._require_sandbox()
        return self._post("/sandbox/item/reset_login", {"access_token": access_token})

    def _require_sandbox(self):
        if self.env != "sandbox":
            raise PlaidError(0, "CLIENT", "SANDBOX_ONLY", "该端点只允许在 Sandbox 使用")


class AccessTokenSync:
    """把 PlaidClient 适配为 plaid_sync.SyncClient（按 connection 取解密后的 token）。"""

    def __init__(self, client: PlaidClient, access_token: str):
        self.client, self.access_token = client, access_token
        self.last_page: dict | None = None

    def transactions_sync(self, connection_id: str, cursor: str | None, count: int) -> dict:
        page = self.client.transactions_sync(self.access_token, cursor, count)
        self.last_page = page
        return page
