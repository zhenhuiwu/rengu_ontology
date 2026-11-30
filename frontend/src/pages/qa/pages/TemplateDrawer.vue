<script setup lang="ts">
/** 模板预览抽屉（?tpl=T001）：说明、口径、卡片预览（simple 分页），内联展开“用此模板新建”（零嵌套弹窗）。 */
import { computed, ref, watch } from 'vue';
import { qaReal } from '@/api/qa';
import { templateAccess } from '@/api/qaPages';
import AppPagination from '@/components/AppPagination.vue';
import CardPreview from './CardPreview.vue';
import UseTemplatePop from './UseTemplatePop.vue';
import type { QaTemplate, TplCreate } from '@/mock/qa-pages';

const props = defineProps<{ tpl?: QaTemplate; readonly: boolean; reason: string }>();
const emit = defineEmits<{ close: []; create: [TplCreate]; created: [string] }>();
const real = qaReal();
const SIZE = 6;
const page = ref(1);
const useOpen = ref(false);
watch(() => props.tpl?.id, () => {
  page.value = 1;
  useOpen.value = false;
});
const blocked = computed(() => props.readonly || (real && !!props.tpl && !templateAccess(props.tpl).canCreate));
const blockedReason = computed(() => props.reason || (real && props.tpl ? templateAccess(props.tpl).unavailableReason : ''));
const cards = computed(() => (props.tpl?.cards ?? []).slice((page.value - 1) * SIZE, page.value * SIZE));
const calibers = computed(() => [...new Set((props.tpl?.cards ?? []).map((c) => c.metric).filter(Boolean))]);
</script>

<template>
  <a-drawer :open="!!tpl" :width="'min(760px, 100vw)'" @close="emit('close')">
    <template #title>
      <span v-if="tpl" class="td-title"><span class="td-title-text" :title="tpl.desc || tpl.name">模板预览 · {{ tpl.name }}</span></span>
    </template>
    <template #extra>
      <a-tooltip v-if="tpl" :title="blockedReason">
        <a-button :type="useOpen ? 'default' : 'primary'" :disabled="blocked" @click="useOpen = !useOpen">
          {{ useOpen ? '收起新建' : '用此模板新建' }}
        </a-button>
      </a-tooltip>
    </template>
    <div v-if="tpl" class="td">
      <UseTemplatePop
        v-if="useOpen"
        inline
        :tpl="tpl"
        :disabled="readonly"
        :reason="reason"
        @close="useOpen = false"
        @create="(e) => { useOpen = false; emit('create', e); }"
        @created="(id) => { useOpen = false; emit('created', id); }"
      />
      <div class="td-meta">
        <span><span class="c-3">场景</span> {{ tpl.scene }}</span>
        <span><span class="c-3">提供方</span> {{ tpl.provider }}</span>
        <span><span class="c-3">使用</span> <span class="num">{{ tpl.uses }}</span> 次</span>
        <span><span class="c-3">更新</span> <span class="num">{{ tpl.updatedAt }}</span></span>
      </div>
      <div v-if="templateAccess(tpl).pageType === 'workshop'">页面类型 · 操作页</div>
      <div v-if="calibers.length || templateAccess(tpl).pageType !== 'workshop'" class="td-row"><span class="c-3 t-12">包含指标</span><a-tag v-for="c in calibers" :key="c">{{ c }}</a-tag></div>
      <div class="td-grid"><CardPreview v-for="(c, i) in cards" :key="c.key" :card="c" :structure-only="real" :index="(page - 1) * SIZE + i + 1" /></div>
      <AppPagination v-model:page="page" variant="simple" :total="tpl.cards.length" :size="SIZE" unit="张卡片" :empty="templateAccess(tpl).pageType !== 'workshop'" />
    </div>
  </a-drawer>
</template>

<style scoped>
.td { display: flex; flex-direction: column; gap: 10px; }
.td-meta { display: flex; flex-wrap: wrap; gap: 8px 24px; overflow-wrap: anywhere; }
.td-meta > span { min-width: 0; }
.td-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
.td-title-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.td-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.td-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
</style>
