<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue';
import { members } from '@/api/office';
import { currentApiContext } from '@/api/http';
import * as conditions from '@/api/conditions';
import type { GoalInput, Criterion } from '@/api/goals';
import GoalScopePicker from './GoalScopePicker.vue';
import GoalCriterion from './GoalCriterion.vue';
const model = defineModel<GoalInput>({ required: true });
const sampling = computed(() => {
  const result: Criterion[] = [];
  const visit = (node?: Criterion | null) => {
    if (!node) return;
    if (node.kind === 'sustained') result.push(node);
    node.children?.forEach(visit);
  };
  visit(model.value.acceptance);
  return result;
});
const props = defineProps<{ disabled?: boolean; office?: boolean }>();
const conditionOptions = ref<conditions.BusinessCondition[]>([]);
const conditionCursors = ref<Record<string, number>>({});
const conditionId = ref<string>();
const conditionsLoading = ref(false);
const conditionError = ref('');
const additions = ref<{ label: string; criteria: Criterion[] }[]>([]);
let originalAcceptance: Criterion | null = null;
let conditionsSequence = 0;
const conditionTargetScopes = computed(() =>
  model.value.scope.filter((scope) => (!props.office || scope.objectType !== 'office.asset') && scope.objectIds?.length),
);
const chosenCondition = computed(() => conditionOptions.value.find((row) => row.id === conditionId.value));
const conditionTargetCount = computed(() =>
  model.value.scope
    .filter((scope) => scope.objectType === chosenCondition.value?.objectType)
    .reduce((count, scope) => count + (scope.objectIds?.length || 0), 0),
);
const hasMoreConditions = computed(() => Object.keys(conditionCursors.value).length > 0);

async function loadConditions(more = false) {
  const sequence = ++conditionsSequence;
  conditionsLoading.value = true;
  conditionError.value = '';
  if (!more) {
    conditionOptions.value = [];
    conditionCursors.value = {};
    conditionId.value = undefined;
  }
  const types = [...new Set(conditionTargetScopes.value.map((scope) => scope.objectType))];
  try {
    const pages = await Promise.all(
      types
        .filter((type) => !more || conditionCursors.value[type])
        .map(async (type) => ({
          type,
          page: await conditions.list('', more ? conditionCursors.value[type] : 0, type),
        })),
    );
    if (sequence !== conditionsSequence) return;
    const available = pages.flatMap(({ page }) =>
      page.items.filter((row) => row.enabled && row.publishedVersion),
    );
    conditionOptions.value = [
      ...new Map([...conditionOptions.value, ...available].map((row) => [row.id, row])).values(),
    ];
    for (const { type, page } of pages) {
      if (page.nextAfter) conditionCursors.value[type] = page.nextAfter;
      else delete conditionCursors.value[type];
    }
  } catch (error) {
    if (sequence === conditionsSequence)
      conditionError.value = error instanceof Error ? error.message : '业务条件读取失败';
  } finally {
    if (sequence === conditionsSequence) conditionsLoading.value = false;
  }
}

function acceptanceWithAdditions(groups = additions.value): Criterion | null {
  const criteria = groups.flatMap((group) => group.criteria);
  if (!criteria.length) return originalAcceptance;
  const children =
    originalAcceptance?.kind === 'all'
      ? [...(originalAcceptance.children || []), ...criteria]
      : [...(originalAcceptance ? [originalAcceptance] : []), ...criteria];
  return children.length === 1 ? children[0] : { kind: 'all', children };
}

function addCondition() {
  const row = chosenCondition.value;
  if (!row || props.disabled || !conditionTargetCount.value) return;
  conditionError.value = '';
  const ids = [
    ...new Set(
      model.value.scope
        .filter((scope) => scope.objectType === row.objectType)
        .flatMap((scope) => scope.objectIds || []),
    ),
  ];
  const existing = new Set<string>();
  function visit(node?: Criterion | null) {
    if (!node) return;
    if (node.kind === 'condition')
      existing.add(JSON.stringify([node.conditionId, node.conditionVersion, node.objectId]));
    node.children?.forEach(visit);
  }
  visit(model.value.acceptance);
  const criteria: Criterion[] = ids
    .filter((id) => !existing.has(JSON.stringify([row.id, row.publishedVersion, id])))
    .map((id) => ({
      kind: 'condition',
      conditionId: row.id,
      conditionVersion: row.publishedVersion,
      objectId: id,
      op: 'eq',
      expected: true,
    }));
  if (!criteria.length) {
    conditionError.value = '所选对象已经使用此条件版本验收';
    return;
  }
  if (!additions.value.length) originalAcceptance = model.value.acceptance || null;
  const updated = [
    ...additions.value,
    { label: `${row.name} · 版本 ${row.publishedVersion} · ${criteria.length} 个对象`, criteria },
  ];
  const acceptance = acceptanceWithAdditions(updated);
  function size(node: Criterion | null): number {
    return node ? 1 + (node.children || []).reduce((count, child) => count + size(child), 0) : 0;
  }
  if (size(acceptance) > 50) {
    conditionError.value = '当前目标验收最多支持50项条件，请缩小本次对象范围';
    return;
  }
  additions.value = updated;
  model.value.acceptance = acceptance;
}

function removeAddition(index: number) {
  if (props.disabled) return;
  additions.value.splice(index, 1);
  model.value.acceptance = acceptanceWithAdditions();
}

const criterionLabels = computed(() => {
  const labels: Record<string, string> = {};
  function visit(node?: Criterion | null, path = 'root') {
    if (!node) return;
    if (node.kind === 'condition') {
      const row = conditionOptions.value.find((option) => option.id === node.conditionId);
      labels[path] = `${row?.name || '已发布业务条件'} · 版本 ${node.conditionVersion}`;
    }
    node.children?.forEach((child, index) => visit(child, `${path}.${index}`));
  }
  visit(model.value.acceptance);
  return labels;
});
const people = ref<{ id: string; name: string }[]>([]),
  personQuery = ref(''),
  personPage = ref(1),
  morePeople = ref(false),
  peopleError = ref('');
let epoch = 0;
async function peopleSearch(more = false) {
  const current = ++epoch;
  try {
    const page = more ? personPage.value + 1 : 1;
    const result = await members(personQuery.value, page);
    if (current === epoch) {
      people.value = more ? [...people.value, ...result.items] : result.items;
      personPage.value = page;
      morePeople.value = page * result.size < result.total;
      peopleError.value = '';
    }
  } catch (e) {
    if (current === epoch) peopleError.value = e instanceof Error ? e.message : '人员读取失败';
  }
}
watch(
  () => model.value.officeRequirement,
  (value) => {
    if (value) {
      personQuery.value = value.assignee || '';
      void peopleSearch();
    }
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  epoch++;
  conditionsSequence++;
});
watch(
  () => JSON.stringify([currentApiContext(), conditionTargetScopes.value]),
  () => {
    void loadConditions();
  },
  { immediate: true },
);
watch(
  () => model.value,
  () => {
    additions.value = [];
    originalAcceptance = null;
    conditionError.value = '';
  },
);
</script>
<template>
  <a-form layout="vertical" :disabled="disabled">
    <a-form-item label="希望完成什么" required>
      <a-textarea
        v-model:value="model.goal"
        :rows="3"
        :maxlength="4000"
        show-count
        placeholder="说明业务目标、范围和完成标准，例如：核对本次盘点设备的位置登记，缺项补齐后继续验收，直至全部登记完整。"
      />
    </a-form-item>
    <a-form-item label="执行方式">
      <a-radio-group v-model:value="model.mode">
        <a-radio-button value="plan">审批模式</a-radio-button>
        <a-radio-button value="auto">自动模式</a-radio-button>
      </a-radio-group>
      <p class="mode-help">
        {{
          model.mode === "plan"
            ? "查询和计算直接处理，修改业务数据前请你审批。"
            : "按已授权范围自动处理，等待人员或外部结果后继续。"
        }}
      </p>
    </a-form-item>
    <a-form-item label="完成方式">
      <a-radio-group v-model:value="model.deliverable">
        <a-radio value="business">独立核验业务目标</a-radio>
        <a-radio value="report">交付分析报告</a-radio>
      </a-radio-group>
    </a-form-item>
    <a-form-item v-if="model.deliverable === 'business'" label="目标对象">
      <GoalScopePicker
        v-model="model.scope"
        compact
        :disabled="disabled"
        :office="office"
      />
    </a-form-item>
    <template
      v-if="
        office && model.deliverable === 'business' && model.officeRequirement
      "
    >
      <a-form-item label="维修完成标准">
        <a-select
          v-model:value="model.officeRequirement.outcome"
          :options="[
            { value: 'assigned', label: '完成有效指派' },
            { value: 'closed', label: '维修、人工验收并关单' },
          ]"
        />
      </a-form-item>
      <a-form-item label="指定维修人（可选）">
        <a-input-search
          v-model:value="personQuery"
          placeholder="按姓名搜索可办理人员"
          @search="peopleSearch()"
        />
        <a-select
          v-model:value="model.officeRequirement.assignee"
          allow-clear
          :options="people.map((p) => ({ value: p.id, label: p.name }))"
          placeholder="由助手在有权限人员中安排"
        />
        <a-button v-if="morePeople" size="small" @click="peopleSearch(true)"
          >加载更多人员</a-button
        >
        <p v-if="peopleError" role="alert">{{ peopleError }}</p>
      </a-form-item>
    </template>
    <details
      v-if="model.deliverable === 'business' && (conditionOptions.length || hasMoreConditions || conditionError || additions.length || model.acceptance || sampling.length)"
      class="goal-composer-advanced"
      :open="!!model.acceptance || !!sampling.length"
    >
      <summary>完成条件与持续检查</summary>
      <a-form-item
        v-if="
          model.deliverable === 'business' &&
          (conditionOptions.length ||
            hasMoreConditions ||
            conditionError ||
            additions.length)
        "
        label="业务条件验收（可选）"
      >
        <a-select
          v-model:value="conditionId"
          show-search
          option-filter-prop="label"
          :loading="conditionsLoading"
          :disabled="disabled"
          :options="
            conditionOptions.map((row) => ({ value: row.id, label: row.name }))
          "
          placeholder="选择已发布的完成条件"
          aria-label="目标业务条件"
        />
        <p v-if="chosenCondition" class="mode-help">
          应用到本目标已选的 {{ conditionTargetCount }} 个对象，固定版本
          {{ chosenCondition.publishedVersion }}。
        </p>
        <a-space>
          <a-button
            :disabled="
              disabled ||
              !chosenCondition ||
              !conditionTargetCount ||
              conditionsLoading
            "
            @click="addCondition"
          >
            加入验收
          </a-button>
          <a-button
            v-if="hasMoreConditions"
            type="link"
            :loading="conditionsLoading"
            :disabled="disabled"
            @click="loadConditions(true)"
          >
            加载更多条件
          </a-button>
        </a-space>
        <div
          v-for="(group, index) in additions"
          :key="index"
          class="condition-addition"
        >
          <span>{{ group.label }}</span>
          <a-button
            type="link"
            size="small"
            :disabled="disabled"
            @click="removeAddition(index)"
            >移除</a-button
          >
        </div>
        <p v-if="conditionError" role="alert" class="mode-help">
          {{ conditionError }}
        </p>
        <a-button
          v-if="conditionError"
          size="small"
          :disabled="disabled"
          :loading="conditionsLoading"
          @click="loadConditions()"
        >
          重新读取条件
        </a-button>
      </a-form-item>
      <section
        v-for="(condition, index) in sampling"
        :key="index"
        class="sampling-settings"
      >
        <h4>持续验收的采样设置</h4>
        <a-form-item label="检查间隔（秒）">
          <a-input-number
            v-model:value="condition.intervalSeconds"
            :min="1"
            :max="3600"
            :precision="0"
          />
        </a-form-item>
        <a-form-item label="连续观察时长（秒）">
          <a-input-number
            v-model:value="condition.durationSeconds"
            :min="1"
            :max="604800"
            :precision="0"
          />
        </a-form-item>
        <a-form-item label="最大允许采样间隔（秒）">
          <a-input-number
            v-model:value="condition.maxGapSeconds"
            :min="(condition.intervalSeconds || 1) + 1"
            :max="7200"
            :precision="0"
          />
        </a-form-item>
        <p class="mode-help">
          最大间隔须为读取和调度保留容差；超出后原连续窗口无法核验。修改会保存为新修订，原记录保留。
        </p>
      </section>
      <GoalCriterion
        v-if="model.deliverable === 'business' && model.acceptance"
        :criterion="model.acceptance"
        :labels="criterionLabels"
      />
      <p v-else class="mode-help">可选用已发布条件补充本次完成标准。</p>
    </details>
  </a-form>
</template>
<style scoped>
.mode-help {
  color: var(--text-3);
  font-size: var(--fs-12);
  line-height: 1.7;
  margin-top: 8px;
}
.goal-composer-advanced {
  border-top: 1px solid var(--line-subtle, var(--g5));
  margin-top: 4px;
  padding-top: 4px;
}
.goal-composer-advanced > summary {
  cursor: pointer;
  font-size: var(--font-caption, 12px);
  line-height: 22px;
  color: var(--text-2);
  padding: 10px 0;
}
.goal-composer-advanced[open] > summary {
  margin-bottom: 10px;
}
.goal-composer-advanced h4 {
  font-size: var(--font-body, 13px);
  font-weight: 500;
}
.condition-addition {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 8px;
}
</style>
