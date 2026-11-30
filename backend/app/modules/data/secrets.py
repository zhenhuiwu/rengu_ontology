"""数据源密码及平台内部凭据加密存储（可解密，真实测试连接 / 内省要用）。

- 存法：`fernet$<token>`（cryptography.Fernet，AES-128-CBC + HMAC-SHA256）。写进 datasource.password_enc 等密文字段。
- 密钥：默认使用内置密钥，部署无需手动生成或配置 `RENGU_DS_SECRET_KEY`。
- 兼容与轮换：若既有部署显式设置了可选环境变量 `RENGU_DS_SECRET_KEY`（单把或逗号分隔的多把 Fernet 密钥），
  则优先使用配置值（第一把加密，全部都能解密，支持 MultiFernet 轮换）。
- 旧数据：上一版存的是 PBKDF2 摘要（`pbkdf2_sha256$…`），解不出来，按「没有密码」处理，重新保存一次即可。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings
from app.core.errors import AppError

log = logging.getLogger(__name__)

PREFIX = "fernet$"
_DEV_SEED = b"rengu-ontology-dev-only-datasource-key"
_BUILTIN_KEY = base64.urlsafe_b64encode(hashlib.sha256(_DEV_SEED).digest())


class SecretKeyMissing(AppError):
    status_code, code, message = 500, "DS_SECRET_KEY_MISSING", "未配置数据源密码密钥 RENGU_DS_SECRET_KEY"


class SecretKeyInvalid(AppError):
    status_code, code, message = 500, "DS_SECRET_KEY_INVALID", "数据源密码密钥 RENGU_DS_SECRET_KEY 格式不对"


def _configured_key() -> str:
    raw = os.environ.get("RENGU_DS_SECRET_KEY")
    if raw is not None:
        return raw.strip()
    configured = get_settings().ds_secret_key
    return configured.get_secret_value().strip() if configured else ""


def signing_key_material() -> bytes:
    """Return primary secret key bytes for internal HMAC signing domains (falls back to built-in key)."""
    raw = _configured_key()
    if raw:
        parts = [k.strip() for k in raw.split(",") if k.strip()]
        if parts:
            return parts[0].encode()
    return _BUILTIN_KEY


def check_secret_key() -> None:
    """启动检查（app.main lifespan 调用）：

    - prod 环境强制要求显式配置 RENGU_DS_SECRET_KEY 且禁止使用仓库内置开发种子；
    - dev/test 未配置时兼容回退内置密钥并输出告警；
    - 显式配置了 RENGU_DS_SECRET_KEY 但格式不对时抛 SecretKeyInvalid。
    不打印密钥内容。
    """
    settings = get_settings()
    raw = _configured_key()
    if not raw:
        if settings.env == "prod":
            log.error("生产环境（RENGU_ENV=prod）必须配置强随机 RENGU_DS_SECRET_KEY，禁止使用内置开发种子")
            raise SecretKeyMissing()
        if settings.env == "dev":
            log.warning("当前开发环境未配置 RENGU_DS_SECRET_KEY，正在使用内置开发种子（生产部署前必须替换）")
        return
    parts = [k.strip() for k in raw.split(",") if k.strip()]
    if settings.env == "prod" and any(p.encode() == _BUILTIN_KEY for p in parts):
        log.error("生产环境禁止在 RENGU_DS_SECRET_KEY 中保留仓库内置开发种子")
        raise SecretKeyInvalid()
    try:
        _fernet()
    except (ValueError, TypeError) as e:
        log.error("RENGU_DS_SECRET_KEY 格式不对（应为 Fernet.generate_key() 生成的值，多把用逗号分隔）")
        raise SecretKeyInvalid() from e


def rotate_ciphertext(stored: str | None, *, include_builtin_fallback: bool = False) -> str | None:
    """使用当前主密钥重加密密文；若 include_builtin_fallback=True，允许先用内置开发种子解密旧密文。"""
    if not stored or not stored.startswith(PREFIX):
        return None
    raw = _configured_key()
    keys = [Fernet(k.strip().encode()) for k in raw.split(",") if k.strip()] if raw else []
    if include_builtin_fallback or not keys:
        keys.append(Fernet(_BUILTIN_KEY))
    mf = MultiFernet(keys)
    try:
        plain = mf.decrypt(stored[len(PREFIX) :].encode()).decode()
    except InvalidToken:
        return None
    return encrypt_password(plain)


def _fernet() -> MultiFernet:
    raw = _configured_key()
    if raw:
        keys = [Fernet(k.strip().encode()) for k in raw.split(",") if k.strip()]
        if keys:
            return MultiFernet(keys)
    return MultiFernet([Fernet(_BUILTIN_KEY)])


def encrypt_password(raw: str) -> str:
    return PREFIX + _fernet().encrypt(raw.encode()).decode()


def decrypt_password(stored: str | None) -> str | None:
    """解不出（空、旧摘要、换了密钥）返回 None。"""
    if not stored or not stored.startswith(PREFIX):
        return None
    try:
        return _fernet().decrypt(stored[len(PREFIX) :].encode()).decode()
    except InvalidToken:
        return None
