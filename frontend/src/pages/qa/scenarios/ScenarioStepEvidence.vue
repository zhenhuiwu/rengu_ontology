<script setup lang="ts">
import type { ScenarioResult } from '@/api/scenarios';
defineProps<{ step: ScenarioResult['steps'][number] }>();
const outcomes: Record<string, string> = { success: '预期成功', failure: '预期失败', unknown: '结果未知' };
</script>

<template>
  <section class="scenario-step-evidence" aria-label="步骤推演依据">
    <div v-if="step.status === 'rejected'" class="c-error">
      <template v-if="step.preconditionChecks?.failedItems.length">
        <p v-for="(item, i) in step.preconditionChecks.failedItems" :key="i">{{ item.name }} · {{ item.reason }}</p>
      </template>
      <template v-else>{{ step.message || '该步骤未通过推演' }}</template>
    </div>
    <div v-else-if="step.status === 'simulated'">
      <a-tag v-if="step.evidenceKind" :color="step.evidenceKind === 'contract_predicted' ? 'orange' : 'green'">
        {{ step.evidenceKind === 'contract_predicted' ? '合同预测' : '本地状态实算' }}
      </a-tag>
      <span v-if="step.outcome">{{ step.outcome.name }} · {{ outcomes[step.outcome.result] || step.outcome.result }}</span>
      <span v-if="step.preconditionChecks?.checkedCount" class="c-2">已检查 {{ step.preconditionChecks.checkedCount }} 项提交条件</span>
    </div>
    <p v-if="step.effectCoverage === 'undeclared'">外部结果未建模，字段变化未知。</p>
    <p v-if="step.outcome?.unknownFields?.length">未确定的字段：{{ step.outcome.unknownFields.join('、') }}</p>
    <p v-for="(item, i) in step.humanChecks" :key="'human'+i">需人工核验 · {{ item.name }} {{ item.reason || item.rule }}</p>
    <p v-for="(effect, i) in step.declaredEffects" :key="'effect'+i">声明效果 · {{ effect.kind }} {{ effect.target || effect.obj }} {{ effect.note || effect.field }}</p>
  </section>
</template>

<style scoped>
.scenario-step-evidence{display:grid;gap:4px;font-size:var(--font-caption);overflow-wrap:anywhere}
.scenario-step-evidence>div{display:flex;align-items:baseline;gap:6px;flex-wrap:wrap}
.scenario-step-evidence p{margin:0}
</style>
