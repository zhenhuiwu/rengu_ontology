"""数据源密码密钥启动检查（app.main lifespan → check_secret_key）。不连任何外部库。"""

import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.modules.data.secrets import SecretKeyInvalid, check_secret_key, log


@pytest.fixture(autouse=True)
def _capture(caplog):
    # app 的日志配置可能不往 root 传，直接把 caplog 的 handler 挂到模块 logger 上
    # alembic env.py 的 fileConfig 会禁用已导入的 logger，这里恢复
    was_disabled = log.disabled
    log.disabled = False
    log.addHandler(caplog.handler)
    yield
    log.removeHandler(caplog.handler)
    log.disabled = was_disabled


def test_real_connect_without_key_uses_builtin(monkeypatch):
    from app.modules.data import secrets

    monkeypatch.setenv("RENGU_DS_SECRET_KEY", "")
    monkeypatch.setenv("RENGU_DS_REAL_CONNECT", "1")
    check_secret_key()
    stored = secrets.encrypt_password("real-connect-secret")
    assert secrets.decrypt_password(stored) == "real-connect-secret"


def test_prod_without_key_uses_builtin(monkeypatch):
    from app.modules.data import secrets

    monkeypatch.delenv("RENGU_DS_SECRET_KEY", raising=False)
    monkeypatch.delenv("RENGU_DS_REAL_CONNECT", raising=False)
    monkeypatch.setattr(secrets, "get_settings", lambda: SimpleNamespace(env="prod", ds_secret_key=None))
    check_secret_key()
    stored = secrets.encrypt_password("prod-builtin-secret")
    assert secrets.decrypt_password(stored) == "prod-builtin-secret"


def test_dev_without_key_succeeds(monkeypatch):
    monkeypatch.setenv("RENGU_DS_SECRET_KEY", "")
    monkeypatch.delenv("RENGU_DS_REAL_CONNECT", raising=False)
    check_secret_key()


def test_invalid_key_fails_without_leaking(monkeypatch, caplog):
    monkeypatch.setenv("RENGU_DS_SECRET_KEY", "not-a-fernet-key-xyz")
    with caplog.at_level(logging.ERROR), pytest.raises(SecretKeyInvalid):
        check_secret_key()
    assert "not-a-fernet-key-xyz" not in caplog.text


def test_valid_key_ok(monkeypatch):
    monkeypatch.setenv("RENGU_DS_REAL_CONNECT", "1")
    monkeypatch.setenv("RENGU_DS_SECRET_KEY", Fernet.generate_key().decode())
    check_secret_key()


def test_key_loaded_by_settings_is_used_without_process_env(monkeypatch):
    from app.modules.data import secrets

    monkeypatch.delenv("RENGU_DS_SECRET_KEY", raising=False)
    key = SecretStr(Fernet.generate_key().decode())
    monkeypatch.setattr(secrets, "get_settings", lambda: SimpleNamespace(env="prod", ds_secret_key=key))
    check_secret_key()
    stored = secrets.encrypt_password("acceptance-fixture")
    assert secrets.decrypt_password(stored) == "acceptance-fixture"
