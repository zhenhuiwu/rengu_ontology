<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { listBuildJobs, listBuildJobEvents, type BuildJob, type BuildJobEvent } from '@/api/autoOntologyPlans';

const props = defineProps<{ planId: string }>();
const jobs = ref<BuildJob[]>([]);
const nextJob = ref<number | null>(null);
const selected = ref('');
const events = ref<BuildJobEvent[]>([]);
const nextEvent = ref<number | null>(null);
const busy = ref(false);
const error = ref('');
const names: Record<string, string> = { queued: '等待保存', running: '正在保存', recovering: '等待恢复', cancel_requested: '正在取消', completed: '保存完成', failed: '需要处理', blocked: '等待条件恢复', cancelled: '已停止' };
let disposed = false;

async function readEvents(id: string, after = 0) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try {
    const value = await listBuildJobEvents(id, after);
    if (disposed) return;
    selected.value = id;
    events.value = after ? [...events.value, ...value.items] : value.items;
    nextEvent.value = value.nextAfter;
  } catch (cause) { if (!disposed && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '暂时无法读取作业记录'; }
  finally { busy.value = false; }
}
function selectJob(value: unknown) {
  void readEvents(String(value));
}
async function readJobs(after = 0) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try {
    const value = await listBuildJobs(props.planId, after);
    if (disposed) return;
    jobs.value = after ? [...jobs.value, ...value.items] : value.items;
    nextJob.value = value.nextAfter;
  } catch (cause) { if (!disposed && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '暂时无法读取后台作业'; }
  finally { busy.value = false; }
  if (!disposed && jobs.value[0] && !after) await readEvents(jobs.value[0].id);
}
onMounted(() => { void readJobs(); });
onBeforeUnmount(() => { disposed = true; });
</script>

<template>
  <section class="job-history" aria-label="后台作业记录" :aria-busy="busy">
    <div class="job-controls">
      <a-select :value="selected || undefined" aria-label="选择后台作业" :disabled="busy" @change="selectJob">
        <a-select-option v-for="(job, index) in jobs" :key="job.id" :value="job.id">{{ index === 0 ? '最近作业' : `更早作业 ${index}` }} · {{ names[job.state] }} · {{ job.completedSteps }}/{{ job.totalSteps }}</a-select-option>
      </a-select>
      <a-button size="small" :disabled="busy" @click="readJobs()">刷新</a-button>
    </div>
    <a-button v-if="nextJob !== null" type="link" size="small" :disabled="busy" @click="readJobs(nextJob ?? 0)">更早作业</a-button>
    <ol v-if="events.length">
      <li v-for="event in events" :key="event.id" :title="event.at">
        {{ event.message }}
        <p v-if="event.error" role="alert">{{ event.error.message }}</p>
      </li>
    </ol>
    <a-button v-if="nextEvent !== null" type="link" size="small" :disabled="busy" @click="readEvents(selected, nextEvent ?? 0)">继续读取</a-button>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-else-if="!busy && !events.length">暂无作业记录</p>
  </section>
</template>

<style scoped>
.job-history { margin-top: 12px; font-size: 12px; color: var(--g8); }
.job-controls { display: flex; align-items: center; gap: 8px; }
.job-controls :deep(.ant-select) { flex: 1; min-width: 0; }
ol { padding-left: 18px; margin: 12px 0; }
li { margin: 8px 0; line-height: 1.7; overflow-wrap: anywhere; }
p { margin: 4px 0; }
.error, li p { color: var(--error); }
</style>
