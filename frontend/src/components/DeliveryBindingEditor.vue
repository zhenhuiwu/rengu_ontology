<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { apiClient, currentApiContext } from "@/api/http";

interface Requirement {
  kind: string;
  effectTarget?: string;
  effectKind?: string;
}
interface Endpoint {
  id: string;
  name: string;
  path: string;
  method: string;
}
interface Channel {
  key: string;
  actions: string[];
}
interface System {
  id: string;
  name: string;
  category: string;
  endpoints: Endpoint[];
  effectChannels: Channel[];
}
interface Target {
  key: string;
  label: string;
  revision: string;
  mode: string;
}
interface Binding {
  config?: { sysId: string; httpEndpointId: string };
  remote?: { targetKey: string; revision: string };
}
const props = defineProps<{
  requirements: Requirement[];
  runtimeMode?: string;
  targetId: string;
  modelValue?: Binding;
  effectTargets?: Record<string, string>;
}>();
const emit = defineEmits<{
  "update:modelValue": [value: Binding];
  "update:effectTargets": [value: Record<string, string>];
}>();
const api = apiClient("static");
const systems = ref<System[]>([]);
const targets = ref<Target[]>([]);
const error = ref("");
const loading = ref(false);
const system = ref<string | undefined>(props.modelValue?.config?.sysId);
let sequence = 0;
const needsSystem = computed(() =>
  props.requirements.some(
    (item) => item.kind === "externalSystem" && !item.effectTarget,
  ),
);
const needsRemote = computed(() =>
  props.requirements.some((item) => item.kind === "remoteFunction"),
);
const effects = computed(() =>
  props.requirements.filter(
    (item) => item.kind === "externalSystem" && item.effectTarget,
  ),
);
const availableTargets = computed(() =>
  targets.value.filter((item) => item.mode === props.runtimeMode),
);
const targetValue = computed(() =>
  props.modelValue?.remote
    ? `${props.modelValue.remote.targetKey}@${props.modelValue.remote.revision}`
    : undefined,
);
const selectedSystem = computed(() =>
  systems.value.find((item) => item.id === system.value),
);
function effectOptions(kind?: string) {
  return systems.value
    .filter((item) => kind !== "Webhook" || item.category === "Webhook")
    .flatMap((item) =>
      item.effectChannels
        .filter((channel) => channel.actions.includes(props.targetId))
        .map((channel) => ({
          value: `${item.id}:${channel.key}`,
          label: `${item.name} · ${channel.key}`,
        })),
    );
}

watch(
  () => JSON.stringify(currentApiContext()),
  async () => {
    const current = ++sequence;
    systems.value = [];
    targets.value = [];
    error.value = "";
    loading.value = true;
    try {
      const result = await api.get<{ systems: System[]; functions: Target[] }>(
        "/delivery/targets",
      );
      if (current === sequence) {
        systems.value = result.systems;
        targets.value = result.functions;
      }
    } catch (e) {
      if (current === sequence)
        error.value = e instanceof Error ? e.message : String(e);
    } finally {
      if (current === sequence) loading.value = false;
    }
  },
  { immediate: true },
);
function selectSystem(value: string) {
  system.value = value;
  emit("update:modelValue", { ...props.modelValue, config: undefined });
}
function selectEndpoint(value: string) {
  if (system.value)
    emit("update:modelValue", {
      ...props.modelValue,
      config: { sysId: system.value, httpEndpointId: value },
    });
}
function selectTarget(value: string) {
  const target = availableTargets.value.find(
    (item) => `${item.key}@${item.revision}` === value,
  );
  emit("update:modelValue", {
    ...props.modelValue,
    remote: target
      ? { targetKey: target.key, revision: target.revision }
      : undefined,
  });
}
function selectEffect(source: string, value: string) {
  emit("update:effectTargets", { ...props.effectTargets, [source]: value });
}
</script>
<template>
  <div class="bindings">
    <a-alert
      v-if="error"
      type="error"
      show-icon
      :message="`无法读取绑定候选：${error}`"
    />
    <template v-if="needsSystem">
      <label
        >目标外部系统
        <a-select
          :value="system"
          :loading="loading"
          show-search
          option-filter-prop="label"
          :options="
            systems.map((item) => ({
              value: item.id,
              label: `${item.name} · ${item.id}`,
            }))
          "
          placeholder="选择目标环境的外部系统"
          @change="selectSystem"
        />
      </label>
      <p v-if="!loading && !error && !systems.length" class="hint">
        当前本体没有可用外部系统，请先到「数据接入 /
        外部系统」配置并检查查看权限。
      </p>
      <label v-if="system"
        >目标业务接口
        <a-select
          :value="modelValue?.config?.httpEndpointId"
          :options="
            selectedSystem?.endpoints.map((item) => ({
              value: item.id,
              label: `${item.name} · ${item.method} ${item.path}`,
            })) || []
          "
          placeholder="选择已配置的动作接口"
          @change="selectEndpoint"
        />
      </label>
      <p v-if="system && !selectedSystem?.endpoints.length" class="hint">
        该系统没有可用的动作接口，请先在外部系统中配置。
      </p>
    </template>
    <template v-for="item in effects" :key="item.effectTarget">
      <label
        >通知 / Webhook 目标 · {{ item.effectTarget }}
        <a-select
          :value="effectTargets?.[item.effectTarget!]"
          :options="effectOptions(item.effectKind)"
          placeholder="选择已授权的目标通道"
          @change="selectEffect(item.effectTarget!, $event)"
        />
      </label>
      <p
        v-if="!loading && !error && !effectOptions(item.effectKind).length"
        class="hint"
      >
        没有授权当前目标动作的通道，请先在外部系统配置通道和动作授权。
      </p>
    </template>
    <template v-if="needsRemote">
      <label
        >远程计算目标与修订
        <a-select
          :value="targetValue"
          :loading="loading"
          :options="
            availableTargets.map((item) => ({
              value: `${item.key}@${item.revision}`,
              label: `${item.label} · ${item.revision}`,
            }))
          "
          placeholder="选择获准的计算目标"
          @change="selectTarget"
        />
      </label>
      <p v-if="!loading && !error && !availableTargets.length" class="hint">
        当前本体没有匹配执行模式的获准远程目标，请联系部署管理员配置后重试。
      </p>
    </template>
  </div>
</template>
<style scoped>
.bindings {
  grid-column: 1 / -1;
  display: grid;
  gap: 12px;
}
.bindings label {
  display: grid;
  gap: 6px;
}
.hint {
  margin: 0;
  color: var(--g8);
}
</style>
