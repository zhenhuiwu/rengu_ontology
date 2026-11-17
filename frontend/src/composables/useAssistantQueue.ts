import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue';
import { currentApiContext, isApiError } from '@/api/http';
import { useAuthStore } from '@/stores/auth';
import * as api from '@/api/assistantQueue';

export function useAssistantQueue(channel: 'qa' | 'build', conversation: Ref<string>, enabled: Ref<boolean>,
  accepted: (item: api.QueuedMessage) => void | Promise<void>, changed: () => void | Promise<void>) {
  const auth = useAuthStore();
  const items = ref<api.QueuedMessage[]>([]), error = ref(''), submitting = ref(false), uncertain = ref('');
  const nextBefore = ref<number | null>(null);
  const scope = computed(() => JSON.stringify([currentApiContext(), auth.user?.code]));
  const key = () => `assistant-queue:${channel}:${scope.value}`;
  let epoch = 0, request = 0, alive = true, signature = '', timer: ReturnType<typeof setTimeout> | undefined;
  let historyLoaded = false;
  const active = computed(() => items.value.some(item => ['queued', 'running', 'waiting'].includes(item.state)));
  function remember(nonce: string) {
    if (nonce) sessionStorage.setItem(key(), nonce); else sessionStorage.removeItem(key());
    uncertain.value = nonce;
  }
  async function recover() {
    if (!uncertain.value || !enabled.value) return;
    const current = epoch, nonce = uncertain.value;
    try {
      const result = await api.recoverAssistantMessage(nonce);
      if (!alive || current !== epoch || nonce !== uncertain.value) return;
      if (result.found && result.item) {
        remember(''); error.value = '';
        if (!conversation.value || conversation.value === result.item.conversationId) await accepted(result.item);
        else error.value = '原消息已接收，可从原会话查看处理进展。';
      } else error.value = '原消息尚未查到接收记录，可用原编号重试。';
    } catch (cause) { if (current === epoch) error.value = cause instanceof Error ? cause.message : '暂时无法查询原排队消息'; }
  }
  async function refresh(more = false) {
    clearTimeout(timer);
    const current = epoch, serial = ++request, id = conversation.value;
    try {
      if (uncertain.value) await recover();
      if (!enabled.value || !id) return;
      const result = await api.listAssistantQueue(channel, id, more ? nextBefore.value || 0 : 0);
      if (!alive || current !== epoch || serial !== request || id !== conversation.value) return;
      const retained = more ? items.value : historyLoaded ? items.value.filter(item => ['completed', 'cancelled'].includes(item.state)) : [];
      items.value = [...new Map([...retained, ...result.items].map(item => [item.id, item])).values()].sort((a, b) => a.sequence - b.sequence);
      if (more || !historyLoaded) nextBefore.value = result.nextBefore;
      if (more) historyLoaded = true;
      const updated = JSON.stringify(result.items.map(item => [item.id, item.version, item.state, item.progress?.slice(-1)[0]?.id]));
      if (signature && signature !== updated) await changed();
      signature = updated;
      if (!uncertain.value) error.value = '';
    } catch (cause) { if (current === epoch) error.value = cause instanceof Error ? cause.message : '暂时无法读取消息队列'; }
    finally {
      if (alive && current === epoch && enabled.value) timer = setTimeout(() => void refresh(), active.value || uncertain.value ? 1500 : 5000);
    }
  }
  let pending: api.QueueInput | undefined;
  async function enqueue(message: string, mode: 'plan' | 'auto' = 'plan', retry = false) {
    if (!enabled.value || submitting.value || !message.trim() || uncertain.value && !retry) return;
    const current = epoch;
    const body = retry && pending ? pending : { channel, conversationId: conversation.value || undefined, message: message.trim(), mode, requestId: retry && uncertain.value ? uncertain.value : crypto.randomUUID() };
    submitting.value = true;
    try {
      pending = body; remember(body.requestId);
      const item = await api.enqueueAssistant(body);
      if (!alive || current !== epoch) return;
      remember(''); pending = undefined; error.value = '';
      if ((body.conversationId || '') === conversation.value) await accepted(item);
      await refresh();
      return item;
    } catch (cause) {
      if (current === epoch) {
        if (isApiError(cause) && [400, 401, 403, 404, 422].includes(cause.status)) { remember(''); pending = undefined; }
        error.value = cause instanceof Error ? cause.message : '接收结果尚未确认，请核对原消息';
      }
    } finally { if (current === epoch) submitting.value = false; }
  }
  async function change(item: api.QueuedMessage, operation: 'edit' | 'cancel' | 'retry', message?: string) {
    const current = epoch;
    try { await api.changeQueuedMessage(item, operation, message); if (current === epoch) await refresh(); }
    catch (cause) { if (current === epoch) error.value = cause instanceof Error ? cause.message : '队列状态已变化，请刷新'; }
  }
  watch(scope, () => {
    epoch++; request++; signature = ''; historyLoaded = false; pending = undefined; items.value = []; submitting.value = false;
    clearTimeout(timer);
    try { uncertain.value = sessionStorage.getItem(key()) || ''; } catch { uncertain.value = ''; }
    void refresh();
  }, { immediate: true, flush: 'sync' });
  watch([conversation, enabled], () => { request++; signature = ''; historyLoaded = false; items.value = []; void refresh(); });
  onBeforeUnmount(() => { alive = false; epoch++; clearTimeout(timer); });
  return { items, active, error, submitting, uncertain, nextBefore, refresh, recover, enqueue, change,
    retry: (message?: string, mode: 'plan' | 'auto' = 'plan') => pending ? enqueue(pending.message, pending.mode, true)
      : message?.trim() ? enqueue(message, mode, true) : recover() };
}
