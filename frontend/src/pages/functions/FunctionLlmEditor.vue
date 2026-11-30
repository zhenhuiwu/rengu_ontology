<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue';
import { apiClient, currentApiContext } from '@/api/http';
import type { FunctionSchema, LlmContextBinding, LlmFunctionSpec } from '@/api/functions';
import { listModels, type ExtendedLlmFunctionSpec } from '@/api/modelsHub';

const { disabled = false } = defineProps<{
  disabled?: boolean;
}>();

const spec = defineModel<ExtendedLlmFunctionSpec>('spec', { required: true });
const prompt = defineModel<string>('prompt', { required: true });

interface FieldRow {
  name: string;
  type: 'string' | 'integer' | 'number' | 'boolean' | 'array' | 'object';
  required: boolean;
  enumText: string;
  description: string;
}

const SCALAR_TYPES = [
  { value: 'string', label: '文本' },
  { value: 'integer', label: '整数' },
  { value: 'number', label: '数值' },
  { value: 'boolean', label: '布尔' },
  { value: 'array', label: '文本列表' },
];

const INPUT_TYPES = [
  ...SCALAR_TYPES,
  { value: 'object', label: '对象' },
];

const inputRows = ref<FieldRow[]>([]);
const outputMode = shallowRef<'object' | 'scalar' | 'raw'>('object');
const outputRows = ref<FieldRow[]>([]);
const scalarOutputType = shallowRef<'string' | 'integer' | 'number' | 'boolean'>('string');
const scalarOutputEnum = shallowRef('');
const scalarOutputDesc = shallowRef('');
const rawOutputJson = shallowRef('');
const rawOutputError = shallowRef('');
const objectTypeOptions = shallowRef<{ value: string; label: string }[]>([]);
const llmModelOptions = shallowRef<{ value: string; label: string }[]>([]);

function setModelKey(val: unknown) {
  const cleaned = typeof val === 'string' ? val.trim() : '';
  const next: ExtendedLlmFunctionSpec = { ...spec.value };
  if (cleaned) next.modelKey = cleaned;
  else delete next.modelKey;
  spec.value = next;
}

let lastSchemaSignature = '';

function schemaSignature(input?: FunctionSchema, output?: FunctionSchema): string {
  return JSON.stringify([input ?? null, output ?? null]);
}

function schemaToRows(schema: FunctionSchema | undefined): FieldRow[] {
  if (!schema || schema.type !== 'object' || !schema.properties) return [];
  const req = new Set(schema.required ?? []);
  return Object.entries(schema.properties).map(([name, field]) => ({
    name,
    type: (field.type === 'null' ? 'string' : field.type) as FieldRow['type'],
    required: req.has(name),
    enumText: Array.isArray(field.enum) ? field.enum.map(String).join(', ') : '',
    description: field.description ?? '',
  }));
}

function parseEnumChoices(raw: string, type: string): unknown[] | undefined {
  const parts = raw
    .split(/[,，]/)
    .map(item => item.trim())
    .filter(Boolean);
  if (!parts.length || type === 'object' || type === 'array') return undefined;
  if (type === 'integer') {
    const nums = parts.map(v => Number.parseInt(v, 10)).filter(Number.isFinite);
    return nums.length ? nums : undefined;
  }
  if (type === 'number') {
    const nums = parts.map(Number).filter(Number.isFinite);
    return nums.length ? nums : undefined;
  }
  if (type === 'boolean') {
    const bools = parts.filter(v => v === 'true' || v === 'false').map(v => v === 'true');
    return bools.length ? bools : undefined;
  }
  return parts;
}

function rowsToObjectSchema(rows: FieldRow[]): FunctionSchema {
  const properties: Record<string, FunctionSchema> = {};
  const required: string[] = [];
  for (const row of rows) {
    const key = row.name.trim();
    if (!key) continue;
    let field: FunctionSchema;
    if (row.type === 'array') {
      field = { type: 'array', items: { type: 'string' } };
    } else if (row.type === 'object') {
      field = { type: 'object', properties: {}, required: [], additionalProperties: false };
    } else {
      field = { type: row.type };
      const choices = parseEnumChoices(row.enumText, row.type);
      if (choices) field.enum = choices;
    }
    if (row.description.trim()) field.description = row.description.trim();
    properties[key] = field;
    if (row.required) required.push(key);
  }
  return {
    type: 'object',
    properties,
    required,
    additionalProperties: false,
  };
}

function hydrateFromSpec(value: LlmFunctionSpec) {
  lastSchemaSignature = schemaSignature(value.inputSchema, value.outputSchema);
  inputRows.value = schemaToRows(value.inputSchema);
  const out = value.outputSchema;
  rawOutputJson.value = JSON.stringify(out, null, 2);
  rawOutputError.value = '';
  if (out?.type === 'object') {
    const hasNestedComplex = Object.values(out.properties ?? {}).some(
      child => child.type === 'object' || (child.type === 'array' && child.items?.type !== 'string'),
    );
    if (hasNestedComplex) {
      outputMode.value = 'raw';
    } else {
      outputMode.value = 'object';
      outputRows.value = schemaToRows(out);
    }
  } else if (out && ['string', 'integer', 'number', 'boolean'].includes(out.type)) {
    outputMode.value = 'scalar';
    scalarOutputType.value = out.type as 'string' | 'integer' | 'number' | 'boolean';
    scalarOutputEnum.value = Array.isArray(out.enum) ? out.enum.map(String).join(', ') : '';
    scalarOutputDesc.value = out.description ?? '';
  } else {
    outputMode.value = 'raw';
  }
}

watch(
  () => spec.value,
  next => {
    if (next && schemaSignature(next.inputSchema, next.outputSchema) !== lastSchemaSignature) {
      hydrateFromSpec(next);
    }
  },
  { immediate: true },
);

function syncSchemas() {
  const nextInput = rowsToObjectSchema(inputRows.value);
  let nextOutput = spec.value.outputSchema;
  if (outputMode.value === 'object') {
    nextOutput = rowsToObjectSchema(outputRows.value);
    rawOutputJson.value = JSON.stringify(nextOutput, null, 2);
    rawOutputError.value = '';
  } else if (outputMode.value === 'scalar') {
    const choices = parseEnumChoices(scalarOutputEnum.value, scalarOutputType.value);
    nextOutput = {
      type: scalarOutputType.value,
      ...(scalarOutputDesc.value.trim() ? { description: scalarOutputDesc.value.trim() } : {}),
      ...(choices ? { enum: choices } : {}),
    };
    rawOutputJson.value = JSON.stringify(nextOutput, null, 2);
    rawOutputError.value = '';
  } else {
    try {
      const parsed = JSON.parse(rawOutputJson.value);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        nextOutput = parsed as FunctionSchema;
        rawOutputError.value = '';
      } else {
        rawOutputError.value = '输出 JSON Schema 须为对象';
      }
    } catch {
      rawOutputError.value = '输出 JSON Schema 语法格式不正确';
    }
  }
  const nextSig = schemaSignature(nextInput, nextOutput);
  if (nextSig === lastSchemaSignature) return;
  lastSchemaSignature = nextSig;
  spec.value = {
    ...spec.value,
    inputSchema: nextInput,
    outputSchema: nextOutput,
  };
}

watch(
  [inputRows, outputMode, outputRows, scalarOutputType, scalarOutputEnum, scalarOutputDesc, rawOutputJson],
  syncSchemas,
  { deep: true },
);

const idParamOptions = computed(() =>
  inputRows.value
    .filter(row => row.name.trim() && (row.type === 'string' || row.type === 'integer'))
    .map(row => ({ value: row.name.trim(), label: row.name.trim() })),
);

const variableTokens = computed(() => {
  const inputs = inputRows.value
    .map(r => r.name.trim())
    .filter(Boolean)
    .map(name => `{{${name}}}`);
  const contexts = (spec.value.contextBindings ?? [])
    .map(b => b.key.trim())
    .filter(Boolean)
    .map(key => `{{context.${key}}}`);
  return [...inputs, ...contexts];
});

function appendVariable(token: string) {
  prompt.value = prompt.value ? `${prompt.value}${prompt.value.endsWith(' ') ? '' : ' '}${token}` : token;
}

function addInputRow() {
  inputRows.value.push({
    name: `param_${inputRows.value.length + 1}`,
    type: 'string',
    required: true,
    enumText: '',
    description: '',
  });
}

function addOutputRow() {
  outputRows.value.push({
    name: `field_${outputRows.value.length + 1}`,
    type: 'string',
    required: true,
    enumText: '',
    description: '',
  });
}

function addContextBinding() {
  const bindings: LlmContextBinding[] = [
    ...(spec.value.contextBindings ?? []),
    {
      key: `ctx_${(spec.value.contextBindings?.length ?? 0) + 1}`,
      kind: 'object',
      objectType: objectTypeOptions.value[0]?.value ?? '',
      idParam: idParamOptions.value[0]?.value ?? '',
      direction: 'both',
      limit: 10,
    },
  ];
  spec.value = { ...spec.value, contextBindings: bindings };
}

function removeContextBinding(idx: number) {
  const bindings = [...(spec.value.contextBindings ?? [])];
  bindings.splice(idx, 1);
  spec.value = { ...spec.value, contextBindings: bindings };
}

function updateBinding(idx: number, patch: Partial<LlmContextBinding>) {
  const bindings = [...(spec.value.contextBindings ?? [])];
  bindings[idx] = { ...bindings[idx], ...patch };
  spec.value = { ...spec.value, contextBindings: bindings };
}

onMounted(async () => {
  const ctx = currentApiContext();
  const tasks: Promise<void>[] = [
    listModels({ kind: 'llm' })
      .then((res) => {
        llmModelOptions.value = (res?.items ?? [])
          .filter((item) => item.status === 'active')
          .map((item) => ({
            value: item.modelKey,
            label: `${item.name}（${item.modelKey}）`,
          }));
      })
      .catch(() => {
        // Model Hub endpoints may be empty or unavailable.
      }),
  ];
  if (ctx.ontologyId) {
    tasks.push(
      apiClient('static')
        .get<{ items?: { id: string; name: string }[] }>('/object-types', {
          query: { page: 1, size: 100 },
        })
        .then((res) => {
          if (Array.isArray(res?.items)) {
            objectTypeOptions.value = res.items.map((item) => ({
              value: item.id,
              label: `${item.name}（${item.id}）`,
            }));
          }
        })
        .catch(() => {
          // Keep manual object code input available even when object catalog isn't loaded.
        }),
    );
  }
  await Promise.allSettled(tasks);
});
</script>

<template>
  <div class="llm-editor">
    <div class="llm-grid">
      <a-form-item label="模型中心端点">
        <a-select
          :value="spec.modelKey || undefined"
          :disabled="disabled"
          allow-clear
          show-search
          option-filter-prop="label"
          :options="llmModelOptions"
          placeholder="留空按模型通道路由"
          @change="setModelKey"
        />
      </a-form-item>
      <a-form-item label="模型通道">
        <a-select
          :value="spec.modelUsage"
          :disabled="disabled"
          :options="[
            { value: 'qa', label: '智能问答模型' },
            { value: 'ontology', label: '本体建模模型' },
          ]"
          @change="(v: 'qa' | 'ontology') => (spec = { ...spec, modelUsage: v })"
        />
      </a-form-item>
      <a-form-item label="采样温度">
        <a-input-number
          :value="spec.temperature"
          :disabled="disabled"
          :min="0"
          :max="1"
          :step="0.1"
          @change="(v: number | null) => (spec = { ...spec, temperature: typeof v === 'number' ? v : 0 })"
        />
      </a-form-item>
    </div>

    <a-form-item label="系统提示词">
      <a-textarea
        :value="spec.systemPrompt"
        :disabled="disabled"
        :auto-size="{ minRows: 2, maxRows: 5 }"
        :maxlength="8192"
        placeholder="补充角色或业务约束"
        @update:value="(v: string) => (spec = { ...spec, systemPrompt: v })"
      />
    </a-form-item>

    <div class="llm-block">
      <div class="llm-block-head">
        <span class="fw-600">输入参数</span>
        <a-button size="small" :disabled="disabled || inputRows.length >= 32" @click="addInputRow">添加入参</a-button>
      </div>
      <div v-if="!inputRows.length" class="llm-empty t-12 c-3">暂无输入参数</div>
      <div v-for="(row, index) in inputRows" :key="index" class="llm-schema-row">
        <a-input v-model:value="row.name" :disabled="disabled" placeholder="参数标识" />
        <a-select v-model:value="row.type" :disabled="disabled" :options="INPUT_TYPES" />
        <a-input v-model:value="row.enumText" :disabled="disabled || row.type === 'object' || row.type === 'array'" placeholder="枚举值（逗号分隔）" />
        <a-input v-model:value="row.description" :disabled="disabled" placeholder="参数说明" />
        <label class="llm-req"><a-checkbox v-model:checked="row.required" :disabled="disabled" /><span>必填</span></label>
        <a-button type="link" danger size="small" :disabled="disabled" @click="inputRows.splice(index, 1)">移除</a-button>
      </div>
    </div>

    <div class="llm-block">
      <div class="llm-block-head">
        <span class="fw-600">关联对象上下文</span>
        <a-button size="small" :disabled="disabled || (spec.contextBindings?.length ?? 0) >= 8" @click="addContextBinding">添加上下文</a-button>
      </div>
      <div v-if="!spec.contextBindings?.length" class="llm-empty t-12 c-3">未配置对象上下文</div>
      <div v-for="(binding, idx) in spec.contextBindings" :key="idx" class="llm-ctx-row">
        <a-input
          :value="binding.key"
          :disabled="disabled"
          placeholder="变量名"
          @update:value="(v: string) => updateBinding(idx, { key: v })"
        />
        <a-select
          :value="binding.kind"
          :disabled="disabled"
          :options="[
            { value: 'object', label: '单对象' },
            { value: 'links', label: '关联对象' },
            { value: 'query', label: '条件检索' },
          ]"
          @change="(v: 'object' | 'links' | 'query') => updateBinding(idx, { kind: v })"
        />
        <a-auto-complete
          :value="binding.objectType"
          :disabled="disabled"
          :options="objectTypeOptions"
          placeholder="对象类型"
          @change="(v: string) => updateBinding(idx, { objectType: String(v ?? '') })"
        />
        <a-select
          v-if="binding.kind !== 'query'"
          :value="binding.idParam || undefined"
          :disabled="disabled"
          :options="idParamOptions"
          placeholder="主键入参"
          @change="(v: string) => updateBinding(idx, { idParam: v })"
        />
        <a-select
          v-else
          :value="binding.kwParam || undefined"
          :disabled="disabled"
          allow-clear
          :options="idParamOptions"
          placeholder="关键词入参"
          @change="(v: string | undefined) => updateBinding(idx, { kwParam: v })"
        />
        <a-input
          v-if="binding.kind === 'links'"
          :value="binding.linkType"
          :disabled="disabled"
          placeholder="关系编码"
          @update:value="(v: string) => updateBinding(idx, { linkType: v })"
        />
        <a-input-number
          v-else-if="binding.kind === 'query'"
          :value="binding.limit ?? 10"
          :disabled="disabled"
          :min="1"
          :max="50"
          placeholder="条数"
          @change="(v: number | null) => updateBinding(idx, { limit: v ?? 10 })"
        />
        <span v-else class="llm-ctx-spacer" />
        <a-button type="link" danger size="small" :disabled="disabled" @click="removeContextBinding(idx)">移除</a-button>
      </div>
    </div>

    <a-form-item label="Prompt 模板" required>
      <div v-if="variableTokens.length" class="llm-vars">
        <button
          v-for="token in variableTokens"
          :key="token"
          type="button"
          class="llm-pill num"
          :disabled="disabled"
          @click="appendVariable(token)"
        >
          {{ token }}
        </button>
      </div>
      <a-textarea
        v-model:value="prompt"
        :disabled="disabled"
        :auto-size="{ minRows: 5, maxRows: 12 }"
        :maxlength="32768"
        placeholder="输入提示词，可用 {{参数名}} 或 {{context.变量名}} 引用变量"
      />
    </a-form-item>

    <div class="llm-block">
      <div class="llm-block-head">
        <span class="fw-600">输出结构</span>
        <a-segmented
          v-model:value="outputMode"
          size="small"
          :disabled="disabled"
          :options="[
            { value: 'object', label: '对象字段' },
            { value: 'scalar', label: '单值' },
            { value: 'raw', label: 'JSON Schema' },
          ]"
        />
      </div>

      <template v-if="outputMode === 'object'">
        <div v-for="(row, index) in outputRows" :key="index" class="llm-schema-row">
          <a-input v-model:value="row.name" :disabled="disabled" placeholder="字段名" />
          <a-select v-model:value="row.type" :disabled="disabled" :options="SCALAR_TYPES" />
          <a-input v-model:value="row.enumText" :disabled="disabled || row.type === 'array'" placeholder="枚举值（逗号分隔）" />
          <a-input v-model:value="row.description" :disabled="disabled" placeholder="字段说明" />
          <label class="llm-req"><a-checkbox v-model:checked="row.required" :disabled="disabled" /><span>必填</span></label>
          <a-button type="link" danger size="small" :disabled="disabled" @click="outputRows.splice(index, 1)">移除</a-button>
        </div>
        <div>
          <a-button size="small" :disabled="disabled || outputRows.length >= 32" @click="addOutputRow">添加输出字段</a-button>
        </div>
      </template>

      <div v-else-if="outputMode === 'scalar'" class="llm-scalar-row">
        <a-select v-model:value="scalarOutputType" :disabled="disabled" :options="SCALAR_TYPES.slice(0, 4)" />
        <a-input v-model:value="scalarOutputEnum" :disabled="disabled" placeholder="可选枚举值（逗号分隔）" />
        <a-input v-model:value="scalarOutputDesc" :disabled="disabled" placeholder="返回值语义说明" />
      </div>

      <div v-else class="llm-raw">
        <a-alert v-if="rawOutputError" type="error" :message="rawOutputError" show-icon />
        <a-textarea v-model:value="rawOutputJson" :disabled="disabled" :auto-size="{ minRows: 5, maxRows: 12 }" class="num" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.llm-editor {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.llm-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 20px;
}
.llm-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 0 6px;
  background: transparent;
  border: 0;
  border-top: 1px solid var(--line-subtle, var(--g4));
  border-radius: 0;
  margin-bottom: 8px;
}
.llm-block-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}
.llm-empty {
  padding: 4px 0;
}
.llm-schema-row {
  display: grid;
  grid-template-columns: minmax(110px, 1.1fr) 136px minmax(120px, 1.2fr) minmax(130px, 1.5fr) auto auto;
  gap: 8px;
  align-items: center;
}
.llm-ctx-row {
  display: grid;
  grid-template-columns: minmax(96px, 1fr) 144px minmax(130px, 1.3fr) minmax(110px, 1.1fr) minmax(110px, 1.1fr) auto;
  gap: 8px;
  align-items: center;
}
.llm-scalar-row {
  display: grid;
  grid-template-columns: 150px minmax(150px, 1fr) minmax(180px, 1.5fr);
  gap: 8px;
}
.llm-req {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
  font-size: var(--fs-12, 12px);
}
.llm-vars {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}
.llm-pill {
  padding: 2px 8px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--g2);
  color: var(--g9);
  font-size: var(--fs-12, 12px);
  cursor: pointer;
}
.llm-pill:hover:not(:disabled) {
  border-color: var(--brand);
  color: var(--brand-text);
}
.llm-raw {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
@media (max-width: 820px) {
  .llm-grid,
  .llm-schema-row,
  .llm-ctx-row,
  .llm-scalar-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
