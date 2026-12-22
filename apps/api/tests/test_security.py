"""安全加固回归：webhook 外呼限额、时间校验、请求体上限、连接 ID 不可预测、安全响应头。"""
import json
import time

from fastapi.testclient import TestClient

from finance_api.sources.plaid_webhook import (
    MAX_CACHED_KEYS, MAX_KEY_FETCHES_PER_MINUTE, WebhookRejected, WebhookVerifier,
)

from fake_plaid import FakePlaid, b64, ptx
from test_connections import post, setup, wait

import pytest


def forged(kid: str) -> str:
    head = b64(json.dumps({"alg": "ES256", "kid": kid}).encode())
    payload = b64(json.dumps({"iat": int(time.time()), "request_body_sha256": "0" * 64}).encode())
    return f"{head}.{payload}.{b64(b'x' * 64)}"


def test_random_kids_cannot_drive_unbounded_key_fetches():
    calls = []
    fake = FakePlaid()
    def fetch(kid):
        calls.append(kid)
        return fake.h_webhook_verification_key_get({"key_id": kid})["key"]
    v = WebhookVerifier(fetch)
    for i in range(50):
        with pytest.raises(WebhookRejected):
            v.verify(forged(f"kid-{i}"), b"{}")
    assert len(calls) == MAX_KEY_FETCHES_PER_MINUTE      # 其余直接拒绝，不再外呼
    assert len(v._cache) <= MAX_CACHED_KEYS


def test_key_fetch_failure_is_rejection_not_500():
    def boom(kid):
        raise RuntimeError("未配置 Plaid")
    with pytest.raises(WebhookRejected):
        WebhookVerifier(boom).verify(forged("k"), b"{}")


def test_future_iat_rejected():
    fake = FakePlaid()
    v = WebhookVerifier(lambda kid: fake.h_webhook_verification_key_get({"key_id": kid})["key"])
    body = b'{"x":1}'
    with pytest.raises(WebhookRejected):
        v.verify(fake.sign(body, iat=time.time() + 3600), body)
    v.verify(fake.sign(body), body)  # 正常的仍通过


def test_webhook_endpoint_rejects_bad_requests(tmp_path):
    app, fake, client = setup(tmp_path)
    assert client.post("/webhooks/plaid", content=b"x" * 70000, headers={"Plaid-Verification": "a.b.c"}).status_code == 400
    def chunks():
        for _ in range(100):
            yield b"x" * 1000
    assert client.post("/webhooks/plaid", content=chunks()).status_code == 400   # 无 Content-Length 的分块请求
    signed_list = b"[1,2]"
    r = client.post("/webhooks/plaid", content=signed_list, headers={"Plaid-Verification": fake.sign(signed_list)})
    assert r.status_code == 400


def test_api_body_limit_applies_to_chunked_requests(tmp_path):
    app, fake, client = setup(tmp_path)
    def chunks():
        yield b'{"connectionId":"'
        for _ in range(100):
            yield b"a" * 1000
        yield b'"}'
    r = client.post("/api/v1/connections/link-token", content=chunks(),
                    headers={"Idempotency-Key": "k", "Content-Type": "application/json"})
    assert r.status_code == 400 and r.json()["code"] == "BAD_REQUEST"


def test_connection_id_not_derived_from_item_id_and_headers(tmp_path):
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 1.00, "2026-03-02")])
    r = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "a")
    cid = r.json()["connection"]["id"]
    assert fake.item_id[-12:] not in cid and len(cid) == len("plaid_") + 16
    for header, value in (("x-content-type-options", "nosniff"), ("x-frame-options", "DENY"),
                          ("referrer-policy", "no-referrer"), ("cache-control", "private, no-store")):
        assert r.headers[header] == value
    wait(client, r.json()["job"]["id"])
