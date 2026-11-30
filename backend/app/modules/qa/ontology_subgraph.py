"""Unified Ontology Knowledge Graph & OAG Semantic Subgraph Engine.

Serves as the single permission-safe, revision-keyed graph representation of an Ontology for BOTH:
1. Visual Ontology Graph Exploration (`GET /api/ontology/v1/ontology/full-graph` in OntologyOverview);
2. AI Ontology-Augmented Generation (`extract_subgraph` for `discovery_answer` and `goal_runtime`),
   including Object-bound Functions/Metrics/Conditions/Actions/Rules/Events/Interfaces, Data Readiness,
   Glossary Grounding, and BFS Multi-Hop Navigation Pathfinding.
"""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
import json
import re
import time
from typing import Any

from sqlalchemy import func, select

from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Forbidden
from app.core.schema_probe import relation_exists
from app.modules.qa import catalog_revision
from app.modules.static import capabilities as cap
from app.modules.static.catalog_cache import (
    get_cached_catalog,
    invalidate_ontology_catalog,
    set_cached_catalog,
)

_GRAPH_CACHE: dict[tuple[int, str, str], tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_S = 30.0
_MAX_CACHE_ENTRIES = 64


def invalidate_ontology_graph(oid: int) -> None:
    """Drop cached graph snapshots for an ontology after tuning/synonym/certified-QA mutations."""
    stale = [key for key in _GRAPH_CACHE if key[0] == oid]
    for key in stale:
        _GRAPH_CACHE.pop(key, None)
    # The catalog revision trigger broadcasts when the mutation actually commits.
    invalidate_ontology_catalog(oid, broadcast=False)


def _auth_signature(session, user, request=None) -> str:
    key_ctx = getattr(request.state, "api_key", None) if request is not None else None
    return cap.catalog_scope_key(user, key_ctx, False, session.info.get("data_purpose"))


def _can_view(user, page: str) -> bool:
    return user.func.get(page, "none") in ("view", "manage")


async def _load_bound_objects(session, object_codes: set[str]) -> dict[str, str]:
    """Check which objects currently have governed/external read bindings configured."""
    if not object_codes:
        return {}
    oid = require_ontology_id(session)
    bound: dict[str, str] = {}
    try:
        from app.modules.data.models import ExternalReadBinding, GovernedBinding

        if await relation_exists(session, "public.governed_binding"):
            for code in await session.scalars(
                select(GovernedBinding.object_code).where(
                    GovernedBinding.ontology_id == oid,
                    GovernedBinding.object_code.in_(sorted(object_codes)),
                )
            ):
                bound[code] = "governed"
        if await relation_exists(session, "public.external_read_binding"):
            for code in await session.scalars(
                select(ExternalReadBinding.object_code).where(
                    ExternalReadBinding.ontology_id == oid,
                    ExternalReadBinding.object_code.in_(sorted(object_codes)),
                )
            ):
                bound.setdefault(code, "external")
    except Exception:
        pass
    return bound


async def _load_metric_base_objects(session, metric_codes: list[str], objects_by_id: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Resolve each Metric's base ObjectType from its definition metadata."""
    if not metric_codes or not objects_by_id:
        return {}
    from app.modules.static.models import Metric

    name_to_id: dict[str, str] = {}
    for oid, obj in objects_by_id.items():
        name_to_id[oid.lower()] = oid
        name_to_id[obj["name"].lower()] = oid
        if obj.get("api"):
            name_to_id[obj["api"].lower()] = oid

    out: dict[str, str] = {}
    rows = list(await session.scalars(select(Metric).where(Metric.code.in_(metric_codes))))
    for m in rows:
        meta = {r.get("k"): r.get("v") for r in (m.def_rows or []) if isinstance(r, dict)}
        base_raw = str(meta.get("基础对象") or "").strip().lower()
        if base_raw and base_raw in name_to_id:
            out[m.code] = name_to_id[base_raw]
    return out


async def _load_authorized_relations(session, user, visible_objects: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    if not _can_view(user, "link-types") or not visible_objects:
        return []
    from app.modules.static.models import DefStatus, LinkType

    rows = list(
        await session.scalars(
            select(LinkType)
            .where(LinkType.status == DefStatus.published)
            .order_by(LinkType.seq, LinkType.id)
        )
    )
    fields = {
        oid: {
            p["api"]
            for p in obj.get("properties", [])
            if p.get("governanceMask", "none") == "none"
        }
        for oid, obj in visible_objects.items()
    }
    pks = {
        oid: next((p["api"] for p in obj.get("properties", []) if p.get("pk")), None)
        for oid, obj in visible_objects.items()
    }
    out: list[dict[str, Any]] = []
    for row in rows:
        link_mode = str(getattr(row, "link_mode", None) or "value_join")
        pointer_spec = getattr(row, "pointer_spec_json", None)
        if link_mode in ("dynamic_es_index", "dynamic_iotdb_path") and isinstance(pointer_spec, dict):
            if row.from_code not in visible_objects or visible_objects[row.from_code].get("rowAccess") == "none":
                continue
            if row.to_code in visible_objects and visible_objects[row.to_code].get("rowAccess") == "none":
                continue
            src_ptr_prop = str(pointer_spec.get("sourcePointerProp") or row.from_prop or "").strip()
            if src_ptr_prop and src_ptr_prop in fields.get(row.from_code, set()):
                out.append(
                    {
                        "id": row.code,
                        "name": row.display_name,
                        "description": row.description or "",
                        "from": row.from_code,
                        "to": row.to_code,
                        "fromProp": src_ptr_prop,
                        "toProp": row.to_prop or src_ptr_prop,
                        "cardinality": row.cardinality.value,
                        "linkMode": link_mode,
                        "pointerSpec": {
                            "pointerKind": pointer_spec.get("pointerKind"),
                            "sourcePointerProp": src_ptr_prop,
                            "targetDatasourceCode": pointer_spec.get("targetDatasourceCode"),
                            "allowedPattern": pointer_spec.get("allowedPattern"),
                            **({"measurements": pointer_spec["measurements"]} if pointer_spec.get("measurements") else {}),
                        },
                    }
                )
            continue
        if row.from_code not in visible_objects or row.to_code not in visible_objects:
            continue
        if visible_objects[row.from_code].get("rowAccess") == "none":
            continue
        if visible_objects[row.to_code].get("rowAccess") == "none":
            continue
        if row.via:
            if row.via not in visible_objects or visible_objects[row.via].get("rowAccess") == "none":
                continue
            src_pk = row.from_prop or pks.get(row.from_code)
            dst_pk = row.to_prop or pks.get(row.to_code)
            via_fields = fields.get(row.via, set())
            via_from = next((c for c in (row.from_prop, src_pk, f"{row.from_code}_id") if c and c in via_fields), None)
            via_to = next(
                (c for c in (row.to_prop, dst_pk, f"{row.to_code}_id") if c and c in via_fields and c != via_from),
                None,
            )
            if (
                src_pk in fields.get(row.from_code, set())
                and dst_pk in fields.get(row.to_code, set())
                and via_from
                and via_to
            ):
                out.append(
                    {
                        "id": row.code,
                        "name": row.display_name,
                        "description": row.description or "",
                        "from": row.from_code,
                        "to": row.to_code,
                        "fromProp": src_pk,
                        "toProp": dst_pk,
                        "via": row.via,
                        "viaFromProp": via_from,
                        "viaToProp": via_to,
                        "cardinality": row.cardinality.value,
                    }
                )
        elif row.from_prop in fields.get(row.from_code, set()) and row.to_prop in fields.get(row.to_code, set()):
            out.append(
                {
                    "id": row.code,
                    "name": row.display_name,
                    "description": row.description or "",
                    "from": row.from_code,
                    "to": row.to_code,
                    "fromProp": row.from_prop,
                    "toProp": row.to_prop,
                    "cardinality": row.cardinality.value,
                }
            )
    return out


async def _load_glossary_and_phrases(session, user) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    glossary: list[dict[str, Any]] = []
    phrases: list[dict[str, Any]] = []
    if _can_view(user, "glossary"):
        from app.modules.static.models import Knowledge, KnowledgeStatus

        rows = list(
            await session.scalars(
                select(Knowledge)
                .where(Knowledge.status == KnowledgeStatus.published)
                .order_by(Knowledge.seq, Knowledge.id)
            )
        )
        for row in rows:
            glossary.append(
                {
                    "id": row.code,
                    "name": row.name,
                    "type": row.type.value if hasattr(row.type, "value") else str(row.type),
                    "synonyms": list(row.synonyms or []),
                    "definition": (row.definition or "")[:800],
                    **({"calc": row.calc[:200]} if row.calc else {}),
                    "applies": [
                        {
                            "kind": a.target_kind.value if hasattr(a.target_kind, "value") else str(a.target_kind),
                            "id": a.target_code,
                            "name": a.target_name,
                        }
                        for a in (row.applies or [])
                    ],
                }
            )
    if _can_view(user, "dimensions"):
        from app.modules.static.models import DefStatus, Dimension, DimMapping

        rows = await session.execute(select(DimMapping, Dimension.code, Dimension.display_name)
            .join(Dimension, Dimension.id == DimMapping.dimension_id)
            .where(DimMapping.ontology_id == require_ontology_id(session), Dimension.ontology_id == require_ontology_id(session),
                   Dimension.status == DefStatus.published,
                   DimMapping.draft_cr.is_(None) | (DimMapping.draft_cr == ""))
            .order_by(DimMapping.seq, DimMapping.id))
        for row, dim_id, dim_name in rows:
            if row.phrase and row.targets and not (row.conflict and not row.resolve):
                phrases.append({"phrase": row.phrase, "targets": list(row.targets)[:8],
                                "dimensionId": dim_id, "dimensionName": dim_name})
    return glossary, phrases


async def _load_tuning_assets(
    session, oid: int, authorized_metric_ids: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load ontology-scoped QA synonyms, certified QA references, and default navigation paths."""
    synonyms: list[dict[str, Any]] = []
    certified: list[dict[str, Any]] = []
    preferred_paths: list[dict[str, Any]] = []
    try:
        from app.modules.qa.models import CertStatus, QaCert, QaSynonymLink

        if await relation_exists(session, "public.qa_synonym_link"):
            rows = list(
                await session.scalars(
                    select(QaSynonymLink)
                    .where(QaSynonymLink.ontology_id == oid)
                    .order_by(QaSynonymLink.id)
                    .limit(200)
                )
            )
            for row in rows:
                if row.word and row.target:
                    synonyms.append({"word": row.word.strip(), "target": row.target.strip()})
        if await relation_exists(session, "public.qa_cert"):
            cert_rows = list(
                await session.scalars(
                    select(QaCert)
                    .where(QaCert.ontology_id == oid, QaCert.status == CertStatus.certified)
                    .order_by(QaCert.hits.desc(), QaCert.id)
                    .limit(150)
                )
            )
            for c in cert_rows:
                if c.metric_code and c.metric_code not in authorized_metric_ids:
                    continue
                certified.append(
                    {
                        "code": c.code,
                        "question": c.question,
                        "variants": [v.question for v in (c.variants or []) if v.question][:8],
                        **({"metricCode": c.metric_code} if c.metric_code else {}),
                        "semPlan": c.sem_plan if isinstance(c.sem_plan, dict) else {},
                        **({"note": c.note[:200]} if c.note else {}),
                    }
                )
    except Exception:
        pass
    try:
        from app.modules.static.models import QaPath

        if await relation_exists(session, "public.onto_qa_path"):
            path_rows = list(
                await session.scalars(
                    select(QaPath)
                    .where(QaPath.ontology_id == oid, QaPath.is_default.is_(True))
                    .order_by(QaPath.id)
                    .limit(40)
                )
            )
            for p in path_rows:
                if p.group_key:
                    preferred_paths.append({"group": p.group_key, "hint": (p.hint or "默认路径")[:160]})
    except Exception:
        pass
    return synonyms, certified, preferred_paths


async def _load_dimension_enums(
    session, oid: int, user, objects_by_id: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Load field-bound enums and general dictionaries as distinct semantic references."""
    if not _can_view(user, "dimensions"):
        return []
    try:
        from sqlalchemy import or_
        from app.modules.static.models import DefStatus, Dimension, DimValue, DimValueStatus, ObjectType, Property

        dims = list(
            await session.execute(
                select(Dimension.id, Dimension.code, Dimension.api_name, Dimension.display_name,
                       Dimension.description, Dimension.object_id, Dimension.object_name, Dimension.attr,
                       Dimension.source_column, ObjectType.code.label("object_code"))
                .outerjoin(ObjectType, (ObjectType.id == Dimension.object_id) & (ObjectType.ontology_id == oid))
                .where(Dimension.ontology_id == oid, Dimension.status == DefStatus.published)
                .order_by(Dimension.seq, Dimension.id)
            )
        )
        if not dims:
            return []

        obj_lookup: dict[str, str] = {}
        for obj_code, obj in objects_by_id.items():
            obj_lookup[obj_code.lower()] = obj_code
            if obj.get("name"):
                obj_lookup[str(obj["name"]).strip().lower()] = obj_code
            if obj.get("api"):
                obj_lookup[str(obj["api"]).strip().lower()] = obj_code

        bound_dims: dict[int, list[dict[str, Any]]] = {}
        seen_bindings: set[tuple[int, str, str]] = set()
        dim_by_key: dict[str, list[Any]] = {}

        def _attach_binding(dim_row: Any, obj_code: str, prop_meta: dict[str, Any]) -> None:
            prop_api = str(prop_meta.get("api") or "").strip()
            if not prop_api or objects_by_id[obj_code].get("rowAccess") == "none":
                return
            bkey = (dim_row.id, obj_code, prop_api)
            if bkey in seen_bindings:
                return
            seen_bindings.add(bkey)
            bound_dims.setdefault(dim_row.id, []).append(
                {
                    "dimId": dim_row.code,
                    "dimName": dim_row.display_name,
                    "objectType": obj_code,
                    "objectName": objects_by_id[obj_code]["name"],
                    "property": prop_api,
                    "propertyName": prop_meta["name"],
                    "values": [],
                }
            )

        for dim in dims:
            for k in (dim.code, dim.api_name, dim.display_name):
                norm_k = str(k or "").strip().lower()
                if norm_k:
                    dim_by_key.setdefault(norm_k, []).append(dim)
            obj_code = None
            if dim.object_code in objects_by_id:
                obj_code = dim.object_code
            elif dim.object_name:
                obj_code = obj_lookup.get(dim.object_name.strip().lower())
            if not obj_code or obj_code not in objects_by_id:
                continue
            obj = objects_by_id[obj_code]
            props = obj.get("properties") or []
            src_col = (dim.source_column or "").strip().split(".")[-1].lower()
            candidates = {
                c
                for c in (
                    (dim.attr or "").strip().lower(),
                    (dim.api_name or "").strip().lower(),
                    src_col,
                )
                if c
            }
            matched_prop = next(
                (
                    p
                    for p in props
                    if str(p.get("api") or "").strip().lower() in candidates
                    or str(p.get("name") or "").strip().lower() in candidates
                ),
                None,
            )
            if matched_prop:
                _attach_binding(dim, obj_code, matched_prop)

        # Also bind shared codelist/dimension enums declared via Property.enum_name on visible unmasked properties
        prop_enum_rows = (
            await session.execute(
                select(ObjectType.code, Property.api_name, Property.enum_name)
                .join(ObjectType, ObjectType.id == Property.object_type_id)
                .where(
                    ObjectType.ontology_id == oid,
                    ObjectType.code.in_(list(objects_by_id)),
                    Property.enum_name.is_not(None),
                    Property.enum_name != "",
                )
            )
        ).all()
        for obj_code, prop_api, enum_name in prop_enum_rows:
            if obj_code not in objects_by_id or not enum_name:
                continue
            matched_prop = next(
                (p for p in (objects_by_id[obj_code].get("properties") or []) if p.get("api") == prop_api),
                None,
            )
            if not matched_prop:
                continue
            for dim in dim_by_key.get(str(enum_name).strip().lower(), ()):
                _attach_binding(dim, obj_code, matched_prop)

        # A dictionary attached to a hidden property must not reappear as an unbound dictionary.
        declared_enums = set(await session.scalars(
            select(Property.enum_name)
            .where(Property.ontology_id == oid, Property.enum_name.is_not(None), Property.enum_name != "")
            .distinct()
        ))
        declared_ids = {
            dim.id for name in declared_enums
            for dim in dim_by_key.get(name.strip().lower(), ())
        }
        for dim in dims:
            if (dim.id not in bound_dims and dim.id not in declared_ids
                    and not dim.object_id and not (dim.object_name or "").strip()
                    and not (dim.source_column or "").strip()):
                bound_dims[dim.id] = [{
                    "dimId": dim.code, "dimName": dim.display_name, "api": dim.api_name,
                    "description": (dim.description or "")[:240], "values": [],
                    "referenceOnly": True,
                }]

        if not bound_dims:
            return []

        # Limit each dictionary independently, so a large dictionary cannot hide all later ones.
        values = select(
            DimValue.dimension_id, DimValue.code, DimValue.name, DimValue.synonyms,
            func.row_number().over(partition_by=DimValue.dimension_id, order_by=(DimValue.seq, DimValue.id)).label("rank"),
        ).where(
            DimValue.ontology_id == oid,
            DimValue.dimension_id.in_(bound_dims),
            DimValue.status == DimValueStatus.enabled,
            or_(DimValue.until_release.is_(None), DimValue.until_release == ""),
            or_(DimValue.draft_cr.is_(None), DimValue.draft_cr == ""),
        ).subquery()
        val_rows = await session.execute(select(values).where(values.c.rank <= 32)
                                         .order_by(values.c.dimension_id, values.c.rank))
        for val in val_rows:
            entries = bound_dims.get(val.dimension_id)
            if not entries:
                continue
            syns = [str(s).strip() for s in (val.synonyms or []) if isinstance(s, str) and s.strip()][:6]
            item = {
                "code": str(val.code).strip(),
                "name": str(val.name).strip(),
                **({"synonyms": syns} if syns else {}),
            }
            for entry in entries:
                entry["values"].append(dict(item))
        return [entry for entries in bound_dims.values() for entry in entries
                if entry["values"] or entry.get("referenceOnly")]
    except Exception:
        return []


def match_enum_anchors(
    corpus: str,
    dim_enums: list[dict[str, Any]],
    objects_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deterministically anchor dimension/codelist & lifecycle enum mentions in the user question."""
    low = (corpus or "").lower()
    if not low:
        return []
    anchors: list[tuple[int, dict[str, Any]]] = []
    seen: set[tuple[str, str, str]] = set()

    def _term_hits(term: str) -> bool:
        t = term.strip().lower()
        if len(t) < 2:
            return False
        if t.isascii():
            return bool(re.search(rf"(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])", low))
        return t in low

    for entry in dim_enums or []:
        oid = entry.get("objectType")
        prop = entry.get("property")
        if not oid or not prop or oid not in objects_by_id:
            continue
        for val in entry.get("values") or []:
            code = str(val.get("code") or "").strip()
            name = str(val.get("name") or "").strip()
            terms = [name, *(val.get("synonyms") or []), code]
            best_term = next((t for t in terms if isinstance(t, str) and _term_hits(t)), None)
            if not best_term:
                continue
            dedup_key = (oid, prop, code or name)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            anchors.append(
                (
                    len(best_term),
                    {
                        "matchedTerm": best_term,
                        "objectType": oid,
                        "objectName": entry.get("objectName") or objects_by_id[oid]["name"],
                        "property": prop,
                        "propertyName": entry.get("propertyName") or prop,
                        "value": code or name,
                        "label": name or code,
                        **({"code": code} if code and code != name else {}),
                        "source": "dimension",
                        "dimensionId": entry.get("dimId"),
                        "dimensionName": entry.get("dimName"),
                    },
                )
            )

    for oid, obj in objects_by_id.items():
        lc = obj.get("lifecycle")
        if not isinstance(lc, dict) or not lc.get("field"):
            continue
        lc_field = str(lc["field"])
        prop_meta = next((p for p in obj.get("properties") or [] if p.get("api") == lc_field), None)
        if prop_meta is None:
            continue
        for st in lc.get("states") or []:
            key = str(st.get("key") or "").strip()
            name = str(st.get("name") or "").strip()
            best_term = next((t for t in (name, key) if t and _term_hits(t)), None)
            if not best_term:
                continue
            dedup_key = (oid, lc_field, key or name)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            anchors.append(
                (
                    len(best_term),
                    {
                        "matchedTerm": best_term,
                        "objectType": oid,
                        "objectName": obj["name"],
                        "property": lc_field,
                        "propertyName": prop_meta.get("name") or lc_field,
                        "value": key or name,
                        "label": name or key,
                        "source": "lifecycle",
                    },
                )
            )

    anchors.sort(key=lambda pair: (-pair[0], pair[1]["objectType"], pair[1]["property"]))
    return [item for _, item in anchors[:16]]


async def _load_lifecycles(session, user, object_codes: set[str]) -> dict[str, dict[str, Any]]:
    if not object_codes or not _can_view(user, "object-types"):
        return {}
    from app.modules.dynamic.rules_models import Lifecycle, LifecycleVersion

    rows = await session.execute(
        select(Lifecycle.code, Lifecycle.field, LifecycleVersion.snapshot)
        .join(LifecycleVersion, LifecycleVersion.lifecycle_id == Lifecycle.id)
        .where(Lifecycle.code.in_(sorted(object_codes)), LifecycleVersion.version == Lifecycle.version)
    )
    out: dict[str, dict[str, Any]] = {}
    for code, field, snapshot in rows:
        if not isinstance(snapshot, dict):
            continue
        states = [
            {"key": s.get("key") or s.get("name"), "name": s.get("name"), "kind": s.get("kind")}
            for s in (snapshot.get("states") or [])[:16]
            if isinstance(s, dict)
        ]
        transitions = [
            {
                "from": t.get("from"),
                "to": t.get("to"),
                "by": t.get("by"),
                **({"guard": t.get("guard")} if t.get("guard") else {}),
            }
            for t in (snapshot.get("transitions") or [])[:20]
            if isinstance(t, dict)
        ]
        if states:
            out[code] = {"field": field, "states": states, "transitions": transitions}
    return out


def _infer_function_objects(fn: dict[str, Any], objects_by_id: dict[str, dict[str, Any]]) -> list[str]:
    """Bind a Function to ObjectTypes via explicit parameter `objectType`, PK argument names, or title/desc match."""
    matched: list[str] = []
    pk_to_objs: dict[str, list[str]] = {}
    for oid, obj in objects_by_id.items():
        pk = obj.get("primaryKey")
        if pk:
            pk_to_objs.setdefault(pk.lower(), []).append(oid)
        pk_to_objs.setdefault(f"{oid.lower()}_id", []).append(oid)

    for inp in fn.get("inputs") or []:
        if not isinstance(inp, dict):
            continue
        explicit = inp.get("objectType")
        if explicit and explicit in objects_by_id and explicit not in matched:
            matched.append(explicit)
        pname = str(inp.get("name") or "").lower()
        for oid in pk_to_objs.get(pname, []):
            if oid not in matched:
                matched.append(oid)

    if not matched:
        text_blob = f"{fn.get('title') or ''} {fn.get('name') or ''} {fn.get('description') or ''}".lower()
        for oid, obj in objects_by_id.items():
            if (obj["name"] and obj["name"].lower() in text_blob) or oid.lower() in text_blob:
                matched.append(oid)
    return matched


def _compute_navigation_paths(
    object_ids: list[str],
    objects_by_id: dict[str, dict[str, Any]],
    relations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute explicit 1-hop and 2-hop LinkType navigation paths across anchored objects."""
    if not relations or len(object_ids) < 2:
        return []
    paths: list[dict[str, Any]] = []
    adj: dict[str, list[dict[str, Any]]] = {oid: [] for oid in object_ids}
    for rel in relations:
        src, dst = rel["from"], rel["to"]
        if src in adj and dst in adj:
            src_name = objects_by_id[src]["name"]
            dst_name = objects_by_id[dst]["name"]
            hop_fwd = {
                "relationId": rel["id"],
                "relationName": rel["name"],
                "fromObject": src,
                "toObject": dst,
                "direction": "forward",
                "cardinality": rel["cardinality"],
                "join": f"{src}.{rel['fromProp']} = {dst}.{rel['toProp']}",
                "label": f"{src_name} ──[{rel['name']} ({rel['cardinality']})]──▶ {dst_name}",
            }
            paths.append({"hops": 1, **hop_fwd})
            adj[src].append(hop_fwd)
            if src != dst:
                rev_card = {"1:N": "N:1", "N:1": "1:N"}.get(rel["cardinality"], rel["cardinality"])
                hop_rev = {
                    "relationId": rel["id"],
                    "relationName": rel["name"],
                    "fromObject": dst,
                    "toObject": src,
                    "direction": "reverse",
                    "cardinality": rev_card,
                    "join": f"{dst}.{rel['toProp']} = {src}.{rel['fromProp']}",
                    "label": f"{dst_name} ──[{rel['name']} (反向 {rev_card})]──▶ {src_name}",
                }
                adj[dst].append(hop_rev)

    # Add 2-hop shortest navigation paths between non-adjacent object pairs
    direct_pairs = {(p["fromObject"], p["toObject"]) for p in paths} | {
        (p["toObject"], p["fromObject"]) for p in paths
    }
    seen_2hop: set[tuple[str, str]] = set()
    for start in object_ids:
        if len(paths) >= 24:
            break
        queue = deque([(start, [])])
        visited = {start}
        while queue:
            curr, trail = queue.popleft()
            if len(trail) >= 2:
                continue
            for edge in adj.get(curr, []):
                nxt = edge["toObject"]
                if nxt in visited:
                    continue
                visited.add(nxt)
                new_trail = [*trail, edge]
                if len(new_trail) == 2 and (start, nxt) not in direct_pairs and (start, nxt) not in seen_2hop:
                    seen_2hop.add((start, nxt))
                    seen_2hop.add((nxt, start))
                    via_obj = objects_by_id[new_trail[0]["toObject"]]["name"]
                    paths.append(
                        {
                            "hops": 2,
                            "fromObject": start,
                            "viaObject": new_trail[0]["toObject"],
                            "toObject": nxt,
                            "steps": [
                                {
                                    "relationId": s["relationId"],
                                    "objectType": s["fromObject"],
                                    "direction": s["direction"],
                                }
                                for s in new_trail
                            ],
                            "label": f"{objects_by_id[start]['name']} ──[{new_trail[0]['relationName']}]──▶ {via_obj} ──[{new_trail[1]['relationName']}]──▶ {objects_by_id[nxt]['name']}",
                        }
                    )
                queue.append((nxt, new_trail))
    return paths[:24]


def _default_capability_kind(runtime_mode: str) -> str:
    return {
        "model_binding": "predict",
        "logic_flow": "logic_flow",
        "remote_job": "optimize",
        "llm": "semantic",
        "sandbox_py": "compute",
        "remote_http": "compute",
    }.get(runtime_mode or "local", "compute")


def _default_execution_profile(runtime_mode: str) -> str:
    if runtime_mode == "remote_job":
        return "heavy_async"
    if runtime_mode in ("llm", "logic_flow"):
        return "llm_sync"
    return "fast_sync"


async def _load_function_semantic_meta(session, fn_codes: list[str]) -> dict[str, dict[str, Any]]:
    """Extract optional semantic metadata (`boundObjectTypes`, `capabilityKind`, `executionProfile`, `aiUsageHint`) from latest FnVersion snapshots."""
    if not fn_codes:
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        from app.modules.functions.models import FnVersion, Function
        from app.modules.functions.service import version_order

        fns = list(
            await session.scalars(
                select(Function).where(Function.code.in_(fn_codes))
            )
        )
        if not fns:
            return {}
        id_to_code = {f.id: f.code for f in fns}
        latest_snap: dict[int, dict[str, Any]] = {}
        for ver in await session.scalars(
            select(FnVersion)
            .where(FnVersion.function_id.in_(list(id_to_code)))
            .order_by(*version_order())
        ):
            if ver.function_id not in latest_snap and isinstance(ver.snapshot, dict):
                latest_snap[ver.function_id] = ver.snapshot
        for fid, snap in latest_snap.items():
            code = id_to_code[fid]
            sem = snap.get("semantic") if isinstance(snap.get("semantic"), dict) else {}
            mb = snap.get("modelBinding") if isinstance(snap.get("modelBinding"), dict) else {}
            bound_raw = snap.get("boundObjectTypes") or sem.get("boundObjectTypes") or mb.get("boundObjectTypes") or []
            bound_objs = [str(x).strip() for x in bound_raw if isinstance(x, str) and x.strip()] if isinstance(bound_raw, list) else []
            cap_kind = str(snap.get("capabilityKind") or sem.get("capabilityKind") or "").strip()
            exec_prof = str(snap.get("executionProfile") or sem.get("executionProfile") or "").strip()
            usage_hint = str(snap.get("aiUsageHint") or sem.get("aiUsageHint") or "").strip()[:300]
            out[code] = {
                "boundObjectTypes": bound_objs,
                "capabilityKind": cap_kind,
                "executionProfile": exec_prof,
                "aiUsageHint": usage_hint,
            }
    except Exception:
        pass
    return out


async def _load_wave4_capabilities(
    session,
    oid: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load non-secret metadata for active fetch connectors, knowledge graphs, and IoTDB time-series sources."""
    connectors: list[dict[str, Any]] = []
    knowledge_graphs: list[dict[str, Any]] = []
    timeseries_sources: list[dict[str, Any]] = []

    try:
        if await relation_exists(session, "public.ext_operation"):
            from app.modules.integration.models import ExtSystem, ExtSystemStatus
            from app.modules.integration.protocol_transports import ExtOperation

            rows = (
                await session.execute(
                    select(ExtOperation, ExtSystem)
                    .join(ExtSystem, ExtSystem.id == ExtOperation.sys_id)
                    .where(
                        ExtOperation.ontology_id == oid,
                        ExtOperation.purpose == "fetch",
                        ExtOperation.status == "active",
                        ExtSystem.status != ExtSystemStatus.disabled,
                    )
                    .order_by(ExtSystem.code, ExtOperation.code)
                    .limit(120)
                )
            ).all()
            for op, sys_row in rows:
                proto = str(getattr(sys_row, "protocol", None) or "http_rest").lower()
                p_cfg = getattr(sys_row, "protocol_config_json", None) or {}
                op_cfg = op.protocol_op_json or {}
                out_schema = op.output_schema if isinstance(op.output_schema, dict) and op.output_schema else None
                if out_schema is not None and len(json.dumps(out_schema, ensure_ascii=False, default=str)) > 2000:
                    props = out_schema.get("properties") if isinstance(out_schema.get("properties"), dict) else None
                    out_schema = (
                        {"type": out_schema.get("type", "object"), "properties": list(props.keys())[:24], "truncated": True}
                        if props
                        else None
                    )
                entry: dict[str, Any] = {
                    "sysCode": sys_row.code,
                    "sysName": sys_row.name,
                    "opCode": op.code,
                    "name": op.name,
                    "description": (op.description or "")[:200],
                    "protocol": proto,
                    "inputSchema": op.input_schema or {},
                    **({"outputSchema": out_schema} if out_schema else {}),
                    "boundObjectTypes": [str(x) for x in (op.bound_object_types or []) if isinstance(x, str)],
                    **({"aiUsageHint": op.ai_usage_hint[:240]} if op.ai_usage_hint else {}),
                }
                if proto == "knowledge_graph":
                    entry["kgDialect"] = str(op_cfg.get("kgDialect") or p_cfg.get("kgDialect") or "graphrag_http").lower()
                    knowledge_graphs.append(entry)
                else:
                    connectors.append(entry)
    except Exception:
        pass

    try:
        from app.modules.data.models import Datasource, DsType

        ds_rows = list(
            await session.scalars(
                select(Datasource)
                .where(
                    Datasource.ontology_id == oid,
                    Datasource.type == DsType.iotdb,
                    Datasource.internal.is_(False),
                )
                .order_by(Datasource.code)
                .limit(32)
            )
        )
        for ds in ds_rows:
            ts_cfg = getattr(ds, "tsdb_config_json", None) or {}
            timeseries_sources.append(
                {
                    "code": ds.code,
                    "name": ds.name,
                    "model": str(ts_cfg.get("iotdbModel") or "tree").lower(),
                    "scope": (ds.database or "root.**")[:120],
                    **({"note": ds.note[:180]} if ds.note else {}),
                }
            )
    except Exception:
        pass

    return connectors, knowledge_graphs, timeseries_sources


async def build_authorized_graph(session, user, request=None) -> dict[str, Any]:
    """Build or retrieve the caller's complete Multi-Layer Ontology Knowledge Graph."""
    oid = require_ontology_id(session)
    rev = await catalog_revision.snapshot_token(session)
    sig = _auth_signature(session, user, request)
    now_mono = time.monotonic()
    if rev is not None:
        cached = _GRAPH_CACHE.get((oid, rev, sig))
        if cached and (now_mono - cached[0]) < _CACHE_TTL_S:
            return deepcopy(cached[1])
        l2_cached = get_cached_catalog(oid, f"auth_graph:{rev}:{sig}")
        if isinstance(l2_cached, dict):
            _GRAPH_CACHE[(oid, rev, sig)] = (now_mono, deepcopy(l2_cached))
            return l2_cached
    try:
        raw_cap = await cap.capabilities(session, user, request)
    except Forbidden:
        return {
            "objects": {},
            "relations": [],
            "interfaces": [],
            "metrics": [],
            "conditions": [],
            "functions": [],
            "actions": [],
            "rules": [],
            "events": [],
            "glossary": [],
            "phrases": [],
            "connectors": [],
            "knowledgeGraphs": [],
            "timeseriesSources": [],
        }

    raw_objects = raw_cap.get("objects", [])
    bound_map = await _load_bound_objects(session, {o["id"] for o in raw_objects})

    objects_by_id: dict[str, dict[str, Any]] = {}
    for obj in raw_objects:
        props = [
            {
                "api": p["api"],
                "name": p["name"],
                "type": p["type"],
                **({"unit": p["unit"]} if p.get("unit") else {}),
                **({"pk": True} if p.get("pk") else {}),
                **({"title": True} if p.get("title") else {}),
                **({"filterable": True} if p.get("filterable") else {}),
                **({"sortable": True} if p.get("sortable") else {}),
            }
            for p in obj.get("properties", [])
            if p.get("governanceMask", "none") == "none"
        ]
        pk = next((p["api"] for p in props if p.get("pk")), None)
        title = next((p["api"] for p in props if p.get("title")), None)
        objects_by_id[obj["id"]] = {
            "id": obj["id"],
            "api": obj.get("api") or obj["id"],
            "name": obj["name"],
            "group": obj.get("group") or "",
            "description": (obj.get("description") or "")[:200],
            "primaryKey": pk,
            "titleField": title,
            "rowAccess": obj.get("rowAccess"),
            "dataReady": obj["id"] in bound_map,
            "bindingMode": bound_map.get(obj["id"], "unbound"),
            "properties": props,
        }

    lifecycles = await _load_lifecycles(session, user, set(objects_by_id))
    for code, lc in lifecycles.items():
        if code in objects_by_id:
            objects_by_id[code]["lifecycle"] = lc

    # L1 workspace auxiliary metadata cache (always intersected per-user below; never leaks permissions!)
    aux_cache_key = f"workspace_aux:{rev}" if rev is not None else None
    workspace_aux = get_cached_catalog(oid, aux_cache_key) if aux_cache_key else None
    if not isinstance(workspace_aux, dict):
        raw_fn_codes = [fn["id"] for fn in raw_cap.get("functions", []) if fn.get("id")]
        fn_sem_meta = await _load_function_semantic_meta(session, raw_fn_codes)
        raw_connectors, raw_kgs, raw_ts = await _load_wave4_capabilities(session, oid)
        workspace_aux = {
            "fnSemMeta": fn_sem_meta,
            "connectors": raw_connectors,
            "knowledgeGraphs": raw_kgs,
            "timeseriesSources": raw_ts,
        }
        if aux_cache_key and rev == await catalog_revision.snapshot_token(session):
            set_cached_catalog(oid, aux_cache_key, workspace_aux, ttl_s=120.0)
    else:
        fn_sem_meta = workspace_aux.get("fnSemMeta") or {}
        missing_fn_codes = [
            fn["id"] for fn in raw_cap.get("functions", []) if fn.get("id") and fn["id"] not in fn_sem_meta
        ]
        if missing_fn_codes:
            fn_sem_meta = {**fn_sem_meta, **(await _load_function_semantic_meta(session, missing_fn_codes))}

    if objects_by_id:
        from app.modules.static.models import ConflictStrategy, ObjectType

        cs_rows = (
            await session.execute(
                select(ObjectType.code, ObjectType.conflict_strategy).where(
                    ObjectType.ontology_id == oid,
                    ObjectType.code.in_(list(objects_by_id)),
                )
            )
        ).all()
        for code, cs in cs_rows:
            if code in objects_by_id:
                is_user_wins = cs == ConflictStrategy.user_edit_wins
                objects_by_id[code]["conflictStrategy"] = "user_edit_wins" if is_user_wins else "latest_source_ts"
                objects_by_id[code]["conflictStrategyLabel"] = "用户编辑优先" if is_user_wins else "源系统优先"

    relations = await _load_authorized_relations(session, user, objects_by_id)
    glossary, phrases = await _load_glossary_and_phrases(session, user)
    dim_enums = await _load_dimension_enums(session, oid, user, objects_by_id)

    raw_metrics = raw_cap.get("metrics", [])
    synonyms, certified, preferred_paths = await _load_tuning_assets(
        session, oid, {m["id"] for m in raw_metrics if m.get("id")}
    )
    metric_bases = await _load_metric_base_objects(session, [m["id"] for m in raw_metrics], objects_by_id)
    for g_item in glossary:
        obj_targets = [a["id"] for a in g_item.get("applies", []) if a["kind"] == "object-type" and a["id"] in objects_by_id]
        met_targets = [a["id"] for a in g_item.get("applies", []) if a["kind"] == "metric"]
        if len(obj_targets) == 1:
            for mid in met_targets:
                metric_bases.setdefault(mid, obj_targets[0])

    metrics = [
        {**m, "objectType": metric_bases.get(m["id"])}
        for m in raw_metrics
    ]

    obj_ref_to_code: dict[str, str] = {}
    for ocode, ometa in objects_by_id.items():
        obj_ref_to_code[str(ocode).strip().lower()] = ocode
        oapi = str(ometa.get("api") or "").strip()
        if oapi:
            obj_ref_to_code.setdefault(oapi.lower(), ocode)

    def _norm_bound_objs(refs: list[Any] | None) -> list[str]:
        matched: list[str] = []
        for ref in refs or []:
            key = str(ref or "").strip().lower()
            if not key:
                continue
            canon = obj_ref_to_code.get(key)
            if canon and canon not in matched:
                matched.append(canon)
        return matched

    functions = []
    for fn in raw_cap.get("functions", []):
        if user.function_allowlist is not None and fn["id"] not in user.function_allowlist:
            continue
        if (fn.get("machine") or {}).get("unavailable"):
            continue
        sem_meta = fn_sem_meta.get(fn["id"], {})
        runtime_mode = str(fn.get("runtimeMode") or "local")
        inferred_objs = _infer_function_objects(fn, objects_by_id)
        explicit_bound = _norm_bound_objs(fn.get("boundObjectTypes") or sem_meta.get("boundObjectTypes"))
        merged_objs = list(dict.fromkeys([*explicit_bound, *inferred_objs]))
        cap_kind = str(fn.get("capabilityKind") or sem_meta.get("capabilityKind") or _default_capability_kind(runtime_mode))
        exec_prof = str(fn.get("executionProfile") or sem_meta.get("executionProfile") or _default_execution_profile(runtime_mode))
        usage_hint = str(fn.get("aiUsageHint") or sem_meta.get("aiUsageHint") or "").strip()[:300]
        functions.append(
            {
                **fn,
                "objectTypes": merged_objs,
                "boundObjectTypes": explicit_bound or merged_objs,
                "capabilityKind": cap_kind,
                "executionProfile": exec_prof,
                "aiUsageHint": usage_hint,
            }
        )

    # Filter Wave 4 external capabilities strictly by caller read permission & visible objects
    can_read_external = (
        (user.api_scopes is None or "objects:read" in user.api_scopes)
        and (_can_view(user, "qa-workbench") or _can_view(user, "object-search") or _can_view(user, "external-systems"))
    )
    visible_connectors = [
        {
            **c,
            "boundObjectTypes": _norm_bound_objs(c.get("boundObjectTypes")),
        }
        for c in (workspace_aux.get("connectors") or [])
    ] if can_read_external else []
    visible_kgs = [
        {
            **kg,
            "boundObjectTypes": _norm_bound_objs(kg.get("boundObjectTypes")),
        }
        for kg in (workspace_aux.get("knowledgeGraphs") or [])
    ] if can_read_external else []
    visible_ts = (
        list(workspace_aux.get("timeseriesSources") or [])
        if (user.api_scopes is None or "objects:read" in user.api_scopes)
        and (_can_view(user, "qa-workbench") or _can_view(user, "object-search") or _can_view(user, "connections"))
        else []
    )

    graph = {
        "objects": objects_by_id,
        "relations": relations,
        "interfaces": raw_cap.get("interfaces", []),
        "metrics": metrics,
        "conditions": raw_cap.get("conditions", []),
        "functions": functions,
        "actions": raw_cap.get("actions", []),
        "rules": raw_cap.get("rules", []),
        "events": raw_cap.get("events", []),
        "glossary": glossary,
        "phrases": phrases,
        "dimEnums": dim_enums,
        "synonyms": synonyms,
        "certified": certified,
        "preferredPaths": preferred_paths,
        "connectors": visible_connectors,
        "knowledgeGraphs": visible_kgs,
        "timeseriesSources": visible_ts,
    }

    if rev is not None and rev == await catalog_revision.snapshot_token(session):
        if len(_GRAPH_CACHE) >= _MAX_CACHE_ENTRIES:
            oldest_key = min(_GRAPH_CACHE, key=lambda k: _GRAPH_CACHE[k][0])
            _GRAPH_CACHE.pop(oldest_key, None)
        _GRAPH_CACHE[(oid, rev, sig)] = (now_mono, deepcopy(graph))
        set_cached_catalog(oid, f"auth_graph:{rev}:{sig}", graph, ttl_s=_CACHE_TTL_S)

    return graph


def _dim_label(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("name") or item.get("label") or item.get("dim") or item.get("id") or "").strip()
    return str(item or "").strip()


async def export_full_ontology_graph(session, user, request=None) -> dict[str, Any]:
    """Export the full Multi-Layer Ontology Knowledge Graph for the visual Ontology Graph canvas."""
    graph = await build_authorized_graph(session, user, request=request)
    objects = list(graph["objects"].values())
    relations = graph["relations"]
    capability_nodes: list[dict[str, Any]] = []
    capability_edges: list[dict[str, Any]] = []

    obj_ids = set(graph["objects"].keys())

    for iface in graph["interfaces"]:
        nid = f"interface:{iface['id']}"
        impls = [m for m in iface.get("implementations", []) if m.get("objectType") in obj_ids]
        if not impls:
            continue
        capability_nodes.append({
            "id": nid,
            "rawId": iface["id"],
            "kind": "interface",
            "name": iface["name"],
            "subtitle": f"{len(iface.get('properties', []))} 项共享属性",
            "description": iface.get("description") or "",
            "route": {"path": "/build/ontology/interfaces", "query": {"interface": iface["id"]}},
        })
        for m in impls:
            capability_edges.append({
                "id": f"edge:{m['objectType']}->{nid}",
                "from": m["objectType"],
                "to": nid,
                "kind": "implements",
                "name": "实现接口",
            })

    for act in graph["actions"]:
        target = act.get("object")
        if not target or target not in obj_ids:
            continue
        nid = f"action:{act['id']}"
        policy_mode = (act.get("policy") or {}).get("mode") if isinstance(act.get("policy"), dict) else act.get("policy")
        policy_label = {"auto": "自动执行", "confirm": "需人工确认", "suggest": "仅建议"}.get(str(policy_mode or ""), "需确认")
        capability_nodes.append({
            "id": nid,
            "rawId": act["id"],
            "kind": "action",
            "name": act["name"],
            "version": act.get("version"),
            "subtitle": f"{policy_label}" + (f" · {act['external']}" if act.get("external") else ""),
            "description": act.get("desc") or "",
            "params": [p["name"] for p in act.get("params", [])],
            "route": {"path": "/build/ontology/action-types", "query": {"action": act["id"]}},
        })
        capability_edges.append({
            "id": f"edge:{target}->{nid}",
            "from": target,
            "to": nid,
            "kind": "action",
            "name": "可执行动作",
        })

    def _fn_param_label(inp: dict[str, Any], b_oids: list[str]) -> str:
        explicit = inp.get("desc") or inp.get("label") or inp.get("title")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        raw_name = str(inp.get("name") or "").strip()
        if not raw_name:
            return "输入参数"
        search_oids = [*b_oids, *(oid for oid in graph["objects"] if oid not in b_oids)]
        for cand_oid in search_oids:
            cand_obj = graph["objects"].get(cand_oid)
            if not cand_obj:
                continue
            if raw_name in (cand_oid, cand_obj.get("api"), f"{cand_oid}_id", f"{cand_obj.get('api')}_id"):
                return f"{cand_obj['name']}主键"
            for prop in cand_obj.get("properties", []):
                if prop.get("api") == raw_name:
                    p_name = str(prop.get("name") or "")
                    if prop.get("pk") and p_name.isascii():
                        return f"{cand_obj['name']}主键"
                    return p_name or raw_name
        return raw_name

    for fn in graph["functions"]:
        bound_objs = [oid for oid in fn.get("objectTypes", []) if oid in obj_ids]
        nid = f"function:{fn['id']}"
        mode_label = {"local": "Python计算", "llm": "AI语义函数", "remote_http": "远程计算", "remote_job": "异步作业"}.get(
            fn.get("runtimeMode", "local"), "计算函数"
        )
        capability_nodes.append({
            "id": nid,
            "rawId": fn["id"],
            "kind": "function",
            "name": fn.get("title") or fn["name"],
            "version": fn.get("version"),
            "subtitle": mode_label,
            "description": fn.get("description") or "",
            "params": [_fn_param_label(p, bound_objs) for p in fn.get("inputs", []) if isinstance(p, dict)],
            "route": {"path": "/build/ontology/functions", "query": {"fn": fn["id"]}},
        })
        for oid in bound_objs:
            capability_edges.append({
                "id": f"edge:{oid}->{nid}",
                "from": oid,
                "to": nid,
                "kind": "function",
                "name": "计算函数",
            })

    for m in graph["metrics"]:
        nid = f"metric:{m['id']}"
        unit_suffix = f"（{m['unit']}）" if m.get("unit") else ""
        capability_nodes.append({
            "id": nid,
            "rawId": m["id"],
            "kind": "metric",
            "name": m["name"],
            "version": m.get("version"),
            "subtitle": f"指标{unit_suffix}",
            "description": "、".join(
                lbl for d in (m.get("dimensions") or m.get("dims") or []) if (lbl := _dim_label(d))
            ),
            "route": {"path": "/build/ontology/metrics", "query": {"metric": m["id"]}},
        })
        if m.get("objectType") in obj_ids:
            capability_edges.append({
                "id": f"edge:{m['objectType']}->{nid}",
                "from": m["objectType"],
                "to": nid,
                "kind": "metric",
                "name": "派生指标",
            })

    for cond in graph["conditions"]:
        target = cond.get("objectType")
        nid = f"condition:{cond['id']}"
        capability_nodes.append({
            "id": nid,
            "rawId": cond["id"],
            "kind": "condition",
            "name": cond.get("name") or cond["id"],
            "version": f"v{cond['version']}" if cond.get("version") else None,
            "subtitle": "业务条件",
            "description": cond.get("description") or "",
            "route": {"path": "/build/ontology/rules", "query": {"tab": "conditions"}},
        })
        if target in obj_ids:
            capability_edges.append({
                "id": f"edge:{target}->{nid}",
                "from": target,
                "to": nid,
                "kind": "condition",
                "name": "业务条件",
            })

    for rule in graph["rules"]:
        target = rule.get("object")
        nid = f"rule:{rule['id']}"
        capability_nodes.append({
            "id": nid,
            "rawId": rule["id"],
            "kind": "rule",
            "name": rule["name"],
            "version": f"v{rule['version']}" if rule.get("version") else None,
            "subtitle": f"{rule.get('trigger') or '监控'}规则",
            "description": rule.get("desc") or "",
            "route": {"path": "/build/ontology/rules", "query": {"rule": rule["id"]}},
        })
        if target in obj_ids:
            capability_edges.append({
                "id": f"edge:{target}->{nid}",
                "from": target,
                "to": nid,
                "kind": "rule",
                "name": "监控规则",
            })
        if rule.get("actionType") and f"action:{rule['actionType']}" in {n["id"] for n in capability_nodes}:
            capability_edges.append({
                "id": f"edge:{nid}->action:{rule['actionType']}",
                "from": nid,
                "to": f"action:{rule['actionType']}",
                "kind": "triggers",
                "name": "触发动作",
            })

    for ev in graph["events"]:
        target = ev.get("object")
        nid = f"event:{ev['id']}"
        capability_nodes.append({
            "id": nid,
            "rawId": ev["id"],
            "kind": "event",
            "name": ev["name"],
            "version": ev.get("version"),
            "subtitle": f"{ev.get('source') or '业务'}事件",
            "description": ev.get("description") or "",
            "route": {"path": "/build/ontology/event-types", "query": {"event": ev["id"]}},
        })
        if target in obj_ids:
            capability_edges.append({
                "id": f"edge:{target}->{nid}",
                "from": target,
                "to": nid,
                "kind": "event",
                "name": "关联事件",
            })

    from app.modules.ontology_algebra.ir_compiler import build_ir_summary, compile_link_axiom

    nav_paths = _compute_navigation_paths(list(obj_ids), graph["objects"], relations)
    return {
        "objects": objects,
        "relations": [
            {
                "id": r["id"],
                "name": r["name"],
                "from": r["from"],
                "to": r["to"],
                "fromProp": r["fromProp"],
                "toProp": r["toProp"],
                "cardinality": r["cardinality"],
                "description": r.get("description") or "",
                "status": "已发布",
                **compile_link_axiom(r),
            }
            for r in relations
        ],
        "capabilityNodes": capability_nodes,
        "capabilityEdges": capability_edges,
        "interfaces": [
            {
                "id": iface["id"],
                "name": iface["name"],
                "description": iface.get("description") or "",
                "properties": [
                    {"id": p["id"], "name": p["name"], "type": p["type"]}
                    for p in iface.get("properties", [])
                ],
                "implementations": [
                    {"objectType": m["objectType"], "name": m.get("name") or m["objectType"]}
                    for m in iface.get("implementations", [])
                    if m["objectType"] in obj_ids
                ],
            }
            for iface in graph["interfaces"]
            if any(m["objectType"] in obj_ids for m in iface.get("implementations", []))
        ],
        "glossary": graph["glossary"][:30],
        "navigationPaths": nav_paths,
        "irSummary": build_ir_summary(graph),
        "summary": {
            "objects": len(objects),
            "readyObjects": sum(1 for o in objects if o.get("dataReady")),
            "relations": len(relations),
            "interfaces": len(graph["interfaces"]),
            "actions": len(graph["actions"]),
            "functions": len(graph["functions"]),
            "metrics": len(graph["metrics"]),
            "conditions": len(graph["conditions"]),
            "rules": len(graph["rules"]),
            "events": len(graph["events"]),
            "glossary": len(graph["glossary"]),
        },
    }


def _extract_tokens(text: str) -> list[str]:
    cleaned = text.lower().strip()
    if not cleaned:
        return []
    words = re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", cleaned)
    grams: set[str] = set(words)
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        for size in (2, 3, 4):
            for idx in range(0, max(0, len(chunk) - size + 1)):
                grams.add(chunk[idx : idx + size])
    return sorted(grams, key=len, reverse=True)


def _match_score(haystack: str, full_query: str, tokens: list[str]) -> int:
    if not haystack:
        return 0
    low = haystack.lower()
    score = 0
    if low and low in full_query:
        score += 12 + len(low)
    for tok in tokens:
        if tok in low:
            score += len(tok)
    return score


def _mentions(term: str, corpus: str) -> bool:
    term = (term or "").strip().lower()
    if not term:
        return False
    if term.isascii():
        return bool(re.search(rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])", corpus))
    return term in corpus


def _named(resource, corpus: str) -> bool:
    return any(_mentions(resource.get(key), corpus) for key in ("id", "name", "api"))


async def _event_references(session, user, events, corpus, named_objects, readable_objects):
    from app.modules.governance.dynamic_guard import event_fields

    relevant = [
        event for event in events
        if (not event.get("object") or event["object"] in readable_objects)
        and event.get("rowAccess") != "none"
        and (user.event_allowlist is None or event["id"] in user.event_allowlist)
        and (_named(event, corpus) or event.get("object") in named_objects)
    ]
    references = []
    for event in sorted(relevant, key=lambda item: (not _named(item, corpus), item["id"]))[:8]:
        fields = event.get("payload") or []
        try:
            await event_fields(session, user, event["id"], fields, "read")
        except Forbidden:
            try:
                await event_fields(session, user, event["id"], [], "read")
            except Forbidden:
                continue
            allowed_fields = []
            for field in fields:
                try:
                    await event_fields(session, user, event["id"], [field], "read")
                except Forbidden:
                    continue
                allowed_fields.append(field)
            fields = allowed_fields
        references.append({
            **{key: event[key] for key in ("id", "name", "version", "object") if event.get(key) is not None},
            "payload": [{key: field[key] for key in ("api", "name", "type", "required") if key in field}
                        for field in fields],
            "referenceOnly": True,
        })
    return references


async def _automation_references(
    session,
    user,
    corpus,
    *,
    tokens: list[str] | None = None,
    selected_actions: set[str] | None = None,
    selected_objects: set[str] | None = None,
):
    if not _can_view(user, "rules") or not await relation_exists(session, "public.automation"):
        return []
    from app.modules.automation.models import Automation
    from app.modules.automation.service import authorize_read

    oid = require_ontology_id(session)
    candidates = list(
        (
            await session.execute(
                select(Automation.code, Automation.name).where(
                    Automation.ontology_id == oid, Automation.enabled.is_(True)
                )
            )
        ).all()
    )
    if not candidates:
        return []
    tok_list = tokens or []
    scored_codes: list[tuple[int, int, str]] = []
    for row in candidates:
        exact = 1 if (_mentions(row.code, corpus) or _mentions(row.name, corpus)) else 0
        tok_score = _match_score(f"{row.name} {row.code}", corpus, tok_list) if tok_list else 0
        if exact or tok_score >= 2 or len(candidates) <= 12:
            scored_codes.append((-exact, -tok_score, row.code))
    scored_codes.sort()
    inspect_codes = [code for _, _, code in scored_codes[:16]]
    if not inspect_codes:
        return []
    rows = await session.scalars(
        select(Automation)
        .where(
            Automation.ontology_id == oid,
            Automation.enabled.is_(True),
            Automation.code.in_(inspect_codes),
        )
        .order_by(Automation.code)
    )
    row_by_code = {r.code: r for r in rows}
    sel_actions = selected_actions or set()
    sel_objects = selected_objects or set()

    def _plan_touches_selected(definition: Any) -> bool:
        if not isinstance(definition, dict):
            return False
        raw = json.dumps(definition, ensure_ascii=False, default=str)
        return any(code in raw for code in sel_actions) or any(oid_ref in raw for oid_ref in sel_objects)

    references = []
    for neg_exact, neg_tok, code in scored_codes:
        if len(references) >= 8:
            break
        row = row_by_code.get(code)
        if row is None:
            continue
        directly_matched = (neg_exact < 0) or (neg_tok <= -2)
        if not directly_matched and not _plan_touches_selected(row.definition):
            continue
        try:
            plan = await authorize_read(session, user, row.definition, ancestors=(row.code,))
        except AppError:
            continue
        references.append({
            "id": row.code,
            "name": row.name,
            "version": row.version,
            "inputs": [field.model_dump(by_alias=True) for field in plan.inputs],
            "referenceOnly": True,
        })
    return references


async def extract_subgraph(
    session,
    user,
    question: str,
    *,
    conversation_texts: list[str] | None = None,
    request=None,
    max_objects: int = 18,
    include_rule_references: bool = False,
    reference_object_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Extract a 2-hop Topological Ontology Subgraph + BFS Navigation Paths tailored to `question`."""
    if (
        session is None
        or user is None
        or not hasattr(session, "scalars")
        or not hasattr(user, "func")
        or not isinstance(getattr(session, "info", None), dict)
        or not session.info.get("ontology_id")
    ):
        return {"subgraph": None, "preloadedDefinitions": set(), "statusLabel": ""}
    try:
        graph = await build_authorized_graph(session, user, request=request)
    except AppError:
        return {"subgraph": None, "preloadedDefinitions": set(), "statusLabel": ""}

    all_objects = graph["objects"]
    core_sections = ("objects", "metrics", "functions", "glossary", "phrases", "dimEnums", "events")
    if not include_rule_references and not any(graph.get(k) for k in core_sections):
        return {"subgraph": None, "preloadedDefinitions": set(), "statusLabel": ""}

    from app.modules.qa.semantic_retrieval import batch_hybrid_semantic_scores, resolve_embedding_config

    oid = require_ontology_id(session)

    base_corpus = " ".join([question, *(conversation_texts or [])[-4:]]).lower()
    all_syns = [
        syn
        for syn in (graph.get("synonyms") or [])
        if str(syn.get("word") or "").strip() and str(syn.get("target") or "").strip()
    ]
    glossary_items = graph["glossary"]
    all_certs = graph.get("certified") or []
    obj_ids_list = list(all_objects.keys())
    all_fns = graph["functions"]

    # QA-4: Batch synonyms, glossary, certified QA, objects & functions into ONE single embedding call (with PG17 persistence)
    embed_groups: dict[str, list[tuple[str, str]]] = {}
    if all_syns:
        embed_groups["synonym"] = [
            (f"{s['word']}=>{s['target']}", f"{s['word']} {s['target']}") for s in all_syns
        ]
    if glossary_items:
        embed_groups["glossary"] = [
            (
                str(g["id"]),
                f"{g['name']} {' '.join(g.get('synonyms', []))} {g.get('definition', '')}",
            )
            for g in glossary_items
        ]
    if all_certs:
        embed_groups["certified"] = [
            (
                str(c["code"]),
                f"{c['question']} {' '.join(c.get('variants') or [])} {c.get('note') or ''}",
            )
            for c in all_certs
        ]
    if len(obj_ids_list) > max_objects:
        embed_groups["object"] = [
            (
                obj_id,
                f"{all_objects[obj_id]['name']} {all_objects[obj_id].get('description', '')} "
                + " ".join(p["name"] for p in all_objects[obj_id].get("properties", [])[:20]),
            )
            for obj_id in obj_ids_list
        ]
    if all_fns:
        embed_groups["function"] = [
            (
                str(fn["id"]),
                f"{fn.get('title') or ''} {fn['name']} {fn.get('capabilityKind') or ''} "
                f"{fn.get('aiUsageHint') or ''} {fn.get('description') or ''}",
            )
            for fn in all_fns
        ]

    from app.modules.qa.entity_grounding import ground_entities_in_question

    schema_terms: set[str] = set()
    for obj in all_objects.values():
        schema_terms.add(obj["name"])
        for p in obj.get("properties", []):
            schema_terms.add(p["name"])
    for item in graph["glossary"]:
        schema_terms.add(item["name"])
        schema_terms.update(item.get("synonyms", []))
    for act in graph["actions"]:
        schema_terms.add(act["name"])
    for fn in graph["functions"]:
        schema_terms.add(fn.get("title") or fn["name"])

    base_tokens = _extract_tokens(base_corpus)
    pre_scores = {
        oid_k: _match_score(
            f"{all_objects[oid_k]['name']} {oid_k} {all_objects[oid_k].get('description', '')}",
            base_corpus,
            base_tokens,
        )
        for oid_k in obj_ids_list
    }
    pre_priority_order = sorted(obj_ids_list, key=lambda k: (-pre_scores.get(k, 0), k))

    lexical_queries = {
        "synonym": question,
        "glossary": base_corpus,
        "certified": base_corpus,
        "object": base_corpus,
        "function": base_corpus,
    }

    embed_kw = {"session": session, "ontology_id": oid}
    if embed_groups:
        client, model, url, no_auth = await resolve_embedding_config(session)
        embed_kw.update(embed_client=client, embed_model=model, base_url=url, no_auth=no_auth)

    def _can_run_concurrent_grounding() -> bool:
        from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
        from app.core.config import get_settings

        if not embed_kw.get("embed_client") or not isinstance(session, AsyncSession):
            return False
        if get_settings().env == "test":
            return False
        if isinstance(getattr(session, "bind", None), AsyncConnection):
            return False
        if getattr(session, "join_transaction_mode", None) == "create_savepoint":
            return False
        return type(oid) is int and oid > 0

    entity_anchors_pre: list[dict[str, Any]] | None = None
    if _can_run_concurrent_grounding():
        from app.jobs.scope import scoped_sessions

        async def _run_semantic_isolated() -> dict[str, list[float]]:
            try:
                async with scoped_sessions(oid, worker=False)() as emb_session:
                    iso_kw = {**embed_kw, "session": emb_session}
                    res = await batch_hybrid_semantic_scores(
                        question,
                        embed_groups,
                        lexical_queries=lexical_queries,
                        **iso_kw,
                    )
                    await emb_session.commit()
                    return res
            except Exception:
                return {}

        batch_scores, entity_anchors_pre = await asyncio.gather(
            _run_semantic_isolated(),
            ground_entities_in_question(
                session, user, question, all_objects, schema_terms, priority_objects=pre_priority_order
            ),
        )
        if not batch_scores and embed_groups:
            batch_scores = await batch_hybrid_semantic_scores(
                question, embed_groups, lexical_queries=lexical_queries, **embed_kw
            )
    else:
        batch_scores = (
            await batch_hybrid_semantic_scores(
                question,
                embed_groups,
                lexical_queries=lexical_queries,
                **embed_kw,
            )
            if embed_groups
            else {}
        )

    corpus = base_corpus
    matched_synonyms: list[dict[str, str]] = []
    synonym_expansions: list[str] = []
    syn_sem_scores = batch_scores.get("synonym", [])
    seen_syns: set[tuple[str, str]] = set()
    for syn, sem_s in zip(all_syns, syn_sem_scores, strict=True):
        word = str(syn["word"]).strip()
        target = str(syn["target"]).strip()
        if word.lower() in corpus or sem_s >= 0.42:
            pair = (word, target)
            if pair not in seen_syns:
                seen_syns.add(pair)
                matched_synonyms.append({"word": word, "target": target})
                synonym_expansions.append(target.lower())
    if synonym_expansions:
        corpus = corpus + " " + " ".join(synonym_expansions)
    tokens = _extract_tokens(corpus)

    # 1. Match business glossary, dimension phrase mappings, enum anchors & certified QA few-shots
    matched_glossary: list[dict[str, Any]] = []
    boosted_objects: dict[str, int] = {}
    boosted_metrics: set[str] = set()
    glossary_sem = batch_scores.get("glossary", [])
    scored_glossary: list[tuple[float, dict[str, Any]]] = []
    for item, g_sem in zip(glossary_items, glossary_sem, strict=True):
        terms = [item["name"], *item.get("synonyms", [])]
        direct = any(t and t.lower() in corpus for t in terms)
        lex_s = _match_score(" ".join([*terms, item.get("definition", "")]), corpus, tokens)
        if direct or lex_s >= 4 or g_sem >= 0.32:
            scored_glossary.append(((1.0 if direct else 0.0) + g_sem + min(lex_s, 20) / 40.0, item))
    scored_glossary.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    for _, item in scored_glossary[:12]:
        matched_glossary.append(item)
        for app in item.get("applies", []):
            if app["kind"] == "object-type":
                boosted_objects[app["id"]] = boosted_objects.get(app["id"], 0) + 20
            elif app["kind"] == "metric":
                boosted_metrics.add(app["id"])

    matched_phrases = [p for p in graph["phrases"] if p["phrase"].lower() in corpus][:12]

    enum_anchors = match_enum_anchors(corpus, graph.get("dimEnums") or [], all_objects)
    for e_anc in enum_anchors:
        e_oid = e_anc.get("objectType")
        if e_oid in all_objects:
            boosted_objects[e_oid] = boosted_objects.get(e_oid, 0) + 90

    q_norm = question.strip().lower().rstrip("。？?!！.")
    cert_sem_scores = batch_scores.get("certified", [])
    scored_certs: list[tuple[float, dict[str, Any]]] = []
    for cert, c_sem in zip(all_certs, cert_sem_scores, strict=True):
        c_texts = [cert["question"], *(cert.get("variants") or [])]
        c_lex = 0
        exact = False
        for ct in c_texts:
            ct_norm = str(ct).strip().lower().rstrip("。？?!！.")
            if ct_norm and ct_norm == q_norm:
                exact = True
                break
            if ct_norm:
                c_lex = max(c_lex, _match_score(ct_norm, corpus, tokens))
        combined = 1.0 if exact else max(c_sem, min(0.95, c_lex / 36.0))
        if combined >= 0.28 or c_lex >= 6:
            scored_certs.append((combined, cert))
    scored_certs.sort(key=lambda item: (-item[0], item[1]["code"]))
    matched_certs: list[dict[str, Any]] = []
    for sim_score, cert in scored_certs[:4]:
        if cert.get("metricCode"):
            boosted_metrics.add(cert["metricCode"])
        plan_obj = cert.get("semPlan") or {}
        for key in ("object", "objectType"):
            cand = plan_obj.get(key)
            if isinstance(cand, str) and cand in all_objects:
                boosted_objects[cand] = boosted_objects.get(cand, 0) + 25
        matched_certs.append(
            {
                "question": cert["question"],
                "similarity": round(sim_score, 2),
                **({"metricCode": cert["metricCode"]} if cert.get("metricCode") else {}),
                **({"plan": plan_obj} if plan_obj else {}),
                **({"note": cert["note"]} if cert.get("note") else {}),
            }
        )

    # 2. Score objects by direct mention, properties, semantic similarity, and attached capabilities
    scores: dict[str, int] = {}
    obj_sem_scores = batch_scores.get("object", [0.0] * len(obj_ids_list))
    for obj_id, obj_sem in zip(obj_ids_list, obj_sem_scores, strict=True):
        obj = all_objects[obj_id]
        prop_text = " ".join(f"{p['name']} {p['api']}" for p in obj.get("properties", []))
        base = _match_score(f"{obj['name']} {obj_id} {obj.get('description', '')}", corpus, tokens) * 2
        prop_hit = _match_score(prop_text, corpus, tokens)
        sem_boost = int(obj_sem * 45) if obj_sem >= 0.25 else 0
        scores[obj_id] = base + prop_hit + sem_boost + boosted_objects.get(obj_id, 0)

    fn_sem_map = {
        fn["id"]: sem_s for fn, sem_s in zip(all_fns, batch_scores.get("function", [0.0] * len(all_fns)), strict=True)
    }
    for act in graph["actions"]:
        target = act.get("object")
        if target in scores:
            scores[target] += _match_score(f"{act['name']} {act.get('desc', '')}", corpus, tokens)
            if _named(act, corpus):
                scores[target] += 120
    for oid in set(reference_object_ids):
        if oid in scores and all_objects[oid].get("rowAccess") != "none":
            scores[oid] += 120
    for cond in graph["conditions"]:
        target = cond.get("objectType")
        if target in scores:
            scores[target] += _match_score(f"{cond.get('name', '')} {cond.get('description', '')}", corpus, tokens)
    for fn in all_fns:
        fn_score = _match_score(
            f"{fn.get('title') or ''} {fn['name']} {fn.get('capabilityKind') or ''} {fn.get('aiUsageHint') or ''} {fn.get('description') or ''}",
            corpus,
            tokens,
        )
        for target in fn.get("boundObjectTypes") or fn.get("objectTypes", []):
            if target in scores:
                scores[target] += fn_score

    # 2.5 OG-RAG ABox Instance Value Grounding (single bounded UNION ALL probe <15ms; already gathered concurrently when safe)
    if entity_anchors_pre is not None:
        entity_anchors = entity_anchors_pre
    else:
        priority_order = sorted(all_objects.keys(), key=lambda k: (-scores.get(k, 0), k))
        entity_anchors = await ground_entities_in_question(
            session, user, question, all_objects, schema_terms, priority_objects=priority_order
        )
    for anc in entity_anchors:
        a_oid = anc.get("objectType")
        if a_oid in scores:
            scores[a_oid] = scores.get(a_oid, 0) + 120

    # 3. OG-RAG Steiner Bridge Closure + 2-hop LinkType neighborhood expansion
    from app.modules.ontology_algebra.ir_compiler import (
        compile_action_constraints,
        compile_link_axiom,
        solve_steiner_bridge_closure,
    )

    if len(all_objects) <= max_objects:
        selected_ids = list(all_objects.keys())
    else:
        ranked = sorted(all_objects.keys(), key=lambda k: (-scores.get(k, 0), k))
        anchors = [k for k in ranked[:6] if scores.get(k, 0) > 0] or ranked[:4]
        steiner_core = solve_steiner_bridge_closure(
            anchors, all_objects, graph["relations"], max_hops=3, max_objects=max_objects
        )
        selected_set = set(steiner_core)
        adjacency: dict[str, set[str]] = {k: set() for k in all_objects}
        for rel in graph["relations"]:
            adjacency.setdefault(rel["from"], set()).add(rel["to"])
            adjacency.setdefault(rel["to"], set()).add(rel["from"])
            if rel.get("via"):
                adjacency.setdefault(rel["from"], set()).add(rel["via"])
                adjacency.setdefault(rel["to"], set()).add(rel["via"])
        frontier = set(steiner_core)
        for _hop in range(2):
            next_frontier: set[str] = set()
            for node in sorted(frontier, key=lambda k: -scores.get(k, 0)):
                for nb in sorted(adjacency.get(node, set()), key=lambda k: -scores.get(k, 0)):
                    if len(selected_set) >= max_objects:
                        break
                    if nb not in selected_set and nb in all_objects:
                        selected_set.add(nb)
                        next_frontier.add(nb)
            frontier = next_frontier
            if len(selected_set) >= max_objects or not frontier:
                break
        selected_ids = [k for k in ranked if k in selected_set]

    selected_set = set(selected_ids)
    readable_selected = {oid for oid in selected_ids if all_objects[oid].get("rowAccess") != "none"}
    named_objects = {a["objectType"] for a in entity_anchors if a.get("objectType") in readable_selected}
    named_objects.update(oid for oid in readable_selected if _named(all_objects[oid], corpus))
    named_objects.update(readable_selected.intersection(reference_object_ids))
    named_objects.update(
        act["object"]
        for act in graph["actions"]
        if act.get("object") in readable_selected
        and (_named(act, corpus) or _match_score(f"{act['name']} {act.get('desc') or ''}", corpus, tokens) >= 4)
    )
    anchor_objects = named_objects or ({oid for oid in selected_ids[:4] if oid in readable_selected})
    rule_refs, event_refs, automation_refs = [], [], []
    if include_rule_references:
        named_objects.update(a["objectType"] for a in enum_anchors if a.get("objectType") in readable_selected)
        anchor_objects = named_objects or ({oid for oid in selected_ids[:4] if oid in readable_selected})
        matched_knowledge_ids = {g["id"] for g in matched_glossary}
        for g in graph["glossary"]:
            if len(matched_glossary) >= 12:
                break
            if g["id"] not in matched_knowledge_ids and any(
                    a.get("kind") == "object-type" and a.get("id") in anchor_objects for a in g.get("applies", [])):
                matched_glossary.append(g)
        eligible = [r for r in graph.get("rules", []) if r.get("rowAccess") != "none"
                    and r.get("object") in all_objects and all_objects[r["object"]].get("rowAccess") != "none"]
        eligible = [r for r in eligible if _named(r, corpus) or r["object"] in anchor_objects]
        for r in sorted(eligible, key=lambda rule: (not _named(rule, corpus), rule["id"]))[:8]:
            rule_entry: dict[str, Any] = {
                **{
                    k: r[k]
                    for k in ("id", "name", "version", "object", "level", "trigger", "triggerEnabled", "eventId", "schedule", "output", "actionType", "logic")
                    if r.get(k) is not None
                },
                "referenceOnly": True,
            }
            if r.get("desc"):
                rule_entry["description"] = str(r["desc"])[:240]
            if r.get("expr"):
                rule_entry["expr"] = str(r["expr"])[:240]
            if isinstance(r.get("conds"), list) and r["conds"]:
                rule_entry["conditions"] = r["conds"][:6]
            rule_refs.append(rule_entry)
        event_refs = await _event_references(session, user, graph.get("events", []), corpus, anchor_objects,
                                            {oid for oid, obj in all_objects.items() if obj.get("rowAccess") != "none"})
        selected_action_ids = {
            act["id"] for act in graph["actions"] if not act.get("object") or act["object"] in selected_set
        }
        automation_refs = await _automation_references(
            session,
            user,
            corpus,
            tokens=tokens,
            selected_actions=selected_action_ids,
            selected_objects=anchor_objects,
        )

    # 4. Collect connected relations, navigation paths, interfaces, metrics, conditions, functions, actions
    sub_relations = [
        {**rel, **compile_link_axiom(rel)}
        for rel in graph["relations"]
        if (
            rel.get("linkMode") in ("dynamic_es_index", "dynamic_iotdb_path")
            and rel["from"] in selected_set
        )
        or (
            rel["from"] in selected_set
            and rel["to"] in selected_set
            and (not rel.get("via") or rel["via"] in selected_set)
        )
    ]
    nav_paths = _compute_navigation_paths(selected_ids, all_objects, sub_relations)

    sub_interfaces = [
        {
            "id": iface["id"],
            "name": iface["name"],
            "version": iface.get("lockVersion"),
            "properties": [
                {"id": p["id"], "name": p["name"], "type": p["type"], "required": p.get("required", False)}
                for p in iface.get("properties", [])
            ],
            "implementations": [
                {"objectType": m["objectType"], "name": m["name"], "mapping": m["mapping"]}
                for m in iface.get("implementations", [])
                if m["objectType"] in readable_selected
            ],
        }
        for iface in graph["interfaces"]
        if any(m["objectType"] in readable_selected for m in iface.get("implementations", []))
    ][:10]

    scored_metrics = sorted(
        [
            m
            for m in graph["metrics"]
            if not m.get("objectType") or m.get("objectType") in selected_set or m["id"] in boosted_metrics
        ],
        key=lambda m: (
            -(20 if m["id"] in boosted_metrics else 0)
            - (10 if m.get("objectType") in selected_set else 0)
            - _match_score(
                f"{m['name']} {m['id']} {' '.join(lbl for d in (m.get('dims') or m.get('dimensions') or []) if (lbl := _dim_label(d)))}",
                corpus,
                tokens,
            ),
            m["id"],
        ),
    )
    sub_metrics = [
        {
            "id": m["id"],
            "name": m["name"],
            "version": m["version"],
            **({"objectType": m["objectType"]} if m.get("objectType") else {}),
            "unit": m.get("unit") or "",
            "dimensions": m.get("dimensions") or m.get("dims") or [],
            "hasTimeField": m.get("hasTimeField", False),
            "trialReady": m.get("trialReady", False),
        }
        for m in scored_metrics[:16]
    ]

    def _compact_condition_expr(raw_expr: Any) -> Any:
        if not isinstance(raw_expr, dict):
            return None
        if len(json.dumps(raw_expr, ensure_ascii=False, default=str)) <= 900:
            return raw_expr
        return {"kind": raw_expr.get("kind"), "truncated": True}

    sub_conditions = [
        {
            "id": c["id"],
            "name": c.get("name", c["id"]),
            "version": c["version"],
            "objectType": c.get("objectType"),
            "description": (c.get("description") or "")[:160],
            **({"expression": expr} if (expr := _compact_condition_expr(c.get("expression"))) is not None else {}),
        }
        for c in graph["conditions"]
        if not c.get("objectType") or c.get("objectType") in selected_set
    ][:16]

    selected_obj_refs: set[str] = set()
    for sel_oid in selected_set:
        selected_obj_refs.add(str(sel_oid).strip().lower())
        sel_api = str((all_objects.get(sel_oid) or {}).get("api") or "").strip()
        if sel_api:
            selected_obj_refs.add(sel_api.lower())

    def _matches_selected_objs(refs: list[Any] | None) -> bool:
        return any(str(ref or "").strip().lower() in selected_obj_refs for ref in (refs or []))

    scored_functions = sorted(
        graph["functions"],
        key=lambda fn: (
            -(20 if _matches_selected_objs(fn.get("boundObjectTypes") or fn.get("objectTypes")) else 0)
            - int(fn_sem_map.get(fn["id"], 0.0) * 40)
            - _match_score(
                f"{fn.get('title') or ''} {fn['name']} {fn.get('capabilityKind') or ''} {fn.get('aiUsageHint') or ''} {fn.get('description') or ''}",
                corpus,
                tokens,
            ),
            fn["id"],
        ),
    )
    sub_functions = [
        {
            "id": fn["id"],
            "name": fn.get("title") or fn["name"],
            "apiName": fn.get("name") or fn["id"],
            "version": fn.get("version"),
            "runtimeMode": fn.get("runtimeMode", "local"),
            **({"objectTypes": fn["objectTypes"]} if fn.get("objectTypes") else {}),
            **({"boundObjectTypes": fn["boundObjectTypes"]} if fn.get("boundObjectTypes") else {}),
            "capabilityKind": fn.get("capabilityKind") or _default_capability_kind(str(fn.get("runtimeMode") or "local")),
            "executionProfile": fn.get("executionProfile") or _default_execution_profile(str(fn.get("runtimeMode") or "local")),
            **({"aiUsageHint": fn["aiUsageHint"]} if fn.get("aiUsageHint") else {}),
            "description": (fn.get("description") or "")[:160],
            "inputs": fn.get("inputs", []),
            "inputSchema": fn.get("inputSchema"),
            "outputSchema": fn.get("outputSchema"),
        }
        for fn in scored_functions[:12]
        if fn.get("version") is not None
    ]

    # Rank Wave 4 connectors, knowledge graphs, and IoTDB time-series sources by relevance
    def _rank_ext(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        if not items:
            return []
        ranked_ext = sorted(
            items,
            key=lambda item: (
                -(15 if _matches_selected_objs(item.get("boundObjectTypes")) else 0)
                - _match_score(
                    f"{item.get('sysName') or ''} {item.get('name') or ''} {item.get('opCode') or ''} {item.get('aiUsageHint') or ''} {item.get('description') or ''}",
                    corpus,
                    tokens,
                ),
                item.get("sysCode") or "",
                item.get("opCode") or "",
            ),
        )
        return ranked_ext[:limit]

    sub_connectors = _rank_ext(graph.get("connectors") or [], 12)
    sub_kgs = _rank_ext(graph.get("knowledgeGraphs") or [], 8)
    sub_ts = (graph.get("timeseriesSources") or [])[:8]

    from app.modules.integration.action_edits import is_create_only_action

    candidate_actions = [
        act for act in graph["actions"] if not act.get("object") or act["object"] in selected_set
    ]
    candidate_actions.sort(key=lambda action: (
        not _named(action, corpus),
        action.get("object") not in named_objects,
        -_match_score(f"{action['name']} {action.get('desc') or ''}", corpus, tokens),
        -scores.get(action.get("object"), 0),
        action["id"],
    ))
    sub_actions = [
        {
            "id": act["id"],
            "name": act["name"],
            "version": act["version"],
            "targetObject": act.get("object"),
            "createOnly": is_create_only_action(act),
            "policy": (act.get("policy") or {}).get("mode") if isinstance(act.get("policy"), dict) else act.get("policy"),
            "description": (act.get("desc") or "")[:280],
            "params": act.get("params", []),
            "preconditions": act.get("conds", []),
            "writeback": act.get("writeback", {}),
            **compile_action_constraints(act, all_objects),
            **({"externalSystem": act["external"]} if act.get("external") else {}),
        }
        for act in candidate_actions[:16]
    ]

    dim_enum_by_prop: dict[tuple[str, str], list[Any]] = {}
    general_dictionaries = []
    matched_bound_values = {(entry["objectType"], entry["property"], entry["value"]) for entry in enum_anchors}
    for entry in graph.get("dimEnums") or []:
        if entry.get("referenceOnly"):
            if not include_rule_references:
                continue
            matching_values = [value for value in entry["values"]
                               if any(_mentions(term, corpus) for term in (value["name"], *value.get("synonyms", [])))]
            explicit_match = any(_mentions(entry.get(key), corpus) for key in ("dimName", "dimId", "api"))
            explicit_match = explicit_match or any(p.get("dimensionId") == entry["dimId"] for p in matched_phrases)
            if explicit_match or matching_values:
                values = matching_values + [v for v in entry["values"] if explicit_match and v not in matching_values]
                general_dictionaries.append((explicit_match, {**entry, "values": values[:12]}))
            continue
        e_oid = entry.get("objectType")
        e_prop = entry.get("property")
        if not e_oid or not e_prop:
            continue
        values = sorted(entry.get("values") or [], key=lambda value: (
            e_oid, e_prop, value.get("code") or value.get("name")
        ) not in matched_bound_values)
        compact_vals = [
            f"{v['code']}({v['name']})" if v.get("code") and v.get("name") and v["code"] != v["name"] else (v.get("name") or v.get("code"))
            for v in values[:12]
            if v.get("code") or v.get("name")
        ]
        if compact_vals:
            dim_enum_by_prop[(e_oid, e_prop)] = compact_vals
    sub_dim_enums = [entry for _, entry in sorted(general_dictionaries, key=lambda pair: not pair[0])[:8]]

    # Annotate each anchored object directly with its attached capability IDs and bound enum values!
    sub_objects = []
    for oid in selected_ids:
        base_obj = {k: v for k, v in all_objects[oid].items() if k not in ("api", "group", "bindingMode")}
        if isinstance(base_obj.get("properties"), list):
            lc = base_obj.get("lifecycle") if isinstance(base_obj.get("lifecycle"), dict) else None
            lc_field = lc.get("field") if lc else None
            lc_vals = (
                [
                    f"{s['key']}({s['name']})" if s.get("key") and s.get("name") and s["key"] != s["name"] else (s.get("name") or s.get("key"))
                    for s in (lc.get("states") or [])[:12]
                    if s.get("key") or s.get("name")
                ]
                if lc_field
                else []
            )
            enriched_props = []
            for p in base_obj["properties"]:
                p_copy = dict(p)
                vals = dim_enum_by_prop.get((oid, p.get("api", "")))
                if not vals and lc_field and p.get("api") == lc_field and lc_vals:
                    vals = lc_vals
                if vals:
                    p_copy["enumValues"] = vals
                enriched_props.append(p_copy)
            base_obj["properties"] = enriched_props
        attached_actions = [a["id"] for a in sub_actions if a.get("targetObject") == oid]
        attached_fns = [f["id"] for f in sub_functions if oid in (f.get("objectTypes") or [])]
        attached_conds = [c["id"] for c in sub_conditions if c.get("objectType") == oid]
        attached_metrics = [m["id"] for m in sub_metrics if m.get("objectType") == oid]
        if attached_actions or attached_fns or attached_conds or attached_metrics:
            base_obj["attachedCapabilities"] = {
                **({"actions": attached_actions} if attached_actions else {}),
                **({"functions": attached_fns} if attached_fns else {}),
                **({"conditions": attached_conds} if attached_conds else {}),
                **({"metrics": attached_metrics} if attached_metrics else {}),
            }
        sub_objects.append(base_obj)

    other_objects = [
        {"id": oid, "name": all_objects[oid]["name"]}
        for oid in all_objects
        if oid not in selected_set
    ][:40]

    preloaded: set[tuple[str, str]] = set()
    for oid in readable_selected:
        preloaded.add(("objects", oid))
    for rel in sub_relations:
        preloaded.add(("relations", rel["id"]))
    for iface in sub_interfaces:
        preloaded.add(("interfaces", iface["id"]))
    for m in sub_metrics:
        preloaded.add(("metrics", m["id"]))
    for c in sub_conditions:
        preloaded.add(("conditions", c["id"]))
    for fn in sub_functions:
        preloaded.add(("functions", fn["id"]))
    for act in sub_actions:
        preloaded.add(("actions", act["id"]))

    parts = [f"{len(sub_objects)} 个对象"]
    if entity_anchors:
        first_anc = entity_anchors[0]
        parts.append(f"{len(entity_anchors)} 处实体锚点（{first_anc['matchedValue'][:14]}→{first_anc['objectName']}）")
    if enum_anchors:
        first_enum = enum_anchors[0]
        parts.append(f"{len(enum_anchors)} 处枚举锚点（{first_enum['matchedTerm'][:12]}→{first_enum['value']}）")
    if sub_relations:
        parts.append(f"{len(sub_relations)} 条关系")
    if sub_metrics:
        parts.append(f"{len(sub_metrics)} 项指标")
    if sub_conditions:
        parts.append(f"{len(sub_conditions)} 项条件")
    if sub_functions:
        parts.append(f"{len(sub_functions)} 个函数")
    if sub_actions:
        parts.append(f"{len(sub_actions)} 个动作")
    if sub_connectors:
        parts.append(f"{len(sub_connectors)} 项外部连接器")
    if sub_kgs:
        parts.append(f"{len(sub_kgs)} 项知识图谱查询")
    if sub_ts:
        parts.append(f"{len(sub_ts)} 个时序数据源")
    status_label = "已锚定本体图谱：" + " · ".join(parts)
    semantic_sources = list(dict.fromkeys([
        *(f"业务知识：{g['name']}（{g['id']}）" for g in matched_glossary[:4]),
        *(f"字典：{p.get('dimensionName') or p['phrase']} · {p['phrase']}" for p in matched_phrases[:4]),
        *(f"枚举：{e.get('dimensionName') or e['property']} · {e['matchedTerm']} → {e['value']}" for e in enum_anchors[:4]),
        *(f"规则定义：{r['name']}（{r['id']}，{r.get('version','')}）" for r in rule_refs[:4]),
        *(f"通用字典：{d['dimName']}（{d['dimId']}）" for d in sub_dim_enums[:4]),
        *(f"事件定义：{e['name']}（{e['id']}）" for e in event_refs[:4]),
        *(f"流程定义：{a['name']}（{a['id']}）" for a in automation_refs[:4]),
    ]))

    subgraph = {
        "objects": sub_objects,
        "relations": sub_relations,
        **({"entityAnchors": entity_anchors} if entity_anchors else {}),
        **({"enumAnchors": enum_anchors} if enum_anchors else {}),
        **({"dimEnums": sub_dim_enums} if sub_dim_enums else {}),
        **({"navigationPaths": nav_paths} if nav_paths else {}),
        **({"interfaces": sub_interfaces} if sub_interfaces else {}),
        **({"metrics": sub_metrics} if sub_metrics else {}),
        **({"conditions": sub_conditions} if sub_conditions else {}),
        **({"functions": sub_functions} if sub_functions else {}),
        **({"actions": sub_actions} if sub_actions else {}),
        **({"connectors": sub_connectors} if sub_connectors else {}),
        **({"knowledgeGraphs": sub_kgs} if sub_kgs else {}),
        **({"timeseriesSources": sub_ts} if sub_ts else {}),
        **({"glossary": matched_glossary[:12]} if matched_glossary else {}),
        **({"ruleReferences": rule_refs} if rule_refs else {}),
        **({"events": event_refs} if event_refs else {}),
        **({"automations": automation_refs} if automation_refs else {}),
        **({"synonyms": matched_synonyms[:12]} if matched_synonyms else {}),
        **({"phraseMappings": matched_phrases} if matched_phrases else {}),
        **({"certifiedReferences": matched_certs} if matched_certs else {}),
        **({"preferredPaths": (graph.get("preferredPaths") or [])[:8]} if sub_relations and graph.get("preferredPaths") else {}),
        **({"otherVisibleObjects": other_objects} if other_objects else {}),
    }
    return {
        "subgraph": subgraph,
        "preloadedDefinitions": preloaded,
        "statusLabel": status_label,
        "semanticSources": semantic_sources,
        "objectNames": {oid: all_objects[oid]["name"] for oid in all_objects},
        "relationNames": {r["id"]: r["name"] for r in graph["relations"]},
        "functionNames": {f["id"]: f.get("title") or f["name"] for f in graph["functions"]},
        "actionNames": {a["id"]: a["name"] for a in graph["actions"]},
        "metricNames": {m["id"]: m["name"] for m in graph["metrics"]},
        "conditionNames": {c["id"]: c.get("name") or c["id"] for c in graph["conditions"]},
    }
