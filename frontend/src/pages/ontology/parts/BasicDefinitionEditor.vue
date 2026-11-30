<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { applyModelChange, fetchCurrentAfterWrite } from '@/api/static';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';

const props = defineProps<{ kind: 'action' | 'event'; target: { id: string; name: string; desc?: string }; disabled: boolean }>();
const emit = defineEmits<{ saved: [id: string] }>();
const { readonly, reason } = useReadonly();
const open = ref(false), saving = ref(false), error = ref('');
const form = reactive({ name: '', desc: '' }), baseline = ref({ name: '', desc: '' });
const context = () => JSON.stringify([currentApiContext(), props.kind, props.target.id]);
let openedContext = '';
let revision = 0;
const dirty = computed(() => open.value && JSON.stringify(form) !== JSON.stringify(baseline.value));
const closeGuard = useUnsavedGuard(dirty);
const allowed = computed(() => !props.disabled && !readonly.value && !!props.target.id && !saving.value);
function edit() {
  if (!allowed.value) return;
  revision++; openedContext = context(); error.value = '';
  baseline.value = { name: props.target.name, desc: props.target.desc ?? '' };
  Object.assign(form, baseline.value); open.value = true;
}
async function save() {
  if (!open.value || !allowed.value || !form.name.trim() || !dirty.value || context() !== openedContext) return;
  const key = openedContext, id = props.target.id, request = revision;
  const current = () => key === context() && request === revision;
  const values = { name: form.name.trim(), desc: form.desc };
  const changes = (['name', 'desc'] as const).filter(field => values[field] !== baseline.value[field])
    .map(field => ({ key: field, op: 'update' as const, before: baseline.value[field], after: values[field] }));
  if (!changes.length) { open.value = false; return; }
  saving.value = true; error.value = '';
  try {
    const version = await fetchCurrentAfterWrite();
    if (!current() || readonly.value || props.disabled) return;
    await applyModelChange({ kind: props.kind, id, name: baseline.value.name }, [{ section: 'def', rows: changes }], version.lockVersion);
    if (!current()) return;
    open.value = false; emit('saved', id); message.success('基本信息已保存');
  } catch (cause) { if (current()) error.value = cause instanceof Error ? cause.message : '保存失败'; }
  finally { if (current()) saving.value = false; }
}
watch(context, () => { revision++; open.value = false; saving.value = false; error.value = ''; }, { flush: 'sync' });
onBeforeUnmount(() => { revision++; });
</script>

<template>
  <a-tooltip :title="reason"><a-button :disabled="!allowed" @click="edit">编辑基本信息</a-button></a-tooltip>
  <a-modal :open="open" centered title="编辑基本信息" ok-text="保存" cancel-text="取消" :confirm-loading="saving" :closable="!saving" :mask-closable="false" :keyboard="!saving" :cancel-button-props="{ disabled: saving }" :ok-button-props="{ disabled: !allowed || !dirty || !form.name.trim() }" @ok="save" @cancel="closeGuard(() => { open = false; })">
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <a-form layout="vertical" :disabled="!allowed">
      <a-form-item label="名称" required><a-input v-model:value="form.name" aria-label="定义名称" :maxlength="120" /></a-form-item>
      <a-form-item label="说明"><a-textarea v-model:value="form.desc" aria-label="定义说明" :rows="4" /></a-form-item>
    </a-form>
  </a-modal>
</template>
