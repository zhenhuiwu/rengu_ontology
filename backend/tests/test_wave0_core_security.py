"""Wave 0 Track 0A unit tests: prod secret fail-fast, SQL guard, managed storage masking, MySQL TLS, config defaults."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.common.sql_guard import SqlRejected, assert_single_select
from app.core.config import Settings, get_settings
from app.modules.data import secrets as ds_secrets
from app.modules.data.connector import _PinnedHostnameContext
from app.modules.data.managed_storage import is_local_platform_pg


def test_prod_rejects_missing_or_builtin_secret_key(monkeypatch):
    monkeypatch.delenv("RENGU_DS_SECRET_KEY", raising=False)
    monkeypatch.setattr(ds_secrets, "get_settings", lambda: Settings(env="prod", ds_secret_key=None))
    with pytest.raises(ds_secrets.SecretKeyMissing):
        ds_secrets.check_secret_key()

    # Builtin key must also be rejected in prod
    monkeypatch.setenv("RENGU_DS_SECRET_KEY", ds_secrets._BUILTIN_KEY.decode())
    with pytest.raises(ds_secrets.SecretKeyInvalid):
        ds_secrets.check_secret_key()

    # Valid independent Fernet key succeeds and rotates builtin ciphertext cleanly
    fresh = Fernet.generate_key().decode()
    monkeypatch.delenv("RENGU_DS_SECRET_KEY", raising=False)
    monkeypatch.setattr(ds_secrets, "get_settings", lambda: Settings(env="dev", ds_secret_key=None))
    legacy_cipher = ds_secrets.encrypt_password("my-secret-pass")

    monkeypatch.setenv("RENGU_DS_SECRET_KEY", fresh)
    monkeypatch.setattr(ds_secrets, "get_settings", lambda: Settings(env="prod", ds_secret_key=None))
    ds_secrets.check_secret_key()
    rotated = ds_secrets.rotate_ciphertext(legacy_cipher, include_builtin_fallback=True)
    assert rotated is not None and rotated != legacy_cipher
    assert ds_secrets.decrypt_password(rotated) == "my-secret-pass"


def test_sql_guard_blocks_recursive_cte_and_excessive_joins():
    with pytest.raises(SqlRejected, match="WITH RECURSIVE"):
        assert_single_select("WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM t WHERE n < 10) SELECT * FROM t")

    # 9 joins exceeds MAX_JOINS=8
    joins = " ".join(f"JOIN t{i} ON t0.id = t{i}.id" for i in range(1, 10))
    with pytest.raises(SqlRejected, match="JOIN"):
        assert_single_select(f"SELECT t0.id FROM t0 {joins}")

    # Valid query with <= 8 joins passes
    ok_joins = " ".join(f"JOIN t{i} ON t0.id = t{i}.id" for i in range(1, 5))
    assert assert_single_select(f"SELECT t0.id FROM t0 {ok_joins}") is not None


def test_managed_storage_masked_host_recognized_as_local():
    assert is_local_platform_pg("platform-managed", 0, "managed") is True


def test_pinned_hostname_context_exposes_wrap_socket_for_mysql_tls():
    ctx = _PinnedHostnameContext("rds.example.internal")
    assert ctx._expected_hostname == "rds.example.internal"
    assert hasattr(ctx, "wrap_socket") and hasattr(ctx, "wrap_bio")


def test_prod_effective_security_defaults():
    prod = Settings(env="prod", embedded_workers_enabled=False)
    assert prod.effective_governance_enabled is True
    assert prod.effective_row_level_default_deny is True
    assert prod.effective_api_background_loops_enabled is False

    dev = Settings(env="dev")
    assert dev.effective_governance_enabled is False
    assert dev.effective_row_level_default_deny is False
    assert dev.effective_api_background_loops_enabled is True
    assert get_settings() is not None
