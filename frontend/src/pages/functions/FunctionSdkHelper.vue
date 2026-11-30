<script setup lang="ts">
import { computed, shallowRef } from 'vue';

const { functionName = 'compute_result', disabled = false } = defineProps<{
  functionName?: string;
  disabled?: boolean;
}>();

const emit = defineEmits<{
  insert: [code: string];
}>();

const expanded = shallowRef(false);
const safeName = computed(() => {
  const cleaned = functionName.trim();
  return /^[a-z][a-z0-9_]{0,63}$/.test(cleaned) ? cleaned : 'compute_result';
});

function emitObjectReadTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(object_id: str) -> dict[str, Any]:
    obj = ont.get_object("Asset", object_id)
    if obj is None:
        return {"found": False, "risk": "unknown"}
    links = ont.get_links("Asset", object_id, direction="both", limit=20)
    return {
        "found": True,
        "title": obj.get("__title__", object_id),
        "relatedCount": len(links),
    }
`,
  );
}

function emitGeometryMathTemplate() {
  emit(
    'insert',
    `import math

def ${safeName.value}(x1: float, y1: float, x2: float, y2: float) -> float:
    return round(math.hypot(x2 - x1, y2 - y1), 4)
`,
  );
}

function emitActionEditsTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(target_id: str, next_status: str) -> dict[str, Any]:
    current = ont.get_object("Asset", target_id)
    if current is None:
        return ont.edit.batch(
            ont.edit.create("Asset", {"status": next_status}, target_id=target_id)
        )
    return ont.edit.batch(
        ont.edit.modify("Asset", target_id, {"status": next_status})
    )
`,
  );
}

function emitSchedulingTemplate() {
  emit(
    'insert',
    `import algo

def ${safeName.value}(jobs: list[dict[str, Any]], machines: int = 2, strategy: str = "edd") -> dict[str, Any]:
    """多机台排产调度（支持 edd / spt / priority / wspt 及前置依赖 depends_on）。"""
    plan = algo.schedule_jobs(jobs, machines=machines, strategy=strategy)
    ranked = sorted(plan["schedule"], key=lambda item: (item["start"], item["machine"]))
    return {
        "makespan": plan["makespan"],
        "lateCount": plan["lateCount"],
        "utilization": plan["utilization"],
        "schedule": ranked,
    }
`,
  );
}

function emitScoringComposeTemplate() {
  emit(
    'insert',
    `import algo

def ${safeName.value}(object_type: str, group_field: str, metric_field: str) -> dict[str, Any]:
    """跨源聚合 + 多因子加权评分（支持 ont.call_function 编排其他本地/远程/AI 函数）。"""
    agg = ont.aggregate_objects(
        object_type,
        group_by=[group_field],
        aggregates=[
            {"op": "count", "name": "cnt"},
            {"op": "sum", "field": metric_field, "name": "total"},
        ],
    )
    rows = agg["rows"]
    totals = [float(r.get("total") or 0) for r in rows]
    norms = algo.normalize_minmax(totals)
    scored = [
        {
            **r,
            "score": algo.weighted_score(
                {"normTotal": norm, "count": float(r.get("cnt") or 0)},
                {"normTotal": 0.7, "count": 0.3},
                normalize=True,
            ),
        }
        for r, norm in zip(rows, norms)
    ]
    ranked = sorted(scored, key=lambda item: item["score"], reverse=True)
    return {"totalGroups": len(ranked), "topItems": ranked[:10]}
`,
  );
}

function emitModelInferenceTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(model_key: str, features: dict[str, Any], batch_items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """调用模型中心已注册端点（单条推理 + 批量推理）。"""
    single = ont.call_model(model_key, features, timeout_ms=15000)
    batch = ont.call_model_batch(model_key, batch_items, max_items=20) if batch_items else []
    return {
        "prediction": single,
        "batchCount": len(batch),
        "batch": batch,
    }
`,
  );
}

function emitExternalAndKgTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(entity_id: str) -> dict[str, Any]:
    """实时外部连接器取数（ont.fetch）与知识图谱子图查询（ont.query_kg）。"""
    live = ont.fetch("erp_system.get_inventory", {"id": entity_id})
    subgraph = ont.query_kg("neo4j_kg.neighbors", {"id": entity_id, "hops": 2})
    return {
        "external": live,
        "nodes": subgraph.get("nodes", []) if isinstance(subgraph, dict) else [],
        "edges": subgraph.get("edges", []) if isinstance(subgraph, dict) else [],
    }
`,
  );
}

function emitTimeseriesAndSearchTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(datasource_id: str, device_path: str, query_text: str) -> dict[str, Any]:
    """时序测点查询（ont.query_timeseries）+ 语义向量召回（ont.semantic_search）。"""
    ts = ont.query_timeseries(
        datasource_id,
        device_path=device_path,
        measurements=["temperature", "vibration"],
        mode="latest",
        limit=100,
    )
    hits = ont.semantic_search("objects", query_text, top_k=5)
    return {
        "telemetry": ts,
        "similarCases": hits,
    }
`,
  );
}
</script>

<template>
  <div class="sdk-helper">
    <div class="sdk-bar">
      <button type="button" class="sdk-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? '收起 SDK 速查' : 'SDK 速查' }}
      </button>
      <div class="sdk-templates">
        <a-button size="small" :disabled="disabled" @click="emitObjectReadTemplate">对象查询</a-button>
        <a-button size="small" :disabled="disabled" @click="emitScoringComposeTemplate">聚合评分</a-button>
        <a-button size="small" :disabled="disabled" @click="emitSchedulingTemplate">排产优化</a-button>
        <a-button size="small" :disabled="disabled" @click="emitModelInferenceTemplate">模型推理</a-button>
        <a-button size="small" :disabled="disabled" @click="emitExternalAndKgTemplate">外部取数 / 图谱</a-button>
        <a-button size="small" :disabled="disabled" @click="emitTimeseriesAndSearchTemplate">时序 / 语义检索</a-button>
        <a-button size="small" :disabled="disabled" @click="emitActionEditsTemplate">动作编辑</a-button>
        <a-button size="small" :disabled="disabled" @click="emitGeometryMathTemplate">数值计算</a-button>
      </div>
    </div>
    <div v-if="expanded" class="sdk-guide t-12">
      <div class="sdk-col">
        <strong class="sdk-heading">本体图谱与跨函数编排（ont）</strong>
        <code class="sdk-line">ont.get_object / query_objects / count_objects / get_links</code>
        <code class="sdk-line">ont.aggregate_objects(type, aggregates, group_by=None, filters=None)</code>
        <code class="sdk-line">ont.query_object_set(expression, fields=None, group_by=None, as_of=None)</code>
        <code class="sdk-line">ont.call_function(fn_code, inputs={...})  # 编排本地 / 远程 / AI 函数</code>
        <code class="sdk-line">ont.evaluate_condition(cond_code, object_id) / ont.get_timeline(type, id)</code>
      </div>
      <div class="sdk-col">
        <strong class="sdk-heading">模型、连接器、时序与向量检索（ont.*）</strong>
        <code class="sdk-line">ont.call_model(model_key, payload, timeout_ms=None)</code>
        <code class="sdk-line">ont.call_model_batch(model_key, items, max_items=20, timeout_ms=None)</code>
        <code class="sdk-line">ont.fetch("sysCode.opCode", inputs={...})  # 只读外部连接器</code>
        <code class="sdk-line">ont.query_kg("sysCode.opCode", inputs={...})  # 知识图谱 {nodes, edges}</code>
        <code class="sdk-line">ont.query_timeseries(ds, device_path=..., table=..., measurements=..., mode="latest")</code>
        <code class="sdk-line">ont.semantic_search(namespace, query, top_k=5)</code>
      </div>
      <div class="sdk-col sdk-col-wide">
        <strong class="sdk-heading">优化算法（algo）与动作编辑（ont.edit）</strong>
        <code class="sdk-line">algo.schedule_jobs / knapsack_01 / assign_greedy / topological_sort / shortest_path / weighted_score / normalize_minmax / linear_regression</code>
        <code class="sdk-line">ont.edit.create / modify / delete / link / unlink / batch(...)</code>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sdk-helper {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 8px;
}
.sdk-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}
.sdk-toggle {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--brand-text);
  font-size: var(--fs-12, 12px);
  cursor: pointer;
}
.sdk-toggle:hover {
  text-decoration: underline;
}
.sdk-templates {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.sdk-guide {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 20px;
  padding: 10px 12px;
  background: var(--g2);
  border: var(--border);
  border-radius: var(--radius);
}
.sdk-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.sdk-col-wide {
  grid-column: 1 / -1;
}
.sdk-heading {
  color: var(--g10);
  margin-bottom: 2px;
}
.sdk-line {
  color: var(--g8);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
@media (max-width: 780px) {
  .sdk-guide {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
