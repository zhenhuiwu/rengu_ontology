<script setup lang="ts">
import { humanCheckText, declaredEditText, type ActionReview } from './actionReview';
defineOptions({ inheritAttrs: false });
defineProps<ActionReview>();
</script>

<template>
  <a-descriptions v-if="httpLifecycle" size="small" :column="3" class="lifecycle-evidence">
    <a-descriptions-item label="并发校验">{{ httpLifecycle.concurrency === 'etag' ? '强版本 If-Match' : '期望状态条件' }}</a-descriptions-item>
    <a-descriptions-item label="外部合同回执">{{ httpLifecycle.outcome === 'SUCCESS' ? '已校验成功证据' : httpLifecycle.outcome === 'NOT_EXECUTED' ? '已确认未执行' : '尚无已验证回执' }}</a-descriptions-item>
    <a-descriptions-item v-if="httpLifecycle.contractDigest" label="合同摘要" :span="3"><span class="lifecycle-digest">{{ httpLifecycle.contractDigest }}</span></a-descriptions-item>
  </a-descriptions>
  <a-alert v-if="reviewUnavailable" type="info" :message="reviewUnavailable" show-icon />
  <div v-else-if="humanChecks?.length || declaredEdits?.length" class="action-review">
    <div v-if="humanChecks?.length">
      <div class="fw-600">需人工复核</div>
      <div v-for="(item, index) in humanChecks" :key="index">{{ index + 1 }}. {{ humanCheckText(item) }}</div>
    </div>
    <div v-if="declaredEdits?.length">
      <div class="fw-600">外部系统声明效果</div>
      <div class="c-3">以下由外部系统承担，不代表本地已完成。</div>
      <div v-for="(item, index) in declaredEdits" :key="index">{{ index + 1 }}. {{ declaredEditText(item) }}</div>
    </div>
  </div>
</template>

<style scoped>
.action-review { display: flex; flex-direction: column; gap: 12px; padding: 12px 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.lifecycle-evidence { margin: 12px 0; }
.lifecycle-digest { overflow-wrap: anywhere; font-family: monospace; }
</style>
