"""Hybrid semantic vector + TF-IDF cosine retrieval for ontology QA grounding and few-shot injection.

When `QA_EMBEDDING_MODEL` is configured and reachable on the active OpenAI-compatible/Ollama endpoint,
candidate embeddings are cached in memory (LRU, bounded) and blended with local character/n-gram TF-IDF
cosine similarity. When no embedding model is configured or the endpoint is unavailable, the retriever
falls back immediately to deterministic offline TF-IDF cosine scoring with zero latency overhead.
"""

from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
import hashlib
import math
import os
import re
import time
from typing import Any

from app.core.config import get_settings

_EMBED_CACHE: OrderedDict[tuple[str, str, str], list[float]] = OrderedDict()
_MAX_EMBED_CACHE = 2048
_EMBED_COOLDOWN: dict[tuple[str, str], float] = {}
_COOLDOWN_S = 20.0

_ASCII_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_STOP_CHARS = frozenset("的了是在有和与及或被把将给让对向从到于么呢啊吗吧呀请帮我看查下各按每")


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:20]


def _cache_get(key: tuple[str, str, str]) -> list[float] | None:
    vec = _EMBED_CACHE.get(key)
    if vec is not None:
        _EMBED_CACHE.move_to_end(key)
    return vec


def _cache_put(key: tuple[str, str, str], vec: list[float]) -> None:
    _EMBED_CACHE[key] = vec
    _EMBED_CACHE.move_to_end(key)
    while len(_EMBED_CACHE) > _MAX_EMBED_CACHE:
        _EMBED_CACHE.popitem(last=False)


def _weighted_terms(text: str) -> dict[str, float]:
    """Extract weighted English tokens and Chinese n-grams (1/2/3-gram) for semantic cosine scoring."""
    cleaned = (text or "").lower().strip()
    if not cleaned:
        return {}
    weights: dict[str, float] = {}

    for word in _ASCII_RE.findall(cleaned):
        weights[word] = weights.get(word, 0.0) + 2.0

    for run in _CJK_RUN_RE.findall(cleaned):
        n = len(run)
        for ch in run:
            if ch not in _STOP_CHARS:
                weights[ch] = weights.get(ch, 0.0) + 1.0
        if n >= 2:
            for idx in range(n - 1):
                bg = run[idx : idx + 2]
                weights[bg] = weights.get(bg, 0.0) + 1.6
        if n >= 3:
            for idx in range(n - 2):
                tg = run[idx : idx + 3]
                weights[tg] = weights.get(tg, 0.0) + 0.5
    return weights


def _cosine_sparse(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(val * b[k] for k, val in a.items() if k in b)
    if dot <= 0.0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return min(1.0, max(0.0, dot / (norm_a * norm_b)))


def _cosine_dense(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return min(1.0, max(-1.0, dot / (norm_a * norm_b)))


def lexical_cosine_scores(query: str, documents: list[str]) -> list[float]:
    """Compute IDF-weighted character/n-gram cosine similarity between `query` and each document."""
    if not documents:
        return []
    q_terms = _weighted_terms(query)
    if not q_terms:
        return [0.0] * len(documents)

    doc_terms = [_weighted_terms(doc) for doc in documents]
    df: Counter[str] = Counter()
    for term in q_terms:
        df[term] += 1
    for terms in doc_terms:
        for term in terms:
            df[term] += 1

    total_docs = len(documents) + 1
    idf = {term: math.log((total_docs + 1.0) / (count + 1.0)) + 1.0 for term, count in df.items()}
    q_vec = {term: weight * idf[term] for term, weight in q_terms.items()}

    scores: list[float] = []
    for terms in doc_terms:
        if not terms:
            scores.append(0.0)
            continue
        d_vec = {term: weight * idf[term] for term, weight in terms.items()}
        scores.append(round(_cosine_sparse(q_vec, d_vec), 4))
    return scores


async def _embed_texts(
    client: Any,
    model: str,
    base_url: str,
    texts: list[str],
    *,
    timeout_s: float = 0.6,
    no_auth: bool = False,
) -> list[list[float]] | None:
    if client is None or not model or not texts:
        return None
    endpoint_key = (base_url, model)
    now = time.monotonic()
    if _EMBED_COOLDOWN.get(endpoint_key, 0.0) > now:
        return None

    normalized = [(t or "").strip()[:512] for t in texts]
    vectors: list[list[float] | None] = []
    missing_indices: list[int] = []
    missing_inputs: list[str] = []
    for idx, txt in enumerate(normalized):
        if not txt:
            vectors.append([])
            continue
        cache_key = (base_url, model, _text_hash(txt))
        cached = _cache_get(cache_key)
        if cached is not None:
            vectors.append(cached)
        else:
            vectors.append(None)
            missing_indices.append(idx)
            missing_inputs.append(txt)

    if missing_inputs:
        try:
            from openai import omit

            extra = {"extra_headers": {"Authorization": omit}} if no_auth else {}
            coro = client.embeddings.create(model=model, input=missing_inputs, **extra)
            resp = await asyncio.wait_for(coro, timeout=timeout_s)
            data = getattr(resp, "data", None) or []
            if len(data) != len(missing_inputs):
                _EMBED_COOLDOWN[endpoint_key] = now + _COOLDOWN_S
                return None
            ordered = sorted(data, key=lambda item: getattr(item, "index", 0))
            for orig_idx, txt, item in zip(missing_indices, missing_inputs, ordered, strict=True):
                emb = getattr(item, "embedding", None)
                if not isinstance(emb, list) or not emb:
                    _EMBED_COOLDOWN[endpoint_key] = now + _COOLDOWN_S
                    return None
                vec = [float(v) for v in emb]
                _cache_put((base_url, model, _text_hash(txt)), vec)
                vectors[orig_idx] = vec
        except Exception:
            _EMBED_COOLDOWN[endpoint_key] = now + _COOLDOWN_S
            return None

    return [v or [] for v in vectors]


class _ModelHubEmbeddingsAPI:
    def __init__(self, endpoints: list[dict[str, Any]]) -> None:
        self._endpoints = endpoints

    async def create(self, *, model: str, input: list[str], **kwargs: Any) -> Any:
        from types import SimpleNamespace
        from app.modules.models.adapters import invoke_model_endpoint

        last_err: Exception | None = None
        for ep in self._endpoints:
            try:
                res = await invoke_model_endpoint(ep, {"texts": list(input)}, timeout_s=5.0)
                output = res.get("output") if isinstance(res, dict) else {}
                vectors = output.get("embeddings") if isinstance(output, dict) else []
                if isinstance(vectors, list) and len(vectors) == len(input):
                    return SimpleNamespace(
                        data=[
                            SimpleNamespace(index=idx, embedding=vec)
                            for idx, vec in enumerate(vectors)
                        ]
                    )
            except Exception as err:
                last_err = err
                continue
        if last_err is not None:
            raise last_err
        return SimpleNamespace(data=[])


class _ModelHubEmbedClient:
    """Adapter-backed embedding client wired to Model Hub `ml_model_route` (`slot='embedding'`)."""

    def __init__(self, endpoints: list[dict[str, Any]]) -> None:
        self.embeddings = _ModelHubEmbeddingsAPI(endpoints)


async def resolve_embedding_config(session) -> tuple[Any, str | None, str, bool]:
    """Resolve embedding client & model: check Model Hub `ml_model_route` (`slot='embedding'`) FIRST, then fallback to QA runtime / `QA_EMBEDDING_MODEL`."""
    if session is not None and hasattr(session, "execute"):
        try:
            from app.modules.models.adapters import endpoint_to_runtime_dict, resolve_model_chain

            oid = (getattr(session, "info", None) or {}).get("ontology_id")
            chain = await resolve_model_chain(session, oid if type(oid) is int else None, "slot:embedding")
            embed_eps = [
                endpoint_to_runtime_dict(ep)
                for ep in chain
                if getattr(ep, "adapter_type", "") in ("openai_embeddings", "ollama_embeddings")
                or getattr(ep, "model_kind", "") == "embedding"
            ]
            if embed_eps:
                primary = embed_eps[0]
                model_name = str(primary.get("modelName") or primary.get("modelKey") or "").strip()
                base_url = str(primary.get("baseUrl") or "").rstrip("/")
                if model_name and base_url:
                    return _ModelHubEmbedClient(embed_eps), model_name, base_url, True
        except Exception:
            pass

    try:
        from app.modules.admin.model_settings import environment_model, load_model_runtime
        from app.modules.qa.llm import _shared_openai_client

        runtime = await load_model_runtime(session, "qa") if session is not None else environment_model("qa")
        if not runtime.value.enabled:
            return None, None, "", False
        embed_model = (
            runtime.value.embedding_model
            or os.environ.get("QA_EMBEDDING_MODEL")
            or get_settings().qa_embedding_model
            or ""
        ).strip()
        if not embed_model:
            return None, None, "", False
        api_key = runtime.api_key.get_secret_value()
        no_auth = runtime.value.auth_mode == "none" or not api_key
        if runtime.value.auth_mode == "key" and not api_key:
            return None, None, "", False
        base_url = runtime.value.base_url.rstrip("/")
        client = _shared_openai_client(api_key, base_url, min(runtime.value.timeout_sec, 5.0), 0)
        return client, embed_model, base_url, no_auth
    except Exception:
        return None, None, "", False


def _persist_model_key(base_url: str, embed_model: str) -> str:
    norm_url = (base_url or "").rstrip("/")
    if not norm_url:
        return (embed_model or "")[:128]
    tag = hashlib.sha256(norm_url.encode("utf-8", errors="ignore")).hexdigest()[:10]
    return f"{embed_model[:115]}@{tag}"


async def _load_persisted_vectors(
    session: Any,
    ontology_id: int | None,
    namespace: str,
    model_key: str,
    base_url: str,
    embed_model: str,
    items: list[tuple[str, str]],
) -> dict[str, list[float]]:
    if (
        session is None
        or type(ontology_id) is not int
        or ontology_id <= 0
        or not namespace
        or not items
        or not hasattr(session, "execute")
    ):
        return {}
    try:
        from app.modules.qa.embedding_store import hash_text, load_cached_embeddings

        entity_hashes = {ek: hash_text(txt) for ek, txt in items if ek and txt}
        if not entity_hashes:
            return {}
        loaded = await load_cached_embeddings(session, ontology_id, namespace, model_key, entity_hashes)
        if loaded:
            text_by_key = {ek: txt for ek, txt in items if ek and txt}
            for ek, vec in loaded.items():
                txt = text_by_key.get(ek)
                if txt and isinstance(vec, list) and vec:
                    _cache_put((base_url, embed_model, _text_hash(txt)), [float(v) for v in vec])
        return loaded
    except Exception:
        return {}


async def _persist_vectors(
    session: Any,
    ontology_id: int | None,
    namespace: str,
    model_key: str,
    items: list[dict[str, Any]],
) -> None:
    if (
        session is None
        or type(ontology_id) is not int
        or ontology_id <= 0
        or not namespace
        or not items
        or not hasattr(session, "execute")
    ):
        return
    try:
        from app.modules.qa.embedding_store import upsert_embeddings

        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                await upsert_embeddings(session, ontology_id, namespace, model_key, items)
        else:
            await upsert_embeddings(session, ontology_id, namespace, model_key, items)
    except Exception:
        pass


async def batch_hybrid_semantic_scores(
    query: str,
    groups: dict[str, list[tuple[str, str]]],
    *,
    session: Any = None,
    ontology_id: int | None = None,
    embed_client: Any = None,
    embed_model: str | None = None,
    base_url: str = "",
    no_auth: bool = False,
    timeout_s: float = 1.2,
    lexical_queries: dict[str, str] | None = None,
) -> dict[str, list[float]]:
    """Batch-embed multiple catalog namespaces in ONE API call with PG17 `qa_semantic_embedding` persistence."""
    lex_by_group: dict[str, list[float]] = {}
    for ns, items in groups.items():
        if not items:
            lex_by_group[ns] = []
            continue
        lex_q = (lexical_queries or {}).get(ns, query)
        lex_by_group[ns] = lexical_cosine_scores(lex_q, [txt for _, txt in items])

    if embed_client is None or not embed_model or not (query or "").strip():
        return lex_by_group

    oid = ontology_id
    if oid is None and session is not None and isinstance(getattr(session, "info", None), dict):
        cand = session.info.get("ontology_id")
        if type(cand) is int and cand > 0:
            oid = cand
    model_key = _persist_model_key(base_url, embed_model)

    # 1. Warm L1 cache from PG17 persistent embedding store for any catalog items missing in-memory
    normalized_groups: dict[str, list[tuple[str, str]]] = {}
    missing_for_pg: dict[str, list[tuple[str, str]]] = {}
    for ns, items in groups.items():
        norm_items = [(str(ek)[:160], (txt or "").strip()[:512]) for ek, txt in items]
        normalized_groups[ns] = norm_items
        pg_needed = [
            (ek, txt)
            for ek, txt in norm_items
            if ek and txt and _cache_get((base_url, embed_model, _text_hash(txt))) is None
        ]
        if pg_needed:
            missing_for_pg[ns] = pg_needed

    for ns, pg_items in missing_for_pg.items():
        await _load_persisted_vectors(session, oid, ns, model_key, base_url, embed_model, pg_items)

    # 2. Deduplicate query + all still-missing texts across all namespaces into ONE single embedding call
    q_norm = (query or "").strip()[:512]
    unique_texts: list[str] = [q_norm]
    seen_texts: set[str] = {q_norm}
    new_candidates: dict[str, list[tuple[str, str]]] = {}
    for ns, norm_items in normalized_groups.items():
        for ek, txt in norm_items:
            if not txt:
                continue
            if _cache_get((base_url, embed_model, _text_hash(txt))) is None:
                new_candidates.setdefault(ns, []).append((ek, txt))
                if txt not in seen_texts:
                    seen_texts.add(txt)
                    unique_texts.append(txt)

    vectors = await _embed_texts(
        embed_client,
        embed_model,
        base_url,
        unique_texts,
        timeout_s=timeout_s,
        no_auth=no_auth,
    )
    if not vectors or not vectors[0]:
        return lex_by_group

    q_vec = vectors[0]
    vec_by_text = {txt: vec for txt, vec in zip(unique_texts, vectors, strict=True) if vec}

    # 3. Persist newly computed catalog vectors into PG17 `qa_semantic_embedding`
    for ns, items_to_save in new_candidates.items():
        payload_items = []
        seen_keys: set[str] = set()
        for ek, txt in items_to_save:
            if not ek or ek in seen_keys:
                continue
            vec = vec_by_text.get(txt) or _cache_get((base_url, embed_model, _text_hash(txt)))
            if vec:
                seen_keys.add(ek)
                payload_items.append({"entityKey": ek, "text": txt, "embedding": vec, "preview": txt[:300]})
        if payload_items:
            await _persist_vectors(session, oid, ns, model_key, payload_items)

    # 4. Blend dense cosine + lexical cosine for each group
    blended: dict[str, list[float]] = {}
    for ns, norm_items in normalized_groups.items():
        lex_scores = lex_by_group[ns]
        if not norm_items:
            blended[ns] = []
            continue
        out: list[float] = []
        for (_ek, txt), lex_score in zip(norm_items, lex_scores, strict=True):
            doc_vec = vec_by_text.get(txt) or (_cache_get((base_url, embed_model, _text_hash(txt))) if txt else None)
            if doc_vec:
                emb_score = max(0.0, _cosine_dense(q_vec, doc_vec))
                out.append(round(0.65 * emb_score + 0.35 * lex_score, 4))
            else:
                out.append(lex_score)
        blended[ns] = out
    return blended


async def hybrid_semantic_scores(
    query: str,
    documents: list[str],
    *,
    session: Any = None,
    ontology_id: int | None = None,
    namespace: str | None = None,
    entity_keys: list[str] | None = None,
    embed_client: Any = None,
    embed_model: str | None = None,
    base_url: str = "",
    no_auth: bool = False,
    timeout_s: float = 1.2,
) -> list[float]:
    """Blend dense embedding cosine (when configured & healthy) with offline TF-IDF n-gram cosine."""
    if not documents:
        return []
    if session is not None and namespace:
        keys = entity_keys if entity_keys and len(entity_keys) == len(documents) else [
            f"{namespace}:{idx}:{_text_hash(doc)}" for idx, doc in enumerate(documents)
        ]
        res = await batch_hybrid_semantic_scores(
            query,
            {namespace: list(zip(keys, documents, strict=True))},
            session=session,
            ontology_id=ontology_id,
            embed_client=embed_client,
            embed_model=embed_model,
            base_url=base_url,
            no_auth=no_auth,
            timeout_s=timeout_s,
        )
        return res.get(namespace, [])
    lex = lexical_cosine_scores(query, documents)
    if embed_client is None or not embed_model or not (query or "").strip():
        return lex
    vectors = await _embed_texts(
        embed_client,
        embed_model,
        base_url,
        [query, *documents],
        timeout_s=timeout_s,
        no_auth=no_auth,
    )
    if not vectors or len(vectors) != len(documents) + 1 or not vectors[0]:
        return lex
    q_vec = vectors[0]
    out: list[float] = []
    for doc_vec, lex_score in zip(vectors[1:], lex, strict=True):
        emb_score = max(0.0, _cosine_dense(q_vec, doc_vec))
        out.append(round(0.65 * emb_score + 0.35 * lex_score, 4))
    return out
