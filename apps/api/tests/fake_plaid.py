"""脚本化的 Plaid 假服务（httpx.MockTransport）。只模拟本项目用到的端点和文档描述的语义；
它不能代替 Sandbox 实测，更不代表 Chase/BoA。全部数据为合成。"""
from __future__ import annotations

import base64
import hashlib
import json
import time

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from finance_api.sources.plaid_client import PlaidClient


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class FakePlaid:
    def __init__(self):
        self.access_token = "access-sandbox-SYNTHETIC-0001"
        self.item_id = "item-synthetic-0001"
        self.transactions: dict[str, dict] = {}
        self.log: list[tuple[str, int | None]] = []  # (cursor, version) 每次 sync 调用
        self.version = 0  # 每次数据变化 +1；cursor = f"v{version}"
        self.changes: dict[int, dict] = {}  # version -> {added, modified, removed}
        self.update_status = "INITIAL_UPDATE_COMPLETE"
        self.errors: dict[str, str] = {}  # path -> error_code（一次性）
        self.mutate_once = False
        self.accounts = [
            {"account_id": "acc-chk", "name": "合成支票", "type": "depository", "subtype": "checking",
             "balances": {"current": 1000.00, "available": 1000.00, "limit": None, "iso_currency_code": "USD", "last_updated_datetime": None}},
            {"account_id": "acc-card", "name": "合成信用卡", "type": "credit", "subtype": "credit card",
             "balances": {"current": 123.45, "available": 876.55, "limit": 1000, "iso_currency_code": "USD", "last_updated_datetime": None}},
        ]
        self.last_successful_update = "2026-03-07T15:00:00Z"
        self.requests: list[dict] = []
        self.used_public_tokens: set[str] = set()
        self.removed = False
        self.allow_token_reuse = False
        self.next_item_ids: list[str] = []  # Sandbox 实测：重复交换同一 public token 未被拒绝
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.kid = "kid-synthetic"

    # ---- 数据操作 ----
    def push(self, added=(), modified=(), removed=()):
        self.version += 1
        self.changes[self.version] = {"added": list(added), "modified": list(modified), "removed": list(removed)}
        for t in list(added) + list(modified):
            self.transactions[t["transaction_id"]] = t
        for tid in removed:
            self.transactions.pop(tid, None)

    # ---- HTTP ----
    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append({"path": request.url.path, "headers": dict(request.headers), "body": body})
        path = request.url.path
        if path in self.errors:
            code = self.errors.pop(path)
            return httpx.Response(400, json={"error_type": "ITEM_ERROR", "error_code": code,
                                              "error_message": "synthetic", "request_id": "req-fake"})
        fn = getattr(self, "h_" + path.strip("/").replace("/", "_"))
        return httpx.Response(200, json=fn(body))

    def h_sandbox_public_token_create(self, body):
        return {"public_token": "public-sandbox-synthetic", "request_id": "r"}

    def h_link_token_create(self, body):
        return {"link_token": "link-sandbox-synthetic", "expiration": "2026-03-07T20:00:00Z"}

    def h_item_public_token_exchange(self, body):
        reused = body["public_token"] in self.used_public_tokens and not self.allow_token_reuse
        if reused or not body["public_token"].startswith("public-"):
            raise _InvalidPublicToken()
        self.used_public_tokens.add(body["public_token"])
        if self.next_item_ids:  # 模拟同一机构再次连接产生新的 Item
            self.item_id = self.next_item_ids.pop(0)
            self.access_token = f"access-sandbox-SYNTHETIC-{self.item_id}"
        return {"access_token": self.access_token, "item_id": self.item_id}

    def h_item_get(self, body):
        assert body["access_token"] == self.access_token
        return {"item": {"item_id": self.item_id, "institution_id": "ins_109508"},
                "status": {"transactions": {"last_successful_update": self.last_successful_update, "last_failed_update": None}}}

    def h_institutions_get_by_id(self, body):
        return {"institution": {"institution_id": body["institution_id"], "name": "First Platypus Bank"}}

    def h_accounts_get(self, body):
        return {"accounts": self.accounts, "item": {"item_id": self.item_id}}

    def h_item_remove(self, body):
        assert body["access_token"] == self.access_token
        self.removed = True
        return {"request_id": "r"}

    def h_transactions_refresh(self, body):
        return {"request_id": "r"}

    def h_transactions_sync(self, body):
        cursor = body.get("cursor")
        start = 0 if cursor is None else int(cursor[1:])
        self.log.append((cursor, self.version))
        count = body.get("count", 100)
        if self.mutate_once and cursor is not None and start < self.version:
            self.mutate_once = False  # 第二页报一次分页期间数据变化
            return self._mutation()
        # 每个版本一页；has_more 表示后面还有未取的版本
        if start >= self.version:
            return {"added": [], "modified": [], "removed": [], "next_cursor": f"v{start}", "has_more": False,
                    "transactions_update_status": self.update_status}
        nxt = start + 1
        ch = self.changes[nxt]
        assert len(ch["added"]) <= count
        return {"added": ch["added"], "modified": ch["modified"],
                "removed": [{"transaction_id": r, "account_id": "acc-card"} for r in ch["removed"]],
                "next_cursor": f"v{nxt}", "has_more": nxt < self.version, "transactions_update_status": self.update_status}

    def _mutation(self):
        raise _MutationSignal()

    def h_webhook_verification_key_get(self, body):
        numbers = self.key.public_key().public_numbers()
        return {"key": {"alg": "ES256", "crv": "P-256", "kid": body["key_id"], "kty": "EC", "use": "sig",
                        "x": b64(numbers.x.to_bytes(32, "big")), "y": b64(numbers.y.to_bytes(32, "big")),
                        "created_at": 1, "expired_at": None}}

    def sign(self, body: bytes, iat: float | None = None) -> str:
        header = b64(json.dumps({"alg": "ES256", "kid": self.kid, "typ": "JWT"}).encode())
        payload = b64(json.dumps({"iat": int(iat or time.time()), "request_body_sha256": hashlib.sha256(body).hexdigest()}).encode())
        der = self.key.sign(f"{header}.{payload}".encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return f"{header}.{payload}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def client(self) -> PlaidClient:
        def transport(request):
            try:
                return self.handler(request)
            except _InvalidPublicToken:
                return httpx.Response(400, json={"error_type": "INVALID_INPUT", "error_code": "INVALID_PUBLIC_TOKEN",
                                                 "error_message": "synthetic", "request_id": "r"})
            except _MutationSignal:
                return httpx.Response(400, json={"error_type": "TRANSACTIONS_ERROR",
                                                 "error_code": "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
                                                 "error_message": "synthetic", "request_id": "r"})
        return PlaidClient("sandbox", "client-id-synthetic", "proxy-injected", transport=httpx.MockTransport(transport))


class _MutationSignal(Exception):
    pass


class _InvalidPublicToken(Exception):
    pass


def ptx(tid, amount, date, *, account="acc-card", pending=False, pending_id=None,
        detailed="FOOD_AND_DRINK_GROCERIES", name="合成超市"):
    return {"transaction_id": tid, "account_id": account, "amount": amount, "date": date, "datetime": None,
            "pending": pending, "pending_transaction_id": pending_id, "iso_currency_code": "USD",
            "merchant_name": name, "name": name, "payment_channel": "in store",
            "personal_finance_category": {"primary": detailed.split("_")[0], "detailed": detailed}}
