<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue';
import type { BindingChoice, Requirement } from '@/api/delivery';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';
import DeliverySeriesBinding from './DeliverySeriesBinding.vue';

const props = defineProps<{ requirement: Requirement; value?: unknown; options: BindingChoice[]; objectType?: string }>();
const emit = defineEmits<{ change: [value: unknown, invalid: boolean] }>();
const req = computed(() => props.requirement);
const inputId = useId();
const json = ref(props.value === undefined ? '' : JSON.stringify(props.value, null, 2));
const invalid = ref(false);
const manual = ref(false);
const multiple = computed(() => req.value.input === 'objectIds');
const objectInput = computed(() => multiple.value || req.value.input === 'objectId' || req.value.choicesFrom === 'objects');
const ids = computed(() => Array.isArray(props.value) ? props.value.map(String) : []);
const manualIds = ref(ids.value.join('\n'));
const stringValue = computed(() => typeof props.value === 'string' ? props.value : undefined);
watch(() => props.objectType, (type, previous) => {
  if (objectInput.value && type !== previous && props.value !== undefined) {
    manualIds.value = ''; emit('change', undefined, false);
  }
});

function changeJson(text: string) {
  json.value = text;
  try {
    const value = text.trim() ? JSON.parse(text) : undefined;
    invalid.value = false;
    emit('change', value, false);
  } catch {
    invalid.value = true;
    emit('change', undefined, true);
  }
}
</script>

<template>
  <div class="slot-editor">
    <label :for="inputId">{{ req.label || req.key }}</label>
    <DeliverySeriesBinding v-if="req.input === 'iotdbSeries'" :input-id="inputId" :requirement="req" :options="options"
      :value="value" @change="(value, invalid) => emit('change', value, invalid)" />
    <template v-else-if="objectInput">
      <WorkshopObjectSelect v-if="!manual && objectType" :id="inputId" :object-type="objectType" :multiple="multiple"
        :value="multiple ? ids : stringValue" @update:value="emit('change', $event, false)" />
      <a-textarea v-else-if="multiple" :id="inputId" v-model:value="manualIds" placeholder="每行一个目标对象编号"
        @update:value="emit('change', $event.split(/\r?\n/).map((s: string) => s.trim()).filter(Boolean), false)" />
      <a-input v-else :id="inputId" :value="stringValue" placeholder="目标对象编号" @update:value="emit('change', $event, false)" />
      <button v-if="objectType" type="button" class="ui-text-btn" @click="manualIds = ids.join('\n'); manual = !manual">
        {{ manual ? '从对象列表选择' : '按目标编号填写' }}
      </button>
    </template>
    <a-select v-else-if="req.choicesFrom" :id="inputId" show-search allow-clear option-filter-prop="label"
      :options="options" :value="stringValue" placeholder="选择目标资源" @change="emit('change', $event, false)" />
    <template v-else-if="req.input === 'json'">
      <a-textarea :id="inputId" :value="json" :status="invalid ? 'error' : undefined" :auto-size="{minRows: 3, maxRows: 14}"
        :placeholder="req.source || 'JSON'" @update:value="changeJson" />
      <span v-if="invalid" role="alert" class="field-error">JSON 格式无效，请检查引号和括号。</span>
      <button v-if="req.source && !json" class="ui-text-btn" type="button" @click="changeJson(req.source)">填入样例结构</button>
    </template>
    <a-input v-else :id="inputId" :value="stringValue" :placeholder="req.source" @update:value="emit('change', $event, false)" />
  </div>
</template>

<style scoped>
.slot-editor { display: grid; gap: 6px; min-width: 0; }
.slot-editor label { color: var(--text-2); font-size: var(--font-caption); }
.slot-editor button { justify-self: start; }
.field-error { color: var(--danger, #b42318); font-size: var(--font-caption); }
</style>
