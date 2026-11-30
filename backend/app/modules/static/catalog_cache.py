"""BE-1: Two-level ontology catalog cache (L1 workspace raw definition cache + revision-based invalidation).

Eliminates repeated 9-table scans and condition recompilations on `/meta/capabilities`,
`/ontology/full-graph`, and `ontology_subgraph.build_authorized_graph` while preserving
strict per-user permission/RLS/governance intersection filtering in L2.
"""

from __future__ import annotations

import copy
import time
from typing import Any

_DEFAULT_TTL_S = 300.0
_MAX_WORKSPACES = 128

# key: (ontology_id, namespace) -> (revision, expires_at, payload)
_CACHE: dict[tuple[int, str], tuple[int, float, Any]] = {}
_REVISIONS: dict[int, int] = {}


def catalog_revision(ontology_id: int) -> int:
    return _REVISIONS.get(ontology_id, 0)


def invalidate_ontology_catalog(ontology_id: int | None = None, *, broadcast: bool = True) -> None:
    """Immediately invalidate L1 cached definitions for a workspace (or all workspaces)."""
    if ontology_id is None:
        _CACHE.clear()
        for oid in list(_REVISIONS):
            _REVISIONS[oid] += 1
    else:
        _REVISIONS[ontology_id] = _REVISIONS.get(ontology_id, 0) + 1
        for key in [k for k in _CACHE if k[0] == ontology_id]:
            _CACHE.pop(key, None)
    if broadcast:
        try:
            from app.modules.qa.wakeup import notify_catalog_invalidated
            notify_catalog_invalidated(ontology_id)
        except Exception:
            pass


def get_cached_catalog(ontology_id: int, namespace: str, *, deep_copy: bool = True) -> Any | None:
    entry = _CACHE.get((ontology_id, namespace))
    if entry is None:
        return None
    rev, expires_at, payload = entry
    if rev != catalog_revision(ontology_id) or time.monotonic() >= expires_at:
        _CACHE.pop((ontology_id, namespace), None)
        return None
    return copy.deepcopy(payload) if deep_copy else payload


def set_cached_catalog(
    ontology_id: int,
    namespace: str,
    payload: Any,
    *,
    ttl_s: float = _DEFAULT_TTL_S,
    deep_copy: bool = True,
) -> None:
    if len(_CACHE) >= _MAX_WORKSPACES * 4:
        # Evict oldest expiry entries
        oldest = sorted(_CACHE.items(), key=lambda kv: kv[1][1])[:32]
        for k, _ in oldest:
            _CACHE.pop(k, None)
    stored = copy.deepcopy(payload) if deep_copy else payload
    _CACHE[(ontology_id, namespace)] = (catalog_revision(ontology_id), time.monotonic() + ttl_s, stored)
