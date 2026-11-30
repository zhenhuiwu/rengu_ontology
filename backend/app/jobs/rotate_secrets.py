"""CLI utility to rotate encrypted secrets (e.g., migrating off dev builtin key to RENGU_DS_SECRET_KEY).

Usage:
    python -m app.jobs.rotate_secrets --from-builtin --dry-run
    python -m app.jobs.rotate_secrets --from-builtin --apply
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from sqlalchemy import text

from app.db.session import dispose_engine, get_sessionmaker
from app.modules.data.secrets import PREFIX, rotate_ciphertext

log = logging.getLogger(__name__)

_SECRET_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("datasource", "id", "password_enc"),
    ("platform_setting", "key", "secret_enc"),
    ("source_write_binding", "id", "password_enc"),
    ("ml_model_endpoint", "id", "auth_cipher"),
    ("ext_system", "id", "auth_cipher"),
)


async def rotate_all(*, include_builtin: bool, apply: bool) -> dict[str, int]:
    summary: dict[str, int] = {}
    async with get_sessionmaker()() as session:
        for table, pk_col, sec_col in _SECRET_TARGETS:
            exists = await session.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"})
            if not exists:
                continue
            rows = (
                await session.execute(
                    text(f"SELECT {pk_col}, {sec_col} FROM public.{table} WHERE {sec_col} LIKE :pfx"),
                    {"pfx": f"{PREFIX}%"},
                )
            ).all()
            rotated = 0
            for row_pk, stored in rows:
                updated = rotate_ciphertext(stored, include_builtin_fallback=include_builtin)
                if updated is None:
                    raise RuntimeError(f"无法解密 {table}.{sec_col} (pk={row_pk})，请确认旧密钥已包含在 RENGU_DS_SECRET_KEY 中")
                if apply:
                    await session.execute(
                        text(f"UPDATE public.{table} SET {sec_col} = :val WHERE {pk_col} = :pk"),
                        {"val": updated, "pk": row_pk},
                    )
                rotated += 1
            summary[f"{table}.{sec_col}"] = rotated
        if apply:
            await session.commit()
    return summary


async def run_rotation(*, old_key: str | None = None, from_builtin: bool = False, apply: bool = False) -> dict[str, int]:
    """Programmatic entrypoint used by `python -m app.cli rotate-secrets`."""
    import os
    from app.core.config import get_settings

    prev_env = os.environ.get("RENGU_DS_SECRET_KEY")
    if old_key:
        cur = prev_env or get_settings().ds_secret_key or ""
        parts = [p.strip() for p in cur.split(",") if p.strip()]
        if old_key.strip() not in parts:
            parts.append(old_key.strip())
            os.environ["RENGU_DS_SECRET_KEY"] = ",".join(parts)
            get_settings.cache_clear()
    try:
        result = await rotate_all(include_builtin=from_builtin, apply=apply)
        mode = "APPLIED" if apply else "DRY-RUN"
        print(f"[{mode}] rotated secret columns: {result}")
        return result
    finally:
        if old_key:
            if prev_env is None:
                os.environ.pop("RENGU_DS_SECRET_KEY", None)
            else:
                os.environ["RENGU_DS_SECRET_KEY"] = prev_env
            get_settings.cache_clear()
        await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-encrypt stored Fernet secrets with the active primary key.")
    parser.add_argument("--from-builtin", action="store_true", help="Allow decrypting legacy dev-builtin ciphertexts.")
    parser.add_argument("--apply", action="store_true", help="Commit re-encrypted rows to the database.")
    parser.add_argument("--dry-run", action="store_true", help="Verify decryptability without modifying the database.")
    args = parser.parse_args()
    apply = bool(args.apply and not args.dry_run)

    async def _run():
        try:
            result = await rotate_all(include_builtin=args.from_builtin, apply=apply)
            mode = "APPLIED" if apply else "DRY-RUN"
            print(f"[{mode}] rotated secret columns: {result}")
        finally:
            await dispose_engine()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
