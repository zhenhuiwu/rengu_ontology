<script setup lang="ts">
import AppPagination from '@/components/AppPagination.vue';
import InfoTip from '@/components/InfoTip.vue';
import ObjRef from '@/components/ObjRef.vue';
import StatusDot from '@/components/StatusDot.vue';
import FormModal from '@/components/layout/FormModal.vue';
import type { HitDim, ReplayDto } from '@/api/dynamic';

defineProps<{
  open: boolean;
  title: string;
  live: boolean;
  readonly: boolean;
  reason: string;
  running: boolean;
  metricBumped: { name: string }[];
  triggerKind?: '定时' | '事件';
  rmode: 'snapshot' | 'events';
  rrange: '7d' | '30d';
  hranges: { label: string; value: string }[];
  rver: 'cur' | 'draft';
  verOpts: { label: string; value: string }[];
  replayError: string;
  result: any;
  realReplay: ReplayDto | null;
  cooldown: string;
  sampleCols: any[];
  samples: { items: any[]; total: number };
  dedupeText: string;
  dimsOf: (row: any) => HitDim[];
  page: number;
  size: number;
  defaultSize: number;
}>();

const emit = defineEmits<{
  cancel: [];
  run: [];
  'update:rmode': [value: 'snapshot' | 'events'];
  'update:rrange': [value: '7d' | '30d'];
  'update:rver': [value: 'cur' | 'draft'];
  'update:page': [value: number];
  'update:size': [value: number];
}>();
</script>

<template>
  <FormModal :open="open" size="wide" readonly :title="title" @cancel="emit('cancel')">
    <template #actions>
      <a-tooltip :title="reason">
        <a-button type="primary" :loading="running" :disabled="readonly" @click="emit('run')">开始试跑</a-button>
      </a-tooltip>
    </template>

    <div class="ru-modal-wrap">
      <div v-if="metricBumped.length" class="ru-remind">
        <span class="c-warning">草稿引用的{{ metricBumped.map((m) => m.name).join('、') }}口径已修改，请确认命中变化后再发布。</span>
      </div>
      <div class="ru-tool">
        <a-segmented
          v-if="live"
          :value="rmode"
          :options="[
            { label: '当前数据推演', value: 'snapshot', disabled: triggerKind === '事件' },
            { label: '历史事件回放', value: 'events', disabled: triggerKind === '定时' },
          ]"
          size="small"
          @update:value="emit('update:rmode', $event as 'snapshot' | 'events')"
        />
        <template v-if="!live || rmode === 'events'">
          <span class="ru-label">时间范围</span>
          <a-segmented :value="rrange" :options="hranges" size="small" @update:value="emit('update:rrange', $event as '7d' | '30d')" />
        </template>
        <span class="ru-label">试跑版本</span>
        <a-segmented :value="rver" :options="verOpts" size="small" @update:value="emit('update:rver', $event as 'cur' | 'draft')" />
      </div>

      <a-alert v-if="replayError" type="error" show-icon :message="replayError" />
      <template v-if="result">
        <template v-if="realReplay">
          <a-alert v-if="realReplay.unknown" type="warning" show-icon :message="`${realReplay.unknown} 个样本缺少有效输入，详见列表`" />
          <dl class="ru-kv-grid">
            <div class="ru-kv-row"><dt>可见样本</dt><dd class="num">{{ realReplay.candidates }}</dd></div>
            <div class="ru-kv-row"><dt>已求值</dt><dd class="num">{{ realReplay.evaluated }}</dd></div>
            <div class="ru-kv-row"><dt>条件满足</dt><dd class="num">{{ realReplay.would }}</dd></div>
            <div class="ru-kv-row"><dt>无法求值</dt><dd class="num">{{ realReplay.unknown }}</dd></div>
            <div v-if="realReplay.filtered" class="ru-kv-row"><dt>事件筛选排除</dt><dd class="num">{{ realReplay.filtered }}</dd></div>
            <div class="ru-kv-row">
              <dt>计算时间<InfoTip :text="`${realReplay.notice} 分页固定本次计算时间，有效期 10 分钟；输入变化需重新试跑。`" /></dt>
              <dd class="num">{{ realReplay.ranAt }} · {{ rver === 'draft' ? '已保存草稿' : '当前规则' }}</dd>
            </div>
          </dl>
        </template>
        <dl v-else class="ru-kv-grid">
          <div class="ru-kv-row"><dt>当前规则命中</dt><dd class="num">{{ result.actual }}</dd></div>
          <div class="ru-kv-row"><dt>试跑命中（{{ rver === 'draft' ? '草稿' : '当前规则' }}）</dt><dd class="num">{{ result.would }}</dd></div>
          <div class="ru-kv-row"><dt>新增命中</dt><dd class="num">{{ result.added }}</dd></div>
          <div class="ru-kv-row"><dt>不再命中</dt><dd class="num">{{ result.removed }}</dd></div>
          <div class="ru-kv-row">
            <dt>被去重<InfoTip :text="`命中数只统计会生成告警或通知的记录；冷却期（${cooldown}）内同去重键样本不重复计入`" /></dt>
            <dd class="num">{{ result.deduped }}</dd>
          </div>
        </dl>

        <div class="ru-replay-table paged-scroll">
          <a-table
            :columns="sampleCols"
            :data-source="samples.items"
            :pagination="false"
            size="middle"
            row-key="key"
            :locale="{ emptyText: realReplay?.candidates === 0 ? '没有可见的真实数据样本，无法据此判断规则效果' : '没有条件满足或无法求值的样本' }"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'obj'"><ObjRef :kind="record.objKind" :id="record.objId">{{ record.objLabel }}</ObjRef></template>
              <template v-else-if="column.key === 'dims'">
                <template v-if="dimsOf(record).length">
                  <template v-for="(dm, i) in dimsOf(record)" :key="`${dm.objKind}:${dm.id}`">
                    {{ i ? '、' : '' }}<ObjRef :kind="dm.objKind" :id="dm.id">{{ dm.label ?? dm.id }}</ObjRef>
                  </template>
                </template>
                <span v-else class="c-3">--</span>
              </template>
              <template v-else-if="column.key === 'diff'">
                <StatusDot :tone="record.diff === '被去重' ? 'draft' : 'normal'" :text="record.diff === '被去重' ? `被去重 · ${dedupeText}` : record.diff" />
              </template>
            </template>
          </a-table>
        </div>
        <AppPagination
          :page="page"
          :size="size"
          :total="samples.total"
          :default-size="defaultSize"
          unit="条"
          :empty="false"
          @update:page="emit('update:page', $event)"
          @update:size="emit('update:size', $event)"
        />
      </template>
      <a-empty v-else class="ru-empty" description="暂无试跑结果" />
    </div>
  </FormModal>
</template>

<style scoped>
.ru-modal-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.ru-tool { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: none; }
.ru-label { color: var(--text-3); font-size: var(--font-secondary); margin: 0; }
.ru-remind { display: flex; align-items: center; gap: 12px; padding: 8px 12px; border: 1px solid var(--warning); border-radius: var(--radius); background: var(--warning-bg); }
.ru-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.ru-kv-row { display: grid; grid-template-columns: 112px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.ru-kv-row dt { margin: 0; color: var(--text-3); display: inline-flex; align-items: center; gap: 4px; }
.ru-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ru-replay-table { flex: 1; min-width: 0; min-height: 0; }
.ru-empty { margin-top: 48px; }
@media (max-width: 900px) {
  .ru-kv-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
