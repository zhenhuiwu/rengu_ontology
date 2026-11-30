<script setup lang="ts">
import { computed } from 'vue';
import { useRouter } from 'vue-router';
import Disclosure from '@/components/Disclosure.vue';
import { currentApiContext } from '@/api/http';
import type {
  CapabilityKind,
  FullOntologyGraph,
  OntologyCapabilityEdge,
  OntologyCapabilityNode,
  OntologyNavigationPath,
  OntologyObjectNode,
  OntologyRelationEdge,
} from '@/api/overview';

export type OverviewSelectionState =
  | { kind: 'object'; id: string }
  | { kind: 'capability'; id: string }
  | { kind: 'relation'; id: string }
  | { kind: 'cap-edge'; id: string }
  | { kind: 'path'; index: number };

const props = defineProps<{
  fullGraph: FullOntologyGraph;
  selection: OverviewSelectionState | null;
  objectsMap: Map<string, OntologyObjectNode>;
  capNodesMap: Map<string, OntologyCapabilityNode>;
  objectAttachedMap: Map<string, OntologyCapabilityNode[]>;
}>();

const emit = defineEmits<{
  clearSelection: [];
  selectObject: [id: string];
  selectCapability: [id: string];
  selectRelation: [id: string];
  selectPath: [index: number];
  openAlgebra: [seedObjId?: string, view?: 'evaluate' | 'ledger' | 'whatif', seedActId?: string];
}>();

const router = useRouter();

const CAP_KIND_LABEL: Record<CapabilityKind, string> = {
  action: '可执行动作',
  function: '计算函数',
  metric: '派生指标',
  condition: '业务条件',
  rule: '监控规则',
  event: '业务事件',
  interface: '共享接口',
};

const PROP_TYPE_LABEL: Record<string, string> = {
  string: '文本',
  text: '长文本',
  int: '整数',
  integer: '整数',
  bigint: '长整数',
  float: '数值',
  double: '数值',
  decimal: '金额/数值',
  number: '数值',
  bool: '布尔',
  boolean: '布尔',
  date: '日期',
  datetime: '日期时间',
  timestamp: '时间戳',
  json: '结构化对象',
  array: '列表',
};

const propTypeLabel = (raw: string) => PROP_TYPE_LABEL[raw.toLowerCase()] ?? raw;

const selectedObject = computed<OntologyObjectNode | null>(() =>
  props.selection?.kind === 'object' ? (props.objectsMap.get(props.selection.id) ?? null) : null,
);
const selectedCapability = computed<OntologyCapabilityNode | null>(() =>
  props.selection?.kind === 'capability' ? (props.capNodesMap.get(props.selection.id) ?? null) : null,
);
const selectedRelation = computed<OntologyRelationEdge | null>(() => {
  const sel = props.selection;
  return sel?.kind === 'relation' ? (props.fullGraph.relations.find((r) => r.id === sel.id) ?? null) : null;
});
const selectedCapEdge = computed<OntologyCapabilityEdge | null>(() => {
  const sel = props.selection;
  return sel?.kind === 'cap-edge' ? (props.fullGraph.capabilityEdges.find((e) => e.id === sel.id) ?? null) : null;
});
const selectedPath = computed<OntologyNavigationPath | null>(() =>
  props.selection?.kind === 'path' ? (props.fullGraph.navigationPaths[props.selection.index] ?? null) : null,
);

const selectedObjectRelations = computed(() => {
  const obj = selectedObject.value;
  if (!obj) return [];
  return props.fullGraph.relations
    .filter((r) => r.from === obj.id || r.to === obj.id)
    .map((r) => {
      const forward = r.from === obj.id;
      const peerId = forward ? r.to : r.from;
      return {
        edge: r,
        directionLabel: forward ? '下游关联' : '上游被关联',
        peerId,
        peerName: props.objectsMap.get(peerId)?.name ?? '关联对象',
      };
    });
});

const selectedObjectCapabilities = computed(() => {
  const obj = selectedObject.value;
  if (!obj) return [];
  return props.objectAttachedMap.get(obj.id) ?? [];
});

const selectedObjectPrimaryProps = computed(() => (selectedObject.value?.properties ?? []).slice(0, 8));
const selectedObjectExtraProps = computed(() => (selectedObject.value?.properties ?? []).slice(8));

const selectedCapOwners = computed(() => {
  const cap = selectedCapability.value;
  if (!cap) return [];
  return props.fullGraph.capabilityEdges
    .filter((e) => e.to === cap.id && props.objectsMap.has(e.from))
    .map((e) => props.objectsMap.get(e.from)!)
    .filter(Boolean);
});

function propDisplayName(objId: string, propApi?: string): string {
  if (!propApi) return '主键';
  const obj = props.objectsMap.get(objId);
  const found = obj?.properties.find((p) => p.api === propApi);
  return found?.name ?? '关联键';
}

function objectSubSummary(obj: OntologyObjectNode): string {
  const parts: string[] = [`${obj.properties.length} 属性`];
  const caps = props.objectAttachedMap.get(obj.id) ?? [];
  const actCount = caps.filter((c) => c.kind === 'action').length;
  const fnCount = caps.filter((c) => c.kind === 'function').length;
  const metCount = caps.filter((c) => c.kind === 'metric').length;
  if (actCount) parts.push(`${actCount} 动作`);
  if (fnCount) parts.push(`${fnCount} 函数`);
  if (!actCount && !fnCount && metCount) parts.push(`${metCount} 指标`);
  return parts.join(' · ');
}

function askAssistantAboutObject(obj: OntologyObjectNode) {
  const oid = currentApiContext().ontologyId;
  void router.push({
    path: '/use/qa/workbench',
    query: {
      ...(oid ? { ontology: oid } : {}),
      q: `请结合本体图谱分析「${obj.name}」的当前业务数据情况及关联关系`,
    },
  });
}

function askAssistantAboutCapability(cap: OntologyCapabilityNode) {
  const oid = currentApiContext().ontologyId;
  const promptText =
    cap.kind === 'function'
      ? `请说明函数「${cap.name}」的入参要求，并结合当前本体数据进行试算`
      : cap.kind === 'action'
        ? `请检查动作「${cap.name}」的执行条件与适用对象`
        : `请结合本体图谱解读「${cap.name}」的定义与当前数据表现`;
  void router.push({
    path: '/use/qa/workbench',
    query: {
      ...(oid ? { ontology: oid } : {}),
      q: promptText,
    },
  });
}
</script>

<template>
  <aside class="panel oo-inspector" aria-label="本体节点语义详情">
    <!-- 状态 A：选中业务对象 -->
    <template v-if="selectedObject">
      <div class="panel-head oo-insp-head">
        <div class="oo-insp-title-col">
          <div class="oo-insp-badges">
            <span class="oo-badge" :class="selectedObject.dataReady ? 'ok' : 'warn'">
              {{ selectedObject.dataReady ? '数据源已就绪' : '待绑定数据源' }}
            </span>
          </div>
          <span class="t-16 fw-600 c-1">{{ selectedObject.name }}</span>
        </div>
        <a-button size="small" @click="emit('clearSelection')">返回全图</a-button>
      </div>

      <div class="oo-insp-body">
        <p v-if="selectedObject.description" class="t-13 c-2 oo-desc">{{ selectedObject.description }}</p>

        <div class="oo-cta-row">
          <a-button
            size="small"
            type="primary"
            @click="router.push({ path: '/build/ontology/object-types', query: { type: selectedObject.id } })"
          >
            查看对象定义
          </a-button>
          <a-button v-if="selectedObject.dataReady" size="small" @click="emit('openAlgebra', selectedObject.id, 'evaluate')">
            对象集下推推演
          </a-button>
          <a-button v-if="selectedObject.dataReady" size="small" @click="emit('openAlgebra', selectedObject.id, 'ledger')">
            双时态账本
          </a-button>
          <a-button
            v-if="selectedObjectCapabilities.some((c) => c.kind === 'action')"
            size="small"
            @click="emit('openAlgebra', selectedObject.id, 'whatif')"
          >
            沙盘推演
          </a-button>
          <a-button size="small" @click="askAssistantAboutObject(selectedObject)">去智能助手提问</a-button>
        </div>

        <div class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">
            挂载能力（{{ selectedObjectCapabilities.length }}）
          </div>
          <div v-if="selectedObjectCapabilities.length" class="oo-cap-list">
            <button
              v-for="cap in selectedObjectCapabilities"
              :key="cap.id"
              type="button"
              class="oo-cap-card"
              @click="emit('selectCapability', cap.id)"
            >
              <span class="oo-cap-kind t-12">{{ CAP_KIND_LABEL[cap.kind] }}</span>
              <span class="oo-cap-name t-14 fw-600 c-1">{{ cap.name }}</span>
              <span class="oo-cap-sub t-12 c-3">{{ cap.subtitle }}</span>
            </button>
          </div>
          <div v-else class="t-12 c-3">暂未在此对象上挂载动作、函数或指标。</div>
        </div>

        <div class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">
            关联关系（{{ selectedObjectRelations.length }}）
          </div>
          <div v-if="selectedObjectRelations.length" class="oo-rel-list">
            <div v-for="rel in selectedObjectRelations" :key="rel.edge.id" class="oo-rel-card">
              <div class="oo-rel-top">
                <span class="t-12 c-3">{{ rel.directionLabel }}</span>
                <span v-if="rel.edge.cardinality" class="oo-badge subtle num">{{ rel.edge.cardinality }}</span>
              </div>
              <div class="oo-rel-mid">
                <button type="button" class="oo-inline-link t-14 fw-600" @click="emit('selectRelation', rel.edge.id)">
                  {{ rel.edge.name }}
                </button>
                <span class="t-12 c-3">→</span>
                <button type="button" class="oo-inline-link t-14" @click="emit('selectObject', rel.peerId)">
                  {{ rel.peerName }}
                </button>
              </div>
            </div>
          </div>
          <div v-else class="t-12 c-3">当前对象暂无已发布的关联关系。</div>
        </div>

        <div class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">
            业务属性（{{ selectedObject.properties.length }}）
          </div>
          <div v-if="selectedObjectPrimaryProps.length" class="oo-prop-list">
            <div v-for="prop in selectedObjectPrimaryProps" :key="prop.api" class="oo-prop-row">
              <span class="t-13 c-1 oo-ell">
                {{ prop.name }}
                <span v-if="prop.pk" class="oo-prop-tag">主键</span>
                <span v-else-if="prop.title" class="oo-prop-tag subtle">标题</span>
              </span>
              <span class="t-12 c-3">{{ propTypeLabel(prop.type) }}{{ prop.unit ? ` · ${prop.unit}` : '' }}</span>
            </div>
          </div>
          <Disclosure v-if="selectedObjectExtraProps.length" :title="`展开其余 ${selectedObjectExtraProps.length} 项属性`">
            <div class="oo-prop-list">
              <div v-for="prop in selectedObjectExtraProps" :key="prop.api" class="oo-prop-row">
                <span class="t-13 c-1 oo-ell">{{ prop.name }}</span>
                <span class="t-12 c-3">{{ propTypeLabel(prop.type) }}{{ prop.unit ? ` · ${prop.unit}` : '' }}</span>
              </div>
            </div>
          </Disclosure>
          <div v-if="!selectedObject.properties.length" class="t-12 c-3">尚未配置可见业务属性。</div>
        </div>

        <div v-if="selectedObject.lifecycle" class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">状态机流转</div>
          <div class="oo-state-chips">
            <span v-for="st in selectedObject.lifecycle.states" :key="st.key || st.name" class="oo-badge subtle">
              {{ st.name || st.key }}
            </span>
          </div>
        </div>
      </div>
    </template>

    <!-- 状态 B：选中能力节点 -->
    <template v-else-if="selectedCapability">
      <div class="panel-head oo-insp-head">
        <div class="oo-insp-title-col">
          <div class="oo-insp-badges">
            <span class="oo-badge brand">{{ CAP_KIND_LABEL[selectedCapability.kind] }}</span>
            <span v-if="selectedCapability.version" class="oo-badge subtle num">{{ selectedCapability.version }}</span>
          </div>
          <span class="t-16 fw-600 c-1">{{ selectedCapability.name }}</span>
        </div>
        <a-button size="small" @click="emit('clearSelection')">返回全图</a-button>
      </div>

      <div class="oo-insp-body">
        <div class="t-12 c-2">{{ selectedCapability.subtitle }}</div>
        <p v-if="selectedCapability.description" class="t-13 c-2 oo-desc">{{ selectedCapability.description }}</p>

        <div class="oo-cta-row">
          <a-button size="small" type="primary" @click="router.push(selectedCapability.route)">前往定义详情</a-button>
          <a-button
            v-if="selectedCapability.kind === 'action'"
            size="small"
            @click="emit('openAlgebra', selectedCapOwners[0]?.id, 'whatif', selectedCapability.rawId)"
          >
            反事实沙盘推演
          </a-button>
          <a-button size="small" @click="askAssistantAboutCapability(selectedCapability)">去智能助手试用</a-button>
        </div>

        <div v-if="selectedCapOwners.length" class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">归属业务对象</div>
          <div class="oo-cap-list">
            <button
              v-for="owner in selectedCapOwners"
              :key="owner.id"
              type="button"
              class="oo-cap-card"
              @click="emit('selectObject', owner.id)"
            >
              <span class="oo-cap-name t-14 fw-600 c-1">{{ owner.name }}</span>
              <span class="oo-cap-sub t-12 c-3">{{ owner.dataReady ? '数据源已就绪' : '待绑定数据源' }}</span>
            </button>
          </div>
        </div>

        <div v-if="selectedCapability.params?.length" class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">输入参数（{{ selectedCapability.params.length }}）</div>
          <div class="oo-state-chips">
            <span v-for="param in selectedCapability.params" :key="param" class="oo-badge subtle">{{ param }}</span>
          </div>
        </div>
      </div>
    </template>

    <!-- 状态 C：选中对象关联关系边 -->
    <template v-else-if="selectedRelation">
      <div class="panel-head oo-insp-head">
        <div class="oo-insp-title-col">
          <span class="t-16 fw-600 c-1">{{ selectedRelation.name }}<span v-if="selectedRelation.cardinality" class="t-12 c-3 num"> · {{ selectedRelation.cardinality }}</span></span>
        </div>
        <a-button size="small" @click="emit('clearSelection')">返回全图</a-button>
      </div>

      <div class="oo-insp-body">
        <p v-if="selectedRelation.description" class="t-13 c-2 oo-desc">{{ selectedRelation.description }}</p>

        <div class="oo-cta-row">
          <a-button
            size="small"
            type="primary"
            @click="router.push({ path: '/build/ontology/link-types', query: { link: selectedRelation.id } })"
          >
            查看关系定义
          </a-button>
        </div>

        <div class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">关联拓扑与对账键</div>
          <div class="oo-rel-card">
            <button type="button" class="oo-inline-link t-14 fw-600" @click="emit('selectObject', selectedRelation.from)">
              {{ objectsMap.get(selectedRelation.from)?.name ?? '源对象' }}
            </button>
            <div class="t-12 c-3">关联属性：{{ propDisplayName(selectedRelation.from, selectedRelation.fromProp) }}</div>
            <div class="t-12 c-3 oo-arrow-down">↓</div>
            <button type="button" class="oo-inline-link t-14 fw-600" @click="emit('selectObject', selectedRelation.to)">
              {{ objectsMap.get(selectedRelation.to)?.name ?? '目标对象' }}
            </button>
            <div class="t-12 c-3">关联属性：{{ propDisplayName(selectedRelation.to, selectedRelation.toProp) }}</div>
          </div>
        </div>
      </div>
    </template>

    <!-- 状态 D：选中能力挂载边 -->
    <template v-else-if="selectedCapEdge">
      <div class="panel-head oo-insp-head">
        <div class="oo-insp-title-col">
          <span class="t-16 fw-600 c-1">{{ selectedCapEdge.name }}</span>
        </div>
        <a-button size="small" @click="emit('clearSelection')">返回全图</a-button>
      </div>
      <div class="oo-insp-body">
        <div class="oo-rel-card">
          <button
            v-if="objectsMap.has(selectedCapEdge.from)"
            type="button"
            class="oo-inline-link t-14 fw-600"
            @click="emit('selectObject', selectedCapEdge.from)"
          >
            {{ objectsMap.get(selectedCapEdge.from)?.name }}
          </button>
          <span v-else class="t-14 fw-600 c-1">{{ capNodesMap.get(selectedCapEdge.from)?.name }}</span>
          <div class="t-12 c-3 oo-arrow-down">↓</div>
          <button
            v-if="capNodesMap.has(selectedCapEdge.to)"
            type="button"
            class="oo-inline-link t-14 fw-600"
            @click="emit('selectCapability', selectedCapEdge.to)"
          >
            {{ capNodesMap.get(selectedCapEdge.to)?.name }}
          </button>
        </div>
      </div>
    </template>

    <!-- 状态 E：默认全图语义概览与跨对象导航路径 -->
    <template v-else>
      <div class="panel-head oo-insp-head">
        <span class="t-16 fw-600 c-1">语义拓扑与导航</span>
        <a-button v-if="selectedPath" size="small" @click="emit('clearSelection')">取消高亮</a-button>
      </div>

      <div class="oo-insp-body">
        <div class="oo-kpi-grid">
          <div class="oo-kpi-cell">
            <span class="t-12 c-3">业务对象</span>
            <strong class="t-16 num c-1">{{ fullGraph.summary.objects }}</strong>
          </div>
          <div class="oo-kpi-cell">
            <span class="t-12 c-3">关联关系</span>
            <strong class="t-16 num c-1">{{ fullGraph.summary.relations }}</strong>
          </div>
          <div class="oo-kpi-cell">
            <span class="t-12 c-3">动作与函数</span>
            <strong class="t-16 num c-1">{{ fullGraph.summary.actions + fullGraph.summary.functions }}</strong>
          </div>
          <div class="oo-kpi-cell">
            <span class="t-12 c-3">指标与条件</span>
            <strong class="t-16 num c-1">{{ fullGraph.summary.metrics + fullGraph.summary.conditions }}</strong>
          </div>
        </div>

        <div class="oo-section">
          <div class="oo-sec-title t-13 fw-600 c-1">
            业务对象清单（{{ fullGraph.objects.length }}）
          </div>
          <div v-if="fullGraph.objects.length" class="oo-cap-list">
            <button
              v-for="obj in fullGraph.objects"
              :key="obj.id"
              type="button"
              class="oo-cap-card"
              @click="emit('selectObject', obj.id)"
            >
              <div class="oo-obj-row-top">
                <span class="t-14 fw-600 c-1">{{ obj.name }}</span>
                <span class="oo-badge" :class="obj.dataReady ? 'ok' : 'warn'">
                  {{ obj.dataReady ? '已就绪' : '待绑定' }}
                </span>
              </div>
              <span class="t-12 c-3">{{ objectSubSummary(obj) }}</span>
            </button>
          </div>
          <div v-else class="t-12 c-3">暂无已发布对象</div>
        </div>

        <Disclosure
          v-if="fullGraph.navigationPaths.length"
          title="跨对象语义导航路径"
          :default-open="fullGraph.navigationPaths.length <= 6"
        >
          <template #extra>{{ fullGraph.navigationPaths.length }} 条</template>
          <div class="oo-path-list">
            <button
              v-for="(path, idx) in fullGraph.navigationPaths"
              :key="idx"
              type="button"
              class="oo-path-btn"
              :aria-pressed="selection?.kind === 'path' && selection.index === idx"
              @click="emit('selectPath', idx)"
            >
              <span class="oo-badge subtle num">{{ path.hops }} 跳</span>
              <span class="t-12 c-1 oo-path-text">{{ path.label }}</span>
            </button>
          </div>
        </Disclosure>

        <Disclosure v-if="fullGraph.glossary.length" title="业务术语锚定">
          <template #extra>{{ fullGraph.glossary.length }} 条</template>
          <div class="oo-cap-list">
            <div v-for="term in fullGraph.glossary.slice(0, 8)" :key="term.id" class="oo-rel-card">
              <div class="t-13 fw-600 c-1">{{ term.name }}</div>
              <div v-if="term.definition" class="t-12 c-3">{{ term.definition }}</div>
            </div>
          </div>
        </Disclosure>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.oo-inspector {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.oo-insp-head {
  height: auto;
  min-height: 46px;
  padding: 10px 14px;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.oo-insp-title-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.oo-insp-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.oo-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 4px;
  font-size: 11px;
  line-height: 18px;
  font-weight: 500;
  white-space: nowrap;
}

.oo-badge.brand {
  background: var(--brand-bg);
  color: var(--brand-chip-text, var(--brand));
}

.oo-badge.ok {
  background: color-mix(in srgb, var(--success) 14%, transparent);
  color: var(--success);
}

.oo-badge.warn {
  background: var(--warning-bg);
  color: var(--warning);
}

.oo-badge.subtle {
  background: var(--soft-chip-bg);
  color: var(--text-2);
}

.oo-insp-body {
  flex: 1;
  min-height: 0;
  padding: 12px 14px 16px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.oo-desc {
  margin: 0;
  line-height: 20px;
}

.oo-cta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.oo-kpi-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.oo-kpi-cell {
  padding: 8px 10px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.oo-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: var(--border);
}

.oo-sec-title {
  line-height: 20px;
}

.oo-cap-list,
.oo-rel-list,
.oo-path-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.oo-cap-card {
  width: 100%;
  padding: 8px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--g1);
  color: inherit;
  font: inherit;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 2px;
  cursor: pointer;
}

.oo-cap-kind {
  color: var(--brand-chip-text, var(--brand));
  font-weight: 600;
}

.oo-obj-row-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.oo-path-btn {
  width: 100%;
  padding: 8px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--g1);
  color: inherit;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
}

.oo-path-btn[aria-pressed='true'] {
  background: var(--brand-bg);
  border-color: var(--brand);
}

.oo-path-text {
  line-height: 18px;
  word-break: break-word;
}

.oo-rel-card {
  padding: 8px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.oo-rel-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.oo-rel-mid {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.oo-inline-link {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--brand-chip-text, var(--brand));
  font: inherit;
  white-space: nowrap;
  cursor: pointer;
  text-align: left;
}

.oo-arrow-down {
  padding-inline-start: 4px;
}

.oo-prop-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.oo-prop-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 8px;
  border-radius: 4px;
  background: var(--surface-subtle);
}

.oo-prop-tag {
  margin-inline-start: 4px;
  padding: 0 4px;
  border-radius: 3px;
  font-size: 11px;
  background: var(--brand-bg);
  color: var(--brand-chip-text, var(--brand));
}

.oo-prop-tag.subtle {
  background: var(--soft-chip-bg);
  color: var(--text-2);
}

.oo-ell {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.oo-state-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.oo-cap-card:focus-visible,
.oo-path-btn:focus-visible,
.oo-inline-link:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

@media (hover: hover) {
  .oo-cap-card:hover,
  .oo-path-btn:hover {
    border-color: color-mix(in srgb, var(--brand) 45%, var(--g5));
    background: var(--surface-subtle);
  }
  .oo-inline-link:hover {
    text-decoration: underline;
  }
}

@media (prefers-reduced-motion: no-preference) {
  .oo-cap-card,
  .oo-path-btn {
    transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
  }
}

@media (forced-colors: active) {
  .oo-path-btn[aria-pressed='true'] {
    outline: 2px solid Highlight;
    color: ButtonText;
  }
}
</style>
