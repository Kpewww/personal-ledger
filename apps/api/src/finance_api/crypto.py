"""银行 access token 的静态加密（Fernet：AES-128-CBC + HMAC-SHA256）。

密钥只来自环境变量 TOKEN_ENCRYPTION_KEY（`finance-api gen-key` 生成），不进 Git、不进数据库。
支持逗号分隔的多把密钥轮换：第一把用于加密，全部用于解密。
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class TokenUnreadable(RuntimeError):
    """已保存的 access token 用当前任何一把密钥都解不开（例如更换了密钥而没保留旧密钥）。"""


class TokenVault:
    def __init__(self, keys: str | None):
        if not keys:
            raise RuntimeError("缺少 TOKEN_ENCRYPTION_KEY，无法保存银行 access token。运行 finance-api gen-key 生成。")
        self._f = MultiFernet([Fernet(k.strip().encode()) for k in keys.split(",") if k.strip()])

    def encrypt(self, token: str) -> str:
        return self._f.encrypt(token.encode()).decode()

    def decrypt(self, blob: str) -> str:
        try:
            return self._f.decrypt(blob.encode()).decode()
        except InvalidToken as error:
            raise TokenUnreadable("access token 解密失败：密钥不匹配或数据损坏") from error


def generate_key() -> str:
    return Fernet.generate_key().decode()
