<script setup lang="ts">
import { computed } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import {
  ApartmentOutlined,
  CheckCircleFilled,
  CloseOutlined,
  DatabaseOutlined,
  MessageOutlined,
  RightOutlined,
  RobotOutlined,
} from '@ant-design/icons-vue';
import { useAppStore } from '@/stores/app';

const props = defineProps<{
  mode: 'full' | 'banner';
  objectCount: number;
  readyCount: number;
  readonly?: boolean;
}>();

const emit = defineEmits<{
  openGuide: [];
  dismiss: [];
}>();

const app = useAppStore();
const route = useRoute();
const router = useRouter();

const hasObjects = computed(() => props.objectCount > 0);
const hasReadyData = computed(() => props.readyCount > 0);
const nextStep = computed<1 | 2 | 3>(() => {
  if (!hasObjects.value) return 1;
  if (!hasReadyData.value) return 2;
  return 3;
});

function go(path: string) {
  const oid = route.query.ontology || app.ontologyId;
  const query = oid ? { ontology: oid } : undefined;
  void router.push({ path, query });
}

function openBuilder() {
  app.setAssistantOpen(true);
}
</script>

<template>
  <!-- 空白工作空间：3 步居中冷启动引导 -->
  <div v-if="mode === 'full'" class="ob-full" role="region" aria-label="空白空间冷启动引导">
    <div class="ob-card">
      <div class="ob-head">
        <span class="ob-mark" aria-hidden="true"><ApartmentOutlined /></span>
        <h2 class="ob-title">3 步启动当前本体</h2>
      </div>

      <div class="ob-grid" role="list">
        <button
          type="button"
          role="listitem"
          class="ob-step"
          :class="{ done: hasReadyData, active: nextStep === 1 }"
          :disabled="readonly"
          @click="go('/build/data/connections')"
        >
          <span class="ob-step-icon" :class="{ done: hasReadyData }">
            <CheckCircleFilled v-if="hasReadyData" />
            <DatabaseOutlined v-else />
          </span>
          <span class="ob-step-body">
            <span class="ob-step-title">1. 数据接入</span>
            <span class="ob-step-meta">{{ hasReadyData ? `${readyCount} 个对象已就绪` : '连接数据源或托管表' }}</span>
          </span>
          <RightOutlined class="ob-arrow" aria-hidden="true" />
        </button>

        <button
          type="button"
          role="listitem"
          class="ob-step"
          :class="{ done: hasObjects, active: nextStep === 2 }"
          :disabled="readonly"
          @click="openBuilder"
        >
          <span class="ob-step-icon" :class="{ done: hasObjects }">
            <CheckCircleFilled v-if="hasObjects" />
            <RobotOutlined v-else />
          </span>
          <span class="ob-step-body">
            <span class="ob-step-title">2. 构建助手建模</span>
            <span class="ob-step-meta">{{ hasObjects ? `${objectCount} 个已发布对象` : '一键生成对象、关系与指标' }}</span>
          </span>
          <RightOutlined class="ob-arrow" aria-hidden="true" />
        </button>

        <button
          type="button"
          role="listitem"
          class="ob-step"
          :class="{ active: nextStep === 3 }"
          @click="go('/use/qa/workbench')"
        >
          <span class="ob-step-icon"><MessageOutlined /></span>
          <span class="ob-step-body">
            <span class="ob-step-title">3. 智能助手验证</span>
            <span class="ob-step-meta">用真实业务问题验证闭环</span>
          </span>
          <RightOutlined class="ob-arrow" aria-hidden="true" />
        </button>
      </div>

      <div class="ob-foot">
        <a-button v-if="!readonly" type="primary" size="small" @click="openBuilder">打开构建助手</a-button>
        <a-button v-if="!readonly" size="small" @click="go('/build/ontology/object-types')">手动创建对象</a-button>
        <a-button type="text" size="small" @click="emit('openGuide')">完整构建引导</a-button>
      </div>
    </div>
  </div>

  <!-- 已建模但尚无就绪数据：画布顶部轻量引导条 -->
  <div v-else class="ob-banner" role="status" aria-label="数据源绑定引导">
    <div class="ob-banner-steps">
      <span class="ob-bstep done"><CheckCircleFilled /> 1. 已建模（{{ objectCount }} 对象）</span>
      <RightOutlined class="ob-bsep" aria-hidden="true" />
      <span class="ob-bstep active">2. 绑定数据来源</span>
      <RightOutlined class="ob-bsep" aria-hidden="true" />
      <span class="ob-bstep">3. 智能助手验证</span>
    </div>
    <div class="ob-banner-actions">
      <a-button v-if="!readonly" type="primary" size="small" @click="go('/build/data/connections')">去配置数据连接</a-button>
      <a-button v-if="!readonly" size="small" @click="openBuilder">构建助手补齐映射</a-button>
      <button type="button" class="ob-close" aria-label="收起引导" @click="emit('dismiss')">
        <CloseOutlined />
      </button>
    </div>
  </div>
</template>

<style scoped>
.ob-full {
  position: absolute;
  inset: 0;
  z-index: 4;
  container-type: inline-size;
  display: grid;
  place-items: center;
  padding: 20px;
  overflow: auto;
  background: color-mix(in srgb, var(--surface-panel, var(--g1)) 92%, transparent);
  backdrop-filter: blur(2px);
}

.ob-card {
  width: 100%;
  max-width: 680px;
  padding: 24px 24px 20px;
  border-radius: 14px;
  border: var(--border);
  background: var(--surface-panel, var(--g1));
  box-shadow: var(--card-elevated-shadow);
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.ob-head {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  text-align: center;
}

.ob-mark {
  display: inline-grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: var(--brand-bg);
  border: 1px solid color-mix(in srgb, var(--brand) 22%, transparent);
  color: var(--brand-chip-text, var(--brand));
  font-size: 20px;
}

.ob-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  line-height: 26px;
  color: var(--text-1);
}

.ob-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.ob-step {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px;
  border-radius: 10px;
  border: 1px solid var(--divider-subtle, var(--g5));
  background: var(--surface-subtle, var(--g2));
  color: var(--text-1);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.ob-step.active {
  border-color: color-mix(in srgb, var(--brand) 48%, var(--g5));
  background: color-mix(in srgb, var(--brand-bg) 70%, var(--surface-panel, var(--g1)));
}

.ob-step:hover:not(:disabled) {
  border-color: var(--brand);
  background: var(--brand-bg);
}

.ob-step:disabled {
  background: var(--surface-subtle, var(--g2));
  border-color: var(--divider-subtle, var(--g5));
  color: var(--text-3);
  cursor: not-allowed;
}

.ob-step-icon {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--surface-panel, var(--g1));
  color: var(--brand-chip-text, var(--brand));
  font-size: 14px;
}

.ob-step-icon.done {
  color: var(--success);
}

.ob-step-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ob-step-title {
  font-size: var(--font-secondary, 13px);
  font-weight: 600;
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ob-step-meta {
  font-size: 12px;
  color: var(--text-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ob-arrow {
  flex: none;
  font-size: 11px;
  color: var(--text-3);
}

.ob-foot {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
}

.ob-banner {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 8px 16px;
  border-bottom: var(--border);
  background: color-mix(in srgb, var(--brand-bg) 62%, var(--surface-panel, var(--g1)));
}

.ob-banner-steps {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: var(--font-caption, 12px);
}

.ob-bstep {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--text-3);
}

.ob-bstep.done {
  color: var(--success);
  font-weight: 500;
}

.ob-bstep.active {
  color: var(--brand-chip-text, var(--brand));
  font-weight: 600;
}

.ob-bsep {
  font-size: 10px;
  color: var(--text-3);
}

.ob-banner-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.ob-close {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}

.ob-close:hover {
  color: var(--text-1);
  background: var(--surface-subtle);
}

@container (max-width: 600px) {
  .ob-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .ob-grid {
    grid-template-columns: 1fr;
  }
}
</style>
