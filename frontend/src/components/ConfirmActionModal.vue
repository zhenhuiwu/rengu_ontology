<script setup lang="ts">
/**
 * 动作确认卡：全站所有动作共用，只挂一个（在 AppLayout 里）。
 * 用法：const ok = await useConfirmStore().ask({ title, target, fields, impact, irreversible, blocked })
 * blocked：有阻断时传原因文字，确定按钮锁住
 */
import { ref, watch } from 'vue';
import { useConfirmStore } from '@/stores/confirm';

const store = useConfirmStore();
const ack = ref(false);
watch(() => [store.open, store.req], () => { ack.value = false; }, { flush: 'sync' });
</script>

<template>
  <a-modal
    centered
    :open="store.open"
    :z-index="1100"
    :width="'min(520px, 94vw)'"
    :mask-closable="false"
    :ok-text="store.req?.okText ?? '确认执行'"
    cancel-text="取消"
    :ok-button-props="{ danger: !!store.req?.danger, disabled: !!store.req?.blocked || (!!store.req?.irreversible && !ack) || (!!store.req?.picker?.required && !store.pickValue) }"
    @ok="store.settle(true)"
    @cancel="store.settle(false)"
  >
    <template #title><span>{{ store.req?.title }}</span><a-tag v-if="store.req?.tag" class="ca-tag">{{ store.req.tag }}</a-tag></template>
    <template v-if="store.req">
      <div class="ca-target"><div class="t-12 c-3">操作对象</div><div class="ca-target-name c-1">{{ store.req.target }}</div></div>
      <a-descriptions v-if="store.req.fields?.length" :column="1" size="small" bordered :label-style="{ width: '96px' }">
        <a-descriptions-item v-for="f in store.req.fields" :key="f.label" :label="f.label">
          <span class="num">{{ f.value }}</span>
        </a-descriptions-item>
      </a-descriptions>
      <div v-if="store.req.impact" class="ca-impact t-14 c-2">{{ store.req.impact }}</div>
      <div v-if="store.req.picker" class="ca-picker">
        <span class="t-14 c-2 ca-picker-label">{{ store.req.picker.label }}<span v-if="store.req.picker.required" class="c-error">*</span></span>
        <a-select
          v-model:value="store.pickValue" show-search option-filter-prop="label" class="ca-picker-select"
          :placeholder="store.req.picker.placeholder ?? '请选择'" :options="store.req.picker.options"
        />
      </div>
      <a-alert v-if="store.req.blocked" type="error" show-icon class="ca-blocked" :message="store.req.blocked" />
      <a-checkbox v-if="store.req.irreversible" v-model:checked="ack">{{ store.req.dangerLabel ?? '此操作会写回业务系统，提交后不能撤销' }}</a-checkbox>
    </template>
  </a-modal>
</template>

<style scoped>
.ca-tag { margin-inline-start: 8px; vertical-align: 2px; }
.ca-target { display: grid; gap: 4px; margin-bottom: 16px; overflow-wrap: anywhere; }
.ca-target-name { font-size: var(--font-section); font-weight: 500; line-height: 22px; }
.ca-impact, .ca-picker-label { font-size: var(--font-body); }
.ca-picker { display: flex; align-items: center; gap: 8px; margin: 12px 0; }
.ca-picker-label { width: 96px; flex: none; }
.ca-picker-select { flex: 1; }
.ca-blocked { margin: 12px 0; }
.ca-impact { margin: 16px 0; line-height: 1.7; overflow-wrap: anywhere; }
</style>
