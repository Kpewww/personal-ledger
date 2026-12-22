"""Plaid webhook 签名校验（Plaid-Verification 头中的 ES256 JWT）。

按 Plaid 文档的步骤：
1. 解出 JWT 头，alg 必须是 ES256，取 kid；
2. 用 /webhook_verification_key/get 取该 kid 的 JWK（有上限的缓存、每分钟外呼上限；过期的 key 拒绝）；
3. 校验签名；payload.iat 不得早于 5 分钟，也不得超前 1 分钟；
4. payload.request_body_sha256 与原始请求体的 SHA-256 常量时间比较。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

MAX_AGE_SECONDS = 5 * 60
MAX_FUTURE_SKEW_SECONDS = 60
MAX_CACHED_KEYS = 16
MAX_KEY_FETCHES_PER_MINUTE = 10


class WebhookRejected(Exception):
    pass


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def jwk_to_public_key(jwk: dict) -> ec.EllipticCurvePublicKey:
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise WebhookRejected("验证 key 类型不是 EC P-256")
    x, y = int.from_bytes(_b64(jwk["x"]), "big"), int.from_bytes(_b64(jwk["y"]), "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()


class WebhookVerifier:
    def __init__(self, fetch_key: Callable[[str], dict], clock: Callable[[], float] = time.time):
        self._fetch, self._clock, self._cache = fetch_key, clock, {}
        self._fetch_times: list[float] = []

    def _key(self, kid: str) -> dict:
        """按 kid 取 Plaid 公钥。未登录可达的入口：限制每分钟的外呼次数，缓存有上限，取失败一律拒绝。"""
        jwk = self._cache.get(kid)
        if jwk is not None:
            return jwk
        if len(kid) > 128:
            raise WebhookRejected("kid 不合法")
        now = self._clock()
        self._fetch_times = [t for t in self._fetch_times if now - t < 60]
        if len(self._fetch_times) >= MAX_KEY_FETCHES_PER_MINUTE:
            raise WebhookRejected("验证 key 查询过于频繁")
        self._fetch_times.append(now)
        try:
            jwk = self._fetch(kid)
        except Exception as error:  # 上游错误、网络错误、未配置：都按验证失败处理
            raise WebhookRejected("无法取得验证 key") from error
        if not isinstance(jwk, dict):
            raise WebhookRejected("验证 key 格式错误")
        if len(self._cache) >= MAX_CACHED_KEYS:
            self._cache.pop(next(iter(self._cache)))
        self._cache[kid] = jwk
        return jwk

    def verify(self, token: str | None, body: bytes) -> dict:
        if not token:
            raise WebhookRejected("缺少 Plaid-Verification 头")
        try:
            head_b64, payload_b64, sig_b64 = token.split(".")
            header = json.loads(_b64(head_b64))
            payload = json.loads(_b64(payload_b64))
        except (ValueError, json.JSONDecodeError) as error:
            raise WebhookRejected("JWT 格式错误") from error
        if header.get("alg") != "ES256" or not header.get("kid"):
            raise WebhookRejected("JWT 算法必须为 ES256")
        if not isinstance(header.get("kid"), str):
            raise WebhookRejected("JWT 缺少 kid")
        jwk = self._key(header["kid"])
        if jwk.get("expired_at"):
            raise WebhookRejected("验证 key 已过期")
        sig = _b64(sig_b64)
        if len(sig) != 64:
            raise WebhookRejected("签名长度错误")
        der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
        try:
            jwk_to_public_key(jwk).verify(der, f"{head_b64}.{payload_b64}".encode(), ec.ECDSA(hashes.SHA256()))
        except InvalidSignature as error:
            raise WebhookRejected("签名无效") from error
        iat = payload.get("iat")
        if not isinstance(iat, (int, float)) or self._clock() - iat > MAX_AGE_SECONDS:
            raise WebhookRejected("webhook 已超过 5 分钟")
        if iat - self._clock() > MAX_FUTURE_SKEW_SECONDS:
            raise WebhookRejected("webhook 时间超前")
        expected = hashlib.sha256(body).hexdigest()
        if not hmac.compare_digest(str(payload.get("request_body_sha256", "")), expected):
            raise WebhookRejected("请求体哈希不匹配")
        return payload
