<script setup lang="ts">
import type { Criterion, AcceptanceResult } from '@/api/goals';
import { formatDateTime } from '@/utils/dateTime';
import Disclosure from '@/components/Disclosure.vue';
withDefaults(defineProps<{ criterion?: Criterion; result?: AcceptanceResult; labels?:Record<string,string>; path?:string }>(),{path:'root'});
const kinds: Record<string, string> = { condition:'业务条件', object: '对象状态', metric: '指标', collection: '集合', connector: '外部实时状态', all: '全部条件', any: '任一条件', sustained: '持续达标', office_ticket: '维修工单' };
const operators: Record<string, string> = { eq: '等于', ne: '不等于', gt: '大于', gte: '至少', lt: '小于', lte: '至多', isNull: '为空', notNull: '非空', between: '处于区间' };
const show = (value: unknown) => value === undefined ? '' : typeof value === 'boolean' ? (value ? '是' : '否') : typeof value === 'string' ? value : JSON.stringify(value);
</script>
<template>
  <div class="criterion"><div class="criterion-line"><strong>{{ kinds[criterion?.kind || result?.kind || ''] || '验收条件' }}</strong><a-tag v-if="result" :color="result.status === 'satisfied' ? 'success' : result.status === 'unverifiable' ? 'warning' : 'default'">{{ result.status === 'satisfied' ? '已满足' : result.status === 'unverifiable' ? '无法核验' : '尚未满足' }}</a-tag>
    <span v-if="criterion?.kind === 'office_ticket'">要求：{{ criterion.assetIds?.length }} 台设备 · {{ criterion.outcome === 'closed' ? '维修反馈与人工验收通过，并已关单' : criterion.outcome === 'assigned' ? '已有有效指派' : '已有工单' }}</span>
    <span v-else-if="criterion?.kind === 'sustained'">每 {{ criterion.intervalSeconds }} 秒采样，持续 {{ criterion.durationSeconds }} 秒</span>
    <span v-else-if="criterion?.kind==='all'">所有条件同时满足</span><span v-else-if="criterion?.kind==='any'">至少一项条件满足</span><span v-else-if="labels?.[path]">{{ labels[path] }}</span><span v-else>{{ criterion?.field || criterion?.metric || criterion?.opCode || criterion?.measure }} {{ operators[criterion?.op || 'eq'] }} {{ show(criterion?.expected) }}</span>
  </div><p v-if="result?.reason" class="criterion-reason">{{ result.reason }}</p><p v-if="criterion?.kind==='sustained' && result?.completedAt">采样窗口完成于 {{formatDateTime(result.completedAt)}}；当前状态另行核对。</p><p v-if="result?.actual !== undefined && criterion?.kind!=='office_ticket'">当前：{{ show(result.actual) }}</p>
  <div v-for="(child, index) in criterion?.children || result?.children || []" :key="index" class="criterion-child"><GoalCriterion :criterion="criterion?.children?.[index]" :result="result?.children?.[index]" :labels="labels" :path="`${path}.${index}`" /></div>
  <Disclosure v-if="result?.evidence" title="查看验收读取依据"><pre>{{ JSON.stringify(result.evidence, null, 2) }}</pre></Disclosure></div>
</template>
<style scoped>.criterion{padding:10px 0}.criterion-line{display:flex;flex-wrap:wrap;align-items:center;gap:8px}.criterion p{margin:7px 0;color:var(--text-3)}.criterion-child{margin-left:16px;border-left:2px solid var(--g5);padding-left:12px}.criterion pre{max-height:300px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:var(--fs-12)}</style>
