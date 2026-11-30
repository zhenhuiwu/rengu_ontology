"""Process-level schema capability probe cache (eliminates repeated `SELECT to_regclass(...)` on hot paths).

- Positive (`True`) results are cached until `clear_schema_probe_cache()` is called (tables aren't dropped at runtime).
- Negative (`False`) results expire after 30 seconds so newly applied migrations become visible automatically.
"""

from __future__ import annotations

import time
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_CACHE: dict[tuple[str, str], tuple[bool, float]] = {}
_NEGATIVE_TTL_S = 30.0


def _cache_key(kind: str, name: str) -> tuple[str, str]:
    return (kind, name.strip().lower())


def clear_schema_probe_cache() -> None:
    _CACHE.clear()


async def relation_exists(session: AsyncSession, relation_name: str) -> bool:
    """Cached `to_regclass(relation_name) IS NOT NULL`."""
    key = _cache_key("rel", relation_name)
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit is not None:
        exists, expires_at = hit
        if exists or now < expires_at:
            return exists
    found = bool(
        await session.scalar(
            text("SELECT to_regclass(:name) IS NOT NULL"),
            {"name": relation_name},
        )
    )
    _CACHE[key] = (found, float("inf") if found else now + _NEGATIVE_TTL_S)
    return found


async def procedure_exists(session: AsyncSession, signature: str) -> bool:
    """Cached `to_regprocedure(signature) IS NOT NULL`."""
    key = _cache_key("proc", signature)
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit is not None:
        exists, expires_at = hit
        if exists or now < expires_at:
            return exists
    found = bool(
        await session.scalar(
            text("SELECT to_regprocedure(:sig) IS NOT NULL"),
            {"sig": signature},
        )
    )
    _CACHE[key] = (found, float("inf") if found else now + _NEGATIVE_TTL_S)
    return found
