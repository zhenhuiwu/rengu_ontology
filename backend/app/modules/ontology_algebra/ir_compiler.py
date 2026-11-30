"""Ontology-to-Tools IR Compiler & OG-RAG Hypergraph Steiner Subgraph Solver.

References:
- arXiv:2602.03439: "Ontology-to-tools compilation for executable semantic constraint enforcement in LLM agents"
- arXiv:2412.15235: "OG-RAG: Ontology-Grounded Retrieval-Augmented Generation For Large Language Models"
"""

from __future__ import annotations

from collections import deque
from typing import Any


def compile_action_constraints(act: dict[str, Any], objects_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compile an ActionType into an executable, constraint-annotated parameter & state contract."""
    from app.modules.action.checker import literal_enum_choices

    compiled_params = []
    for p in act.get("params") or []:
        if not isinstance(p, dict):
            continue
        item = {
            "api": p.get("api"),
            "name": p.get("name"),
            "type": p.get("type"),
            "required": bool(p.get("required")),
        }
        rule = p.get("rule")
        if rule not in (None, "", "—") and p.get("type") in ("枚举", "枚举列表"):
            choices = literal_enum_choices(rule)
            if choices:
                item["allowedValues"] = list(choices)
        elif rule not in (None, "", "—"):
            item["constraintRule"] = str(rule)[:120]
        if p.get("default") not in (None, ""):
            item["default"] = p["default"]
        compiled_params.append(item)

    target_oid = act.get("object")
    lifecycle_guard = None
    if target_oid and target_oid in objects_by_id:
        lc = objects_by_id[target_oid].get("lifecycle")
        if isinstance(lc, dict) and lc.get("transitions"):
            matched_trans = [
                t for t in lc["transitions"] if t.get("by") in (act.get("id"), act.get("name"))
            ]
            if matched_trans:
                lifecycle_guard = {
                    "field": lc.get("field"),
                    "allowedFromStates": list(dict.fromkeys(t.get("from") for t in matched_trans if t.get("from"))),
                    "targetStates": list(dict.fromkeys(t.get("to") for t in matched_trans if t.get("to"))),
                }

    return {
        "compiledParams": compiled_params,
        **({"lifecycleConstraint": lifecycle_guard} if lifecycle_guard else {}),
    }


def compile_link_axiom(rel: dict[str, Any]) -> dict[str, Any]:
    """Annotate a LinkType with algebraic properties (inverse role, functionality, recursive closure)."""
    same_endpoint = rel.get("from") == rel.get("to")
    has_via = bool(rel.get("via"))
    card = str(rel.get("cardinality") or "")
    return {
        "supportsSqlPushdown": True,
        "supportsRecursiveClosure": same_endpoint and not has_via,
        "isFunctional": card in ("1 : 1", "N : 1", "1:1", "N:1"),
        "inverseRole": f"反向·{rel.get('name') or rel.get('id')}",
    }


def solve_steiner_bridge_closure(
    seed_ids: list[str],
    all_objects: dict[str, dict[str, Any]],
    relations: list[dict[str, Any]],
    *,
    max_hops: int = 3,
    max_objects: int = 12,
) -> list[str]:
    """OG-RAG Minimal Connected Hypergraph Cover (Steiner Bridge Closure).

    Guarantees that if Concepts A and C are both matched by the user's intent (via object,
    glossary, metric, function, or action hyperedges), intermediate bridge objects B on
    shortest paths `A <-> B <-> C` (<= max_hops) are preserved BEFORE 1-hop neighborhood padding!
    """
    if not seed_ids:
        return []
    adj: dict[str, list[str]] = {oid: [] for oid in all_objects}
    for rel in relations:
        u, v = rel.get("from"), rel.get("to")
        if u in adj and v in adj and u != v:
            adj[u].append(v)
            adj[v].append(u)
        via = rel.get("via")
        if via and via in adj:
            if u in adj:
                adj[u].append(via)
                adj[via].append(u)
            if v in adj:
                adj[v].append(via)
                adj[via].append(v)

    ordered: list[str] = []
    seen: set[str] = set()
    for s in seed_ids:
        if s in all_objects and s not in seen and len(ordered) < max_objects:
            ordered.append(s)
            seen.add(s)

    anchors = list(ordered[:6])
    if len(anchors) >= 2:
        anchor_set = set(anchors)
        for idx, src in enumerate(anchors):
            targets_needed = set(anchors[idx + 1 :])
            if not targets_needed or len(ordered) >= max_objects:
                break
            queue: deque[tuple[str, list[str]]] = deque([(src, [src])])
            visited = {src}
            while queue and targets_needed and len(ordered) < max_objects:
                curr, path = queue.popleft()
                if len(path) - 1 >= max_hops:
                    continue
                for nxt in adj.get(curr, []):
                    if nxt in visited:
                        continue
                    visited.add(nxt)
                    new_path = [*path, nxt]
                    if nxt in anchor_set and nxt in targets_needed:
                        targets_needed.discard(nxt)
                        for bridge in new_path[1:-1]:
                            if bridge not in seen and len(ordered) < max_objects:
                                ordered.append(bridge)
                                seen.add(bridge)
                    queue.append((nxt, new_path))

    return ordered


def build_ir_summary(graph: dict[str, Any]) -> dict[str, Any]:
    """Summarize the compiled Ontology IR & OBDA readiness for UI and diagnostics."""
    objects = list((graph.get("objects") or {}).values())
    relations = graph.get("relations") or []
    actions = graph.get("actions") or []
    functions = graph.get("functions") or []
    metrics = graph.get("metrics") or []
    conditions = graph.get("conditions") or []
    interfaces = graph.get("interfaces") or []
    glossary = graph.get("glossary") or []

    ready_objs = [o for o in objects if o.get("dataReady")]
    ready_ids = {o["id"] for o in ready_objs}
    pushdown_links = [
        r for r in relations if r.get("from") in ready_ids and r.get("to") in ready_ids
    ]
    recursive_links = [
        r["name"] for r in relations if r.get("from") == r.get("to") and not r.get("via")
    ]
    hyperedge_count = (
        len(objects)
        + len(relations)
        + len(actions)
        + len(functions)
        + len(metrics)
        + len(conditions)
        + len(glossary)
    )
    return {
        "compilerVersion": "obda-ir-v2",
        "totalObjects": len(objects),
        "pushdownReadyObjects": len(ready_objs),
        "totalRelations": len(relations),
        "pushdownReadyRelations": len(pushdown_links),
        "recursiveHierarchyRelations": recursive_links,
        "polymorphicInterfaces": len(interfaces),
        "compiledActions": len(actions),
        "compiledFunctions": len(functions),
        "hyperedgeCount": hyperedge_count,
    }
