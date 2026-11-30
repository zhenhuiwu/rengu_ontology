"""Persistent PostgreSQL / pgvector semantic embedding store (QA-4 & WP-FM2).

Stores normalized text embeddings in `public.qa_semantic_embedding` (FORCE RLS per ontology_id)
and provides fast hybrid cosine similarity search without single-process memory loss or 60s
cold-start cooldown degradation. Gracefully works both with native pgvector and pure JSONB vectors.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.schema_probe import relation_exists

_PGVECTOR_PROBE_CACHE: dict[int, tuple[float, bool]] = {}
_PGVECTOR_PROBE_TTL_S = 60.0


def reset_pgvector_probe_cache() -> None:
    _PGVECTOR_PROBE_CACHE.clear()


def _format_pgvector_literal(vec: list[float]) -> str | None:
    parts: list[str] = []
    for v in vec:
        fv = float(v)
        if not math.isfinite(fv):
            return None
        parts.append(f"{fv:.8g}")
    return "[" + ",".join(parts) + "]" if parts else None


async def has_pgvector_column(session: AsyncSession) -> bool:
    """Detect whether `public.qa_semantic_embedding.embedding` native pgvector column is available."""
    bind = getattr(session, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name and dialect_name != "postgresql":
        return False
    cache_key = id(bind) if bind is not None else 0
    now = time.monotonic()
    cached = _PGVECTOR_PROBE_CACHE.get(cache_key)
    if cached is not None and cached[0] > now:
        return cached[1]
    available = False
    try:
        async with session.begin_nested():
            available = bool(
                await session.scalar(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM pg_catalog.pg_attribute a
                            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
                            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                            JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
                            WHERE n.nspname = 'public'
                              AND c.relname = 'qa_semantic_embedding'
                              AND a.attname = 'embedding'
                              AND NOT a.attisdropped
                              AND t.typname = 'vector'
                        )
                        """
                    )
                )
            )
    except Exception:
        available = False
    _PGVECTOR_PROBE_CACHE[cache_key] = (now + _PGVECTOR_PROBE_TTL_S, available)
    return available


def hash_text(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8", errors="ignore")).hexdigest()[:32]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


async def upsert_embeddings(
    session: AsyncSession,
    ontology_id: int,
    namespace: str,
    model_key: str,
    items: list[dict[str, Any]],
) -> int:
    """Upsert `[{entityKey, text, embedding, preview?}]` into `qa_semantic_embedding` (dual JSONB + native pgvector when present)."""
    if not items or not await relation_exists(session, "public.qa_semantic_embedding"):
        return 0

    use_pgvec = await has_pgvector_column(session)
    saved = 0
    for item in items:
        vec = item.get("embedding")
        if not isinstance(vec, list) or not vec:
            continue
        entity_key = str(item["entityKey"])[:160]
        raw_text = str(item.get("text") or "")
        preview = str(item.get("preview") or raw_text)[:500]
        th = hash_text(raw_text)
        params = {
            "oid": ontology_id,
            "ns": namespace[:32],
            "ek": entity_key,
            "mk": model_key[:128],
            "th": th,
            "prev": preview,
            "emb": json.dumps(vec),
            "dim": len(vec),
        }
        vec_lit = _format_pgvector_literal(vec) if use_pgvec else None
        if use_pgvec and vec_lit is not None:
            try:
                async with session.begin_nested():
                    await session.execute(
                        text(
                            """
                            INSERT INTO public.qa_semantic_embedding
                                (ontology_id, namespace, entity_key, model_key, text_hash, content_preview, embedding_json, embedding, dim, updated_at)
                            VALUES
                                (:oid, :ns, :ek, :mk, :th, :prev, CAST(:emb AS jsonb), CAST(:vec AS vector), :dim, now())
                            ON CONFLICT (ontology_id, namespace, entity_key, model_key)
                            DO UPDATE SET
                                text_hash = EXCLUDED.text_hash,
                                content_preview = EXCLUDED.content_preview,
                                embedding_json = EXCLUDED.embedding_json,
                                embedding = EXCLUDED.embedding,
                                dim = EXCLUDED.dim,
                                updated_at = now()
                            WHERE public.qa_semantic_embedding.text_hash <> EXCLUDED.text_hash
                               OR public.qa_semantic_embedding.embedding IS NULL
                            """
                        ),
                        {**params, "vec": vec_lit},
                    )
                saved += 1
                continue
            except Exception:
                use_pgvec = False
        await session.execute(
            text(
                """
                INSERT INTO public.qa_semantic_embedding
                    (ontology_id, namespace, entity_key, model_key, text_hash, content_preview, embedding_json, dim, updated_at)
                VALUES
                    (:oid, :ns, :ek, :mk, :th, :prev, CAST(:emb AS jsonb), :dim, now())
                ON CONFLICT (ontology_id, namespace, entity_key, model_key)
                DO UPDATE SET
                    text_hash = EXCLUDED.text_hash,
                    content_preview = EXCLUDED.content_preview,
                    embedding_json = EXCLUDED.embedding_json,
                    dim = EXCLUDED.dim,
                    updated_at = now()
                WHERE public.qa_semantic_embedding.text_hash <> EXCLUDED.text_hash
                """
            ),
            params,
        )
        saved += 1
    return saved


async def load_cached_embeddings(
    session: AsyncSession,
    ontology_id: int,
    namespace: str,
    model_key: str,
    entity_hashes: dict[str, str],
) -> dict[str, list[float]]:
    """Return `{entity_key: vector}` for entities whose persisted `text_hash` matches."""
    if not entity_hashes or not await relation_exists(session, "public.qa_semantic_embedding"):
        return {}
    keys = list(entity_hashes.keys())
    rows = (
        await session.execute(
            text(
                """
                SELECT entity_key, text_hash, embedding_json
                FROM public.qa_semantic_embedding
                WHERE ontology_id = :oid
                  AND namespace = :ns
                  AND model_key = :mk
                  AND entity_key = ANY(:keys)
                """
            ),
            {"oid": ontology_id, "ns": namespace[:32], "mk": model_key[:128], "keys": keys},
        )
    ).all()
    found: dict[str, list[float]] = {}
    for ek, th, emb in rows:
        if entity_hashes.get(ek) == th and isinstance(emb, list):
            found[ek] = emb
    return found


async def search_namespace_vectors(
    session: AsyncSession,
    ontology_id: int,
    namespace: str,
    model_key: str,
    query_vec: list[float],
    *,
    top_k: int = 10,
    min_score: float = 0.2,
) -> list[dict[str, Any]]:
    """Search persisted vectors using native pgvector `<=>` cosine distance SQL when available, falling back to JSONB cosine."""
    if not query_vec or not await relation_exists(session, "public.qa_semantic_embedding"):
        return []
    limit = max(1, min(top_k, 50))
    if await has_pgvector_column(session):
        qvec_lit = _format_pgvector_literal(query_vec)
        if qvec_lit is not None:
            try:
                async with session.begin_nested():
                    pg_rows = (
                        await session.execute(
                            text(
                                """
                                SELECT entity_key, content_preview,
                                       (1.0 - (embedding <=> CAST(:qvec AS vector))) AS score
                                FROM public.qa_semantic_embedding
                                WHERE ontology_id = :oid
                                  AND namespace = :ns
                                  AND model_key = :mk
                                  AND embedding IS NOT NULL
                                  AND dim = :dim
                                ORDER BY embedding <=> CAST(:qvec AS vector)
                                LIMIT :top_k
                                """
                            ),
                            {
                                "oid": ontology_id,
                                "ns": namespace[:32],
                                "mk": model_key[:128],
                                "qvec": qvec_lit,
                                "dim": len(query_vec),
                                "top_k": limit,
                            },
                        )
                    ).all()
                if pg_rows:
                    out = []
                    for ek, prev, sc in pg_rows:
                        fsc = float(sc) if sc is not None else 0.0
                        if fsc >= min_score:
                            out.append({"entityKey": ek, "score": round(max(-1.0, min(1.0, fsc)), 4), "preview": prev})
                    return out
            except Exception:
                pass

    rows = (
        await session.execute(
            text(
                """
                SELECT entity_key, content_preview, embedding_json
                FROM public.qa_semantic_embedding
                WHERE ontology_id = :oid AND namespace = :ns AND model_key = :mk
                LIMIT 5000
                """
            ),
            {"oid": ontology_id, "ns": namespace[:32], "mk": model_key[:128]},
        )
    ).all()
    scored = []
    for ek, prev, emb in rows:
        if not isinstance(emb, list) or len(emb) != len(query_vec):
            continue
        sc = _cosine(query_vec, emb)
        if sc >= min_score:
            scored.append({"entityKey": ek, "score": round(sc, 4), "preview": prev})
    scored.sort(key=lambda item: -item["score"])
    return scored[:limit]
