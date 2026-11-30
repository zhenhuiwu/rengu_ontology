<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import * as goals from '@/api/goals';
import { assets as legacyAssets } from '@/api/office';
import ObjectCollectionSelect from '@/components/ObjectCollectionSelect.vue';
import GoalResourcePicker from './GoalResourcePicker.vue';
const model = defineModel<goals.Scope[]>({ required: true });
const props = defineProps<{ disabled?: boolean; office?: boolean; compact?: boolean; allowCollections?: boolean; suggestedLabels?: Record<string, Record<string, string>> }>();
const officeSelection = computed({
  get: () => model.value.find(item => item.objectType === 'office.asset')?.objectIds || [],
  set: (ids: string[]) => { model.value = [...model.value.filter(item => item.objectType !== 'office.asset'), ...(ids.length ? [{ objectType: 'office.asset', objectIds: ids }] : [])]; },
});
const type = ref<string[]>([]), rows = ref<{ id: string; name: string }[]>([]), query = ref(''), page = ref(1), next = ref<number | null>(null), busy = ref(false), error = ref('');
const labelCache = ref<Record<string, Record<string, string>>>({});
const scopeMode = ref<'objects' | 'collection'>('objects');
const collectionMode = computed(() => props.allowCollections && !props.office && scopeMode.value === 'collection');
const chosen = computed<string[]>({
  get: () => {
    const objectType = type.value[0];
    if (!objectType) return [];
    return model.value.find(item => item.objectType === objectType && !item.collection)?.objectIds || [];
  },
  set: (ids: string[]) => {
    const objectType = type.value[0];
    if (!objectType) return;
    const unique = [...new Set(ids)];
    model.value = unique.length
      ? [...model.value.filter(item => item.objectType !== objectType), { objectType, objectIds: unique }]
      : model.value.filter(item => item.objectType !== objectType || !!item.collection);
  },
});
const collection = computed({
  get: () => model.value.find(item => item.objectType === type.value[0])?.collection ?? null,
  set: (value: goals.Scope['collection']) => {
    const objectType = type.value[0];
    if (!objectType) return;
    model.value = [...model.value.filter(item => item.objectType !== objectType || (!value && !item.collection)),
      ...(value ? [{ objectType, collection: value, dynamic: true }] : [])];
  },
});
const useServerSearch = computed(() => next.value !== null || query.value.length > 0);
function labelOf(objectType: string, id: string) {
  if (type.value[0] === objectType) {
    const live = rows.value.find(r => r.id === id)?.name;
    if (live) return live;
  }
  return labelCache.value[objectType]?.[id] || props.suggestedLabels?.[objectType]?.[id] || id;
}
function scopeNames(scope: goals.Scope) {
  if (scope.collection || !scope.objectIds?.length) return '';
  return scope.objectIds.map(id => labelOf(scope.objectType, id)).join('、');
}
const selectOptions = computed(() => {
  const objectType = type.value[0];
  const base = rows.value.map(r => ({ value: r.id, label: r.name }));
  if (!objectType) return base;
  const seen = new Set(base.map(item => item.value));
  const selected = props.compact && props.office ? officeSelection.value : chosen.value;
  const extras = selected.filter(id => !seen.has(id)).map(id => ({ value: id, label: labelOf(objectType, id) }));
  return [...extras, ...base];
});
function filterOption(input: string, option?: { value?: unknown; label?: unknown }) {
  const needle = input.trim().toLowerCase();
  if (!needle) return true;
  return String(option?.label ?? '').toLowerCase().includes(needle)
    || String(option?.value ?? '').toLowerCase().includes(needle);
}
let seq = 0, timer: ReturnType<typeof setTimeout> | undefined;
async function load(more = false) {
  const id = type.value[0]; if (!id || collectionMode.value) return;
  const current = ++seq; busy.value = true; error.value = '';
  try {
    const requestedPage = more ? next.value || 1 : 1;
    let result: { items: { id: string; name: string }[]; nextPage: number | null };
    if (props.office && id === 'office.asset') {
      const legacy = await legacyAssets(query.value, requestedPage);
      result = { items: legacy.items, nextPage: requestedPage * legacy.size < legacy.total ? requestedPage + 1 : null };
    } else {
      result = await goals.scopeOptions(id, query.value, requestedPage);
    }
    if (current === seq) {
      rows.value = more ? [...rows.value, ...result.items] : result.items;
      next.value = result.nextPage;
      if (result.items.length) {
        const bucket = { ...(labelCache.value[id] || {}) };
        for (const item of result.items) bucket[item.id] = item.name;
        labelCache.value = { ...labelCache.value, [id]: bucket };
      }
    }
  }
  catch (e) { if (current === seq) error.value = e instanceof Error ? e.message : '对象读取失败'; } finally { if (current === seq) busy.value = false; }
}
function clearSearchTimer() {
  if (timer !== undefined && typeof clearTimeout === 'function') clearTimeout(timer);
  timer = undefined;
}
function onSearch(value: string) {
  if (!useServerSearch.value) return;
  query.value = value;
  clearSearchTimer();
  if (typeof setTimeout === 'function') timer = setTimeout(() => { void load(); }, 250);
  else void load();
}
watch([type, collectionMode], () => {
  ++seq; clearSearchTimer(); busy.value = false; error.value = ''; query.value = ''; rows.value = []; page.value = 1; next.value = null; void load();
});
watch(() => props.compact && props.office, value => { if (value) type.value = ['office.asset']; }, { immediate: true });
watch(() => model.value, value => {
  if (!type.value.length && value.length) {
    const first = value.find(item => !item.collection && item.objectIds?.length) || value[0];
    if (first?.objectType) {
      if (first.collection && !first.objectIds?.length && props.allowCollections && !props.office) {
        scopeMode.value = 'collection';
      }
      type.value = [first.objectType];
    }
  }
}, { immediate: true });
onScopeDispose(() => { ++seq; clearSearchTimer(); });
function add() {
  if (!type.value[0] || !chosen.value.length) return;
  chosen.value = [...chosen.value];
}
</script>
<template>
  <div class="scope-picker">
    <a-segmented v-if="allowCollections && !office" v-model:value="scopeMode" :disabled="disabled" size="small"
      :options="[{ value: 'objects', label: '指定对象' }, { value: 'collection', label: '动态集合' }]" />
    <div v-for="s in model.filter(item=>!compact || !office || item.objectType!=='office.asset')" :key="s.objectType" class="scope-row">
      <span v-if="compact">
        {{ s.collection ? `${s.dynamic ? '动态集合' : '启动时固定集合'} · ${s.collection.id}` : `已选择 ${s.objectIds?.length || 0} 个对象` }}
        <small v-if="scopeNames(s)">{{ scopeNames(s) }}</small>
      </span>
      <span v-else>
        {{ s.objectType }} · {{ s.collection ? (s.dynamic ? '动态集合' : '启动时固定集合') : `${s.objectIds?.length || 0} 个已选对象` }}
        <small v-if="scopeNames(s)">{{ scopeNames(s) }}</small>
      </span>
      <a-button type="link" size="small" :disabled="disabled" @click="model=model.filter(v=>v!==s)">{{ compact ? '移除' : '移除范围' }}</a-button>
    </div>
    <GoalResourcePicker v-if="!compact || !office" v-model="type" kind="objects" single :disabled="disabled" placeholder="选择对象类型" :extras="office ? [{ id:'office.asset',name:'办公设备' }] : []" />
    <ObjectCollectionSelect v-if="collectionMode && type[0]" v-model="collection" :object-type="type[0]"
      :disabled="disabled" placeholder="选择已保存集合" />
    <div v-else-if="type.length" class="scope-candidates">
      <a-select v-if="compact && office" v-model:value="officeSelection" mode="multiple" show-search :filter-option="useServerSearch ? false : filterOption" :disabled="disabled" :loading="busy" placeholder="选择要处理的设备" :options="selectOptions" style="width:100%" @search="onSearch" />
      <a-select v-else v-model:value="chosen" mode="multiple" show-search :filter-option="useServerSearch ? false : filterOption" :disabled="disabled" :loading="busy" :placeholder="compact ? '选择要处理的对象' : '选择实际对象'" :options="selectOptions" style="width:100%" @search="onSearch" />
      <a-space v-if="next">
        <a-button :disabled="disabled || busy" @click="load(true)">加载更多对象</a-button>
      </a-space>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
<style scoped>.scope-picker{display:grid;gap:12px}.scope-picker>.ant-segmented{justify-self:start}.scope-row{display:flex;justify-content:space-between;align-items:center;gap:12px}.scope-row small{display:block;color:var(--text-3);font-size:var(--fs-12);overflow-wrap:anywhere}.scope-candidates{display:grid;gap:10px}</style>
