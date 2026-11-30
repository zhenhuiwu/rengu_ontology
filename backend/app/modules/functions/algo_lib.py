"""Bounded, deterministic algorithm & optimization primitives for Ontology Python Functions.

Exposed inside the AST sandbox as `algo` (and alias `opt`) with strict container/iteration
limits and zero external C-extension dependencies:
- Multi-factor scoring, normalization, linear regression & time-series smoothing;
- Multi-machine job scheduling (EDD / SPT / Priority / WSPT with precedence constraints);
- 0/1 Knapsack budget/capacity optimization & capacity-constrained resource assignment;
- DAG topological sort (with cycle detection) & Dijkstra shortest path;
- Data shaping (group_by, count_by, sum_by, index_by, top_k) & exact financial rounding.
"""

from __future__ import annotations

from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import heapq
import math
from typing import Any

from app.core.errors import AppError

MAX_ALGO_ITEMS = 2_048
MAX_DP_CELLS = 200_000


def _err(message: str, code: str = "FUNCTION_INPUT_INVALID") -> AppError:
    return AppError(message, code=code, status_code=422)


def _num(val: Any, label: str = "数值") -> float:
    if isinstance(val, bool) or not isinstance(val, int | float):
        raise _err(f"{label}须为有限数字")
    f = float(val)
    if not math.isfinite(f):
        raise _err(f"{label}须为有限数字")
    return f


def _num_list(values: Any, label: str = "数值列表") -> list[float]:
    if not isinstance(values, list | tuple):
        raise _err(f"{label}须为列表")
    if len(values) > MAX_ALGO_ITEMS:
        raise _err(f"{label}长度超过 {MAX_ALGO_ITEMS}", "FUNCTION_LIMIT")
    return [_num(v, label) for v in values]


def clamp(x: int | float, lo: int | float, hi: int | float) -> float:
    xv, lov, hiv = _num(x, "x"), _num(lo, "lo"), _num(hi, "hi")
    if lov > hiv:
        raise _err("clamp 下界不能大于上界")
    return max(lov, min(hiv, xv))


def weighted_score(values: Any, weights: Any, normalize: bool = False) -> float:
    """Weighted scoring for multi-factor evaluation models (accepts lists or {factor: val} dicts)."""
    if isinstance(values, dict) and isinstance(weights, dict):
        keys = [k for k in weights if k in values]
        if not keys:
            return 0.0
        vs = [_num(values[k], f"因子 {k}") for k in keys]
        ws = [_num(weights[k], f"权重 {k}") for k in keys]
    else:
        vs = _num_list(values, "values")
        ws = _num_list(weights, "weights")
        if len(vs) != len(ws):
            raise _err("values 与 weights 长度必须一致")
    if not vs:
        return 0.0
    total_w = sum(ws)
    raw = sum(v * w for v, w in zip(vs, ws, strict=True))
    if normalize:
        if abs(total_w) < 1e-12:
            raise _err("归一化权重之和不能为 0")
        return round(raw / total_w, 6)
    return round(raw, 6)


def normalize_minmax(values: Any) -> list[float]:
    xs = _num_list(values)
    if not xs:
        return []
    lo, hi = min(xs), max(xs)
    if abs(hi - lo) < 1e-12:
        return [0.0 for _ in xs]
    return [round((x - lo) / (hi - lo), 6) for x in xs]


def z_scores(values: Any) -> list[float]:
    xs = _num_list(values)
    if not xs:
        return []
    mean = sum(xs) / len(xs)
    var = sum((x - mean) ** 2 for x in xs) / len(xs)
    std = math.sqrt(var)
    if std < 1e-12:
        return [0.0 for _ in xs]
    return [round((x - mean) / std, 6) for x in xs]


def softmax(values: Any) -> list[float]:
    xs = _num_list(values)
    if not xs:
        return []
    m = max(xs)
    exps = [math.exp(max(-700.0, min(700.0, x - m))) for x in xs]
    total = sum(exps)
    return [round(e / total, 6) for e in exps]


def percentiles(values: Any, ps: Any) -> dict[str, float]:
    xs = sorted(_num_list(values))
    if not xs:
        return {}
    p_list = _num_list(ps, "分位列表")
    out: dict[str, float] = {}
    n = len(xs)
    for p in p_list:
        if not 0 <= p <= 100:
            raise _err("分位数须在 0–100 之间")
        pos = (p / 100.0) * (n - 1)
        lo = int(math.floor(pos))
        hi = min(n - 1, lo + 1)
        frac = pos - lo
        val = xs[lo] * (1.0 - frac) + xs[hi] * frac
        key = f"p{int(p)}" if float(p).is_integer() else f"p{p}"
        out[key] = round(val, 6)
    return out


def linear_regression(xs: Any, ys: Any) -> dict[str, float]:
    xv = _num_list(xs, "xs")
    yv = _num_list(ys, "ys")
    if len(xv) != len(yv) or len(xv) < 2:
        raise _err("线性回归需要至少 2 组等长的 (x, y) 数值")
    n = len(xv)
    mx = sum(xv) / n
    my = sum(yv) / n
    sxx = sum((x - mx) ** 2 for x in xv)
    if abs(sxx) < 1e-12:
        return {"slope": 0.0, "intercept": round(my, 6), "r2": 0.0, "predictNext": round(my, 6)}
    sxy = sum((x - mx) * (y - my) for x, y in zip(xv, yv, strict=True))
    syy = sum((y - my) ** 2 for y in yv)
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = (sxy * sxy) / (sxx * syy) if syy > 1e-12 else 1.0
    step = (xv[-1] - xv[0]) / (n - 1) if n > 1 else 1.0
    next_x = xv[-1] + (step if abs(step) > 1e-12 else 1.0)
    return {
        "slope": round(slope, 6),
        "intercept": round(intercept, 6),
        "r2": round(max(0.0, min(1.0, r2)), 6),
        "predictNext": round(slope * next_x + intercept, 6),
    }


def moving_average(values: Any, window: int = 3) -> list[float]:
    xs = _num_list(values)
    if type(window) is not int or window < 1:
        raise _err("window 须为正整数")
    if not xs:
        return []
    w = min(window, len(xs))
    acc = sum(xs[:w])
    out = [round(acc / w, 6)]
    for i in range(w, len(xs)):
        acc += xs[i] - xs[i - w]
        out.append(round(acc / w, 6))
    return out


def exponential_smoothing(values: Any, alpha: float = 0.3) -> dict[str, Any]:
    xs = _num_list(values)
    a = _num(alpha, "alpha")
    if not 0.0 < a <= 1.0:
        raise _err("alpha 须在 (0, 1] 范围内")
    if not xs:
        return {"smoothed": [], "forecastNext": None}
    s = xs[0]
    smoothed = [round(s, 6)]
    for x in xs[1:]:
        s = a * x + (1.0 - a) * s
        smoothed.append(round(s, 6))
    return {"smoothed": smoothed, "forecastNext": round(s, 6)}


def schedule_jobs(
    jobs: Any,
    machines: int | list[str] = 1,
    strategy: str = "edd",
) -> dict[str, Any]:
    """Deterministic multi-machine production/task scheduling with precedence constraints.

    Each job dict accepts:
      - id (str): unique task identifier
      - duration (int|float > 0): processing time
      - due (int|float, optional): due time for tardiness/EDD
      - priority / weight (int|float, optional): priority weight (higher = more urgent)
      - release (int|float, optional): earliest start time (default 0)
      - depends_on (list[str], optional): predecessor job IDs
    Strategies: "edd" (Earliest Due Date), "spt" (Shortest Processing Time),
                "priority" (Highest Priority), "wspt" (Weighted SPT = weight/duration).
    """
    if not isinstance(jobs, list | tuple):
        raise _err("jobs 须为任务字典列表")
    if len(jobs) > 500:
        raise _err("单次排产最多支持 500 个任务", "FUNCTION_LIMIT")
    if strategy not in ("edd", "spt", "priority", "wspt"):
        raise _err("strategy 仅支持 edd / spt / priority / wspt")

    if isinstance(machines, int) and not isinstance(machines, bool):
        if not 1 <= machines <= 64:
            raise _err("machines 数量须在 1–64 之间")
        machine_names = [f"M{i + 1}" for i in range(machines)]
    elif isinstance(machines, list | tuple) and 1 <= len(machines) <= 64:
        machine_names = [str(m) for m in machines]
    else:
        raise _err("machines 须为 1–64 的整数或机台名称列表")

    parsed: dict[str, dict[str, Any]] = {}
    for idx, raw in enumerate(jobs):
        if not isinstance(raw, dict):
            raise _err("每个任务须为字典对象")
        jid = str(raw.get("id") or f"JOB-{idx + 1}")
        if jid in parsed:
            raise _err(f"排产任务编号重复：{jid}")
        dur = _num(raw.get("duration"), f"任务 {jid} 的 duration")
        if dur < 0:
            raise _err(f"任务 {jid} 的 duration 不能为负数")
        due_raw = raw.get("due")
        due = _num(due_raw, f"任务 {jid} 的 due") if due_raw is not None else float("inf")
        weight = _num(raw.get("weight", raw.get("priority", 1.0)), f"任务 {jid} 的 priority/weight")
        release = _num(raw.get("release", 0.0), f"任务 {jid} 的 release")
        deps = [str(d) for d in (raw.get("depends_on") or []) if d is not None]
        parsed[jid] = {
            "id": jid,
            "duration": dur,
            "due": due,
            "weight": weight,
            "release": max(0.0, release),
            "depends_on": deps,
        }

    # Check precedence graph & initialize in-degrees
    dependents: dict[str, list[str]] = defaultdict(list)
    indegree: dict[str, int] = {jid: 0 for jid in parsed}
    for jid, job in parsed.items():
        for dep in job["depends_on"]:
            if dep not in parsed:
                raise _err(f"任务 {jid} 依赖的前置任务不存在：{dep}")
            dependents[dep].append(jid)
            indegree[jid] += 1

    def rank_key(jid: str) -> tuple[float, float, str]:
        j = parsed[jid]
        if strategy == "edd":
            return (j["due"], j["duration"], jid)
        if strategy == "spt":
            return (j["duration"], j["due"], jid)
        if strategy == "priority":
            return (-j["weight"], j["due"], jid)
        # wspt: maximize weight / max(duration, 1e-6)
        ratio = j["weight"] / max(j["duration"], 1e-6)
        return (-ratio, j["due"], jid)

    machine_free = {m: 0.0 for m in machine_names}
    machine_busy = {m: 0.0 for m in machine_names}
    finish_time: dict[str, float] = {}
    ready = [jid for jid, deg in indegree.items() if deg == 0]
    schedule: list[dict[str, Any]] = []

    while ready:
        ready.sort(key=rank_key)
        jid = ready.pop(0)
        j = parsed[jid]
        pred_ready = max((finish_time[d] for d in j["depends_on"]), default=0.0)
        earliest_job = max(j["release"], pred_ready)
        # Assign to machine that finishes this job earliest
        best_m = min(machine_names, key=lambda m: (max(machine_free[m], earliest_job), machine_free[m], m))
        start = max(machine_free[best_m], earliest_job)
        end = start + j["duration"]
        machine_free[best_m] = end
        machine_busy[best_m] += j["duration"]
        finish_time[jid] = end
        tardiness = max(0.0, end - j["due"]) if math.isfinite(j["due"]) else 0.0
        schedule.append(
            {
                "id": jid,
                "machine": best_m,
                "start": round(start, 4),
                "end": round(end, 4),
                "duration": round(j["duration"], 4),
                "due": None if not math.isfinite(j["due"]) else round(j["due"], 4),
                "tardiness": round(tardiness, 4),
                "late": tardiness > 1e-9,
            }
        )
        for nxt in dependents[jid]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)

    if len(schedule) != len(parsed):
        raise _err("排产任务前置依赖存在循环，无法生成可行排程")

    makespan = max((s["end"] for s in schedule), default=0.0)
    total_tardiness = sum(s["tardiness"] for s in schedule)
    late_jobs = [s["id"] for s in schedule if s["late"]]
    total_cap = makespan * len(machine_names)
    utilization = round(sum(machine_busy.values()) / total_cap, 4) if total_cap > 1e-12 else 0.0
    return {
        "strategy": strategy,
        "makespan": round(makespan, 4),
        "totalTardiness": round(total_tardiness, 4),
        "lateCount": len(late_jobs),
        "lateJobs": late_jobs,
        "utilization": utilization,
        "schedule": schedule,
    }


def knapsack_01(items: Any, capacity: int | float) -> dict[str, Any]:
    """Bounded 0/1 knapsack solver for budget/capacity/portfolio allocation."""
    if not isinstance(items, list | tuple):
        raise _err("items 须为字典列表（包含 id、weight、value）")
    cap_f = _num(capacity, "capacity")
    if cap_f < 0:
        raise _err("capacity 不能为负数")
    if not items:
        return {"selectedIds": [], "totalValue": 0.0, "totalWeight": 0.0, "remainingCapacity": round(cap_f, 4)}
    if len(items) > 250:
        raise _err("0/1 背包求解最多支持 250 个候选项", "FUNCTION_LIMIT")

    parsed = []
    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise _err("每个候选项须为字典")
        iid = str(raw.get("id") or f"ITEM-{idx + 1}")
        w = _num(raw.get("weight"), f"候选项 {iid} 的 weight")
        v = _num(raw.get("value"), f"候选项 {iid} 的 value")
        if w < 0:
            raise _err(f"候选项 {iid} 的 weight 不能为负数")
        parsed.append({"id": iid, "weight": w, "value": v})

    # Scale weights to integer DP slots if needed, strictly bounded by MAX_DP_CELLS
    n = len(parsed)
    max_w_slots = max(1, MAX_DP_CELLS // max(1, n))
    scale = 1
    if cap_f > 0 and any(not float(it["weight"]).is_integer() for it in parsed):
        scale = 100 if int(cap_f * 100) <= max_w_slots else 10 if int(cap_f * 10) <= max_w_slots else 1
    cap_int = int(math.floor(cap_f * scale + 1e-9))
    if cap_int > max_w_slots:
        # Down-scale cleanly to stay strictly inside memory/CPU budget
        factor = cap_f / max_w_slots
        w_ints = [max(1, int(math.ceil(it["weight"] / factor))) if it["weight"] > 0 else 0 for it in parsed]
        cap_int = max_w_slots
    else:
        w_ints = [int(round(it["weight"] * scale)) for it in parsed]

    dp = [[0.0] * (cap_int + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        wi = w_ints[i - 1]
        vi = parsed[i - 1]["value"]
        prev = dp[i - 1]
        curr = dp[i]
        for c in range(cap_int + 1):
            best = prev[c]
            if wi <= c and prev[c - wi] + vi > best:
                best = prev[c - wi] + vi
            curr[c] = best

    chosen = []
    c = cap_int
    for i in range(n, 0, -1):
        if dp[i][c] > dp[i - 1][c] + 1e-12:
            chosen.append(parsed[i - 1])
            c -= w_ints[i - 1]
    chosen.reverse()
    total_w = sum(it["weight"] for it in chosen)
    total_v = sum(it["value"] for it in chosen)
    return {
        "selectedIds": [it["id"] for it in chosen],
        "totalValue": round(total_v, 6),
        "totalWeight": round(total_w, 6),
        "remainingCapacity": round(max(0.0, cap_f - total_w), 6),
    }


def assign_greedy(tasks: Any, resources: Any, scores: Any) -> dict[str, Any]:
    """Capacity-aware greedy task-to-resource matching maximizing total score."""
    if not isinstance(tasks, list | tuple) or not isinstance(resources, list | tuple):
        raise _err("tasks 与 resources 须为列表")
    if len(tasks) > 500 or len(resources) > 500:
        raise _err("分配规模超过上限", "FUNCTION_LIMIT")
    if not isinstance(scores, dict):
        raise _err("scores 须为 {task_id: {resource_id: score}} 映射")

    cap_left: dict[str, float] = {}
    for r in resources:
        if isinstance(r, dict):
            rid = str(r.get("id") or "")
            cap_left[rid] = _num(r.get("capacity", 1), f"资源 {rid} 的 capacity")
        else:
            cap_left[str(r)] = 1.0

    demand_of: dict[str, float] = {}
    task_ids: list[str] = []
    for t in tasks:
        if isinstance(t, dict):
            tid = str(t.get("id") or "")
            demand_of[tid] = _num(t.get("demand", 1), f"任务 {tid} 的 demand")
            task_ids.append(tid)
        else:
            tid = str(t)
            demand_of[tid] = 1.0
            task_ids.append(tid)

    pairs: list[tuple[float, str, str]] = []
    for tid in task_ids:
        row = scores.get(tid) or {}
        if not isinstance(row, dict):
            continue
        for rid, sc in row.items():
            if rid in cap_left:
                pairs.append((_num(sc, f"评分 {tid}->{rid}"), tid, rid))
    pairs.sort(key=lambda x: (-x[0], x[1], x[2]))

    assigned: dict[str, dict[str, Any]] = {}
    for sc, tid, rid in pairs:
        if tid in assigned:
            continue
        need = demand_of[tid]
        if cap_left[rid] + 1e-9 >= need:
            cap_left[rid] -= need
            assigned[tid] = {"task": tid, "resource": rid, "score": round(sc, 6), "demand": round(need, 4)}

    unassigned = [tid for tid in task_ids if tid not in assigned]
    return {
        "assignments": [assigned[tid] for tid in task_ids if tid in assigned],
        "unassigned": unassigned,
        "totalScore": round(sum(a["score"] for a in assigned.values()), 6),
        "remainingCapacity": {k: round(max(0.0, v), 4) for k, v in cap_left.items()},
    }


def topological_sort(nodes: Any, edges: Any) -> dict[str, Any]:
    """Deterministic Kahn topological sort with cycle reporting (for BOM / dependency chains)."""
    if not isinstance(nodes, list | tuple) or not isinstance(edges, list | tuple):
        raise _err("nodes 与 edges 须为列表")
    if len(nodes) > MAX_ALGO_ITEMS or len(edges) > MAX_ALGO_ITEMS * 4:
        raise _err("图规模超过预算", "FUNCTION_LIMIT")
    node_set = [str(n) for n in nodes]
    known = set(node_set)
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {n: 0 for n in node_set}
    for e in edges:
        if isinstance(e, dict):
            u, v = str(e.get("from", "")), str(e.get("to", ""))
        elif isinstance(e, list | tuple) and len(e) >= 2:
            u, v = str(e[0]), str(e[1])
        else:
            raise _err("edges 元素须为 [from, to] 或 {from, to}")
        for x in (u, v):
            if x not in known:
                known.add(x)
                indeg[x] = 0
        adj[u].append(v)
        indeg[v] += 1

    heap = [n for n, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        u = heapq.heappop(heap)
        order.append(u)
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                heapq.heappush(heap, v)

    cycle_nodes = sorted(n for n, d in indeg.items() if d > 0)
    return {"order": order, "hasCycle": bool(cycle_nodes), "cycleNodes": cycle_nodes}


def shortest_path(nodes: Any, edges: Any, start: Any, end: Any) -> dict[str, Any]:
    """Bounded Dijkstra shortest path on weighted directed graph."""
    if not isinstance(nodes, list | tuple) or not isinstance(edges, list | tuple):
        raise _err("nodes 与 edges 须为列表")
    if len(nodes) > MAX_ALGO_ITEMS or len(edges) > MAX_ALGO_ITEMS * 4:
        raise _err("图规模超过预算", "FUNCTION_LIMIT")
    s, t = str(start), str(end)
    adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for e in edges:
        if isinstance(e, dict):
            u, v = str(e.get("from", "")), str(e.get("to", ""))
            w = _num(e.get("weight", 1.0), "边权重")
        elif isinstance(e, list | tuple) and len(e) >= 2:
            u, v = str(e[0]), str(e[1])
            w = _num(e[2], "边权重") if len(e) >= 3 else 1.0
        else:
            raise _err("edges 元素须为 [from, to, weight?] 或 {from, to, weight?}")
        if w < 0:
            raise _err("shortest_path 边权重不能为负数")
        adj[u].append((v, w))

    dist: dict[str, float] = {s: 0.0}
    prev: dict[str, str] = {}
    pq: list[tuple[float, str]] = [(0.0, s)]
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, float("inf")):
            continue
        if u == t:
            break
        for v, w in adj[u]:
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))

    if t not in dist:
        return {"found": False, "path": [], "distance": None}
    path = [t]
    cur = t
    while cur != s:
        cur = prev[cur]
        path.append(cur)
    path.reverse()
    return {"found": True, "path": path, "distance": round(dist[t], 6)}


def group_by(rows: Any, key: str) -> dict[str, list[Any]]:
    if not isinstance(rows, list | tuple) or not isinstance(key, str):
        raise _err("group_by 须传入字典列表与字段名")
    if len(rows) > MAX_ALGO_ITEMS:
        raise _err(f"列表长度超过 {MAX_ALGO_ITEMS}", "FUNCTION_LIMIT")
    out: dict[str, list[Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        k = str(row.get(key, ""))
        out.setdefault(k, []).append(row)
    return out


def count_by(rows: Any, key: str) -> dict[str, int]:
    grouped = group_by(rows, key)
    return {k: len(v) for k, v in grouped.items()}


def sum_by(rows: Any, key: str, value_key: str) -> dict[str, float]:
    grouped = group_by(rows, key)
    out: dict[str, float] = {}
    for k, items in grouped.items():
        acc = Decimal(0)
        for it in items:
            raw = it.get(value_key)
            if raw is not None and not isinstance(raw, bool):
                try:
                    acc += Decimal(str(raw))
                except (InvalidOperation, ValueError):
                    pass
        out[k] = float(acc)
    return out


def index_by(rows: Any, key: str) -> dict[str, Any]:
    if not isinstance(rows, list | tuple) or not isinstance(key, str):
        raise _err("index_by 须传入字典列表与字段名")
    if len(rows) > MAX_ALGO_ITEMS:
        raise _err(f"列表长度超过 {MAX_ALGO_ITEMS}", "FUNCTION_LIMIT")
    out: dict[str, Any] = {}
    for row in rows:
        if isinstance(row, dict) and row.get(key) is not None:
            out[str(row[key])] = row
    return out


def top_k(rows: Any, value_key: str, k: int = 10, descending: bool = True) -> list[Any]:
    if not isinstance(rows, list | tuple) or not isinstance(value_key, str) or type(k) is not int or k < 1:
        raise _err("top_k 参数不合法")
    if len(rows) > MAX_ALGO_ITEMS:
        raise _err(f"列表长度超过 {MAX_ALGO_ITEMS}", "FUNCTION_LIMIT")
    valid = [r for r in rows if isinstance(r, dict) and r.get(value_key) is not None]
    valid.sort(key=lambda r: _num(r[value_key], value_key), reverse=bool(descending))
    return valid[: min(k, MAX_ALGO_ITEMS)]


def round_half_up(value: Any, digits: int = 2) -> float:
    if type(digits) is not int or not 0 <= digits <= 12:
        raise _err("digits 须为 0–12 的整数")
    v = _num(value, "value")
    q = Decimal(10) ** (-digits)
    return float(Decimal(str(v)).quantize(q, rounding=ROUND_HALF_UP))


def decimal_sum(values: Any, digits: int = 6) -> float:
    xs = _num_list(values, "values")
    if type(digits) is not int or not 0 <= digits <= 12:
        raise _err("digits 须为 0–12 的整数")
    total = sum((Decimal(str(x)) for x in xs), Decimal(0))
    q = Decimal(10) ** (-digits)
    return float(total.quantize(q, rounding=ROUND_HALF_UP))


ALGO_MEMBERS: dict[str, Any] = {
    "clamp": clamp,
    "weighted_score": weighted_score,
    "normalize_minmax": normalize_minmax,
    "z_scores": z_scores,
    "softmax": softmax,
    "percentiles": percentiles,
    "linear_regression": linear_regression,
    "moving_average": moving_average,
    "exponential_smoothing": exponential_smoothing,
    "schedule_jobs": schedule_jobs,
    "knapsack_01": knapsack_01,
    "assign_greedy": assign_greedy,
    "topological_sort": topological_sort,
    "shortest_path": shortest_path,
    "group_by": group_by,
    "count_by": count_by,
    "sum_by": sum_by,
    "index_by": index_by,
    "top_k": top_k,
    "round_half_up": round_half_up,
    "decimal_sum": decimal_sum,
}
