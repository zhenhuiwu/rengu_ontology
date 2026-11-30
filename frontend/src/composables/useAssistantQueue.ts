import { computed, onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue';
import { currentApiContext, isApiError } from '@/api/http';
import { useAuthStore } from '@/stores/auth';
import * as api from '@/api/assistantQueue';

export function useAssistantQueue(
  channel: 'qa' | 'build',
  conversation: Ref<string>,
  enabled: Ref<boolean>,
  accepted: (item: api.QueuedMessage) => void | Promise<void>,
  changed: () => void | Promise<void>,
  selectedTask?: Readonly<Ref<string | undefined>>,
  thinkingEnabled?: Readonly<Ref<boolean>>,
) {
  const auth = useAuthStore();
  const items = ref<api.QueuedMessage[]>([]);
  const error = shallowRef('');
  const submitting = shallowRef(false);
  const uncertain = shallowRef('');
  const localMessage = ref<{ id: string; message: string; conversationId: string } | null>(null);
  const nextBefore = shallowRef<number | null>(null);

  // 4-track real-time SSE reactive maps keyed by messageId (or `task:${taskId}`)
  const liveReasoning = ref<Record<string, string>>({});
  const liveAnswer = ref<Record<string, string>>({});
  const liveTraceSteps = ref<Record<string, api.AgentTraceStep[]>>({});
  const liveBuildJob = ref<api.BuildJobProgressEvent | null>(null);
  const locallyStoppedIds = ref<Set<string>>(new Set());
  const cancellingIds = new Set<string>();

  type LiveAnswerPayload = Partial<api.AnswerDeltaEvent> & { taskId?: string };
  type LiveReasoningPayload = Partial<api.ReasoningDeltaEvent> & { taskId?: string };
  type LiveTraceStepPayload = Partial<api.TraceStepEvent> & { taskId?: string };

  const scope = computed(() => JSON.stringify([currentApiContext(), auth.user?.code]));
  const key = () => `assistant-queue:${channel}:${scope.value}`;
  let epoch = 0, request = 0, alive = true, signature = '', timer: ReturnType<typeof setTimeout> | undefined;
  let streamAbort: AbortController | undefined;
  let streamConnected = false;
  let streamUpdates = 0;
  let historyLoaded = false;

  const active = computed(() => items.value.some(item => ['queued', 'running', 'waiting'].includes(item.state)));

  function clearLiveMaps() {
    liveReasoning.value = {};
    liveAnswer.value = {};
    liveTraceSteps.value = {};
    liveBuildJob.value = null;
  }

  function pruneLiveMaps(snapshotItems: api.QueuedMessage[]) {
    const keepIds = new Set(
      snapshotItems
        .filter(item => ['queued', 'running', 'waiting'].includes(item.state) && !locallyStoppedIds.value.has(item.id))
        .map(item => item.id),
    );
    if (localMessage.value?.id) keepIds.add(localMessage.value.id);

    const pruneRecord = <T>(record: Record<string, T>): Record<string, T> | null => {
      let removed = false;
      const next: Record<string, T> = {};
      for (const [id, val] of Object.entries(record)) {
        if (keepIds.has(id) || id.startsWith('task:')) next[id] = val;
        else removed = true;
      }
      return removed ? next : null;
    };

    const nextAns = pruneRecord(liveAnswer.value);
    if (nextAns) liveAnswer.value = nextAns;
    const nextReason = pruneRecord(liveReasoning.value);
    if (nextReason) liveReasoning.value = nextReason;
    const nextSteps = pruneRecord(liveTraceSteps.value);
    if (nextSteps) liveTraceSteps.value = nextSteps;
  }

  function stopStream() {
    streamConnected = false;
    if (streamAbort) { streamAbort.abort(); streamAbort = undefined; }
  }

  function resolveLiveKeys(payload?: { messageId?: string; taskId?: string; conversationId?: string }): string[] {
    const msgId = typeof payload?.messageId === 'string' ? payload.messageId.trim() : '';
    const taskId = typeof payload?.taskId === 'string' ? payload.taskId.trim() : '';
    if (payload?.conversationId && conversation.value && payload.conversationId !== conversation.value) return [];
    if (msgId && locallyStoppedIds.value.has(msgId)) return [];
    if (taskId) return [`task:${taskId}`];
    return msgId ? [msgId] : [];
  }

  async function applySnapshot(result: api.AssistantQueueSnapshot, more = false) {
    if (locallyStoppedIds.value.size) {
      let changedStops = false;
      const nextStops = new Set(locallyStoppedIds.value);
      for (const item of result.items) {
        if (nextStops.has(item.id) && ['completed', 'failed', 'cancelled'].includes(item.state)) {
          nextStops.delete(item.id);
          changedStops = true;
        }
      }
      if (changedStops) locallyStoppedIds.value = nextStops;
    }

    const projected = result.items.map(item =>
      locallyStoppedIds.value.has(item.id) && ['queued', 'running', 'waiting'].includes(item.state)
        ? { ...item, state: 'cancelled' as const }
        : item,
    );
    const retained = more ? items.value : historyLoaded ? items.value.filter(item => ['completed', 'cancelled'].includes(item.state)) : [];
    items.value = [...new Map([...retained, ...projected].map(item => [item.id, item])).values()].sort((a, b) => a.sequence - b.sequence);
    if (localMessage.value && result.items.some(item => item.id === localMessage.value?.id)) localMessage.value = null;
    if (more || !historyLoaded) nextBefore.value = result.nextBefore;
    if (more) historyLoaded = true;

    // Seed liveAnswer from DB fallback previewText on page reload mid-stream when SSE buffer is empty.
    for (const item of projected) {
      if (item.state === 'running' && item.previewText && !liveAnswer.value[item.id] && !locallyStoppedIds.value.has(item.id)) {
        liveAnswer.value = { ...liveAnswer.value, [item.id]: item.previewText };
      }
    }

    // Live QA & Build progress is rendered from items + 4-track SSE streams.
    // Only reload the full conversation when a message enters settled/waiting/failed/completed state
    // or changes result.planId / result.taskId / result.turnId (eliminates BA-2 refetch thrash).
    const relevant = result.items.filter(item => item.state !== 'queued' && item.state !== 'running');
    const updated = JSON.stringify(relevant.map(item => [
      item.id,
      item.version,
      item.state,
      item.result?.taskId ?? null,
      item.result?.planId ?? null,
      item.result?.turnId ?? null,
    ]));
    const firstSettled = !signature && result.items.some(item => ['completed', 'waiting', 'failed'].includes(item.state));
    const reload = (signature && signature !== updated) || firstSettled;
    signature = updated;
    if (reload) await changed();
    pruneLiveMaps(items.value);
    if (!uncertain.value) error.value = '';
  }

  function handleAnswerDelta(payload: LiveAnswerPayload) {
    const targetKeys = resolveLiveKeys(payload);
    if (!targetKeys.length) return;
    let nextMap: Record<string, string> | null = null;
    for (const msgId of targetKeys) {
      const prev = (nextMap ?? liveAnswer.value)[msgId] ?? '';
      let next = prev;
      if (typeof payload.delta === 'string' && typeof payload.text === 'string') {
        next = payload.text;
      } else if (typeof payload.delta === 'string') {
        next = payload.reset ? payload.delta : prev + payload.delta;
      } else if (typeof payload.text === 'string') {
        if (payload.reset) next = payload.text;
        else if (typeof payload.seq === 'number') next = prev + payload.text;
        else if (prev && payload.text.startsWith(prev)) next = payload.text;
        else next = prev + payload.text;
      }
      if (next !== prev) {
        if (!nextMap) nextMap = { ...liveAnswer.value };
        nextMap[msgId] = next;
      }
    }
    if (nextMap) liveAnswer.value = nextMap;
  }

  function handleReasoningDelta(payload: LiveReasoningPayload) {
    const targetKeys = resolveLiveKeys(payload);
    if (!targetKeys.length) return;
    const chunk = typeof payload.delta === 'string' ? payload.delta : typeof payload.text === 'string' ? payload.text : '';
    if (!chunk && !payload.reset) return;
    let nextReasoningMap: Record<string, string> | null = null;
    let nextStepsMap: Record<string, api.AgentTraceStep[]> | null = null;
    for (const msgId of targetKeys) {
      const prev = (nextReasoningMap ?? liveReasoning.value)[msgId] ?? '';
      const next = payload.reset ? chunk : prev + chunk;
      if (next !== prev) {
        if (!nextReasoningMap) nextReasoningMap = { ...liveReasoning.value };
        nextReasoningMap[msgId] = next;
      }
      if (payload.stepId) {
        const currentStepMap: Record<string, api.AgentTraceStep[]> = nextStepsMap ?? liveTraceSteps.value;
        const steps: api.AgentTraceStep[] | undefined = currentStepMap[msgId];
        if (steps?.length) {
          const idx = steps.findIndex(step => step.id === payload.stepId);
          if (idx >= 0) {
            const existing = steps[idx];
            const updatedSteps = steps.slice();
            updatedSteps[idx] = {
              ...existing,
              reasoning: payload.reset ? chunk : `${existing.reasoning ?? ''}${chunk}`,
            };
            if (!nextStepsMap) nextStepsMap = { ...liveTraceSteps.value };
            nextStepsMap[msgId] = updatedSteps;
          }
        }
      }
    }
    if (nextReasoningMap) liveReasoning.value = nextReasoningMap;
    if (nextStepsMap) liveTraceSteps.value = nextStepsMap;
  }

  function handleTraceStep(payload: LiveTraceStepPayload) {
    const targetKeys = resolveLiveKeys(payload);
    const step = payload?.step;
    if (!targetKeys.length || !step?.id) return;
    const nextStepsMap: Record<string, api.AgentTraceStep[]> = { ...liveTraceSteps.value };
    for (const msgId of targetKeys) {
      let currentSteps = nextStepsMap[msgId] ?? [];
      // Each goal operation opens its own trace and starts numbering from step-1.
      const previousStart = currentSteps[0]?.traceStartedAt;
      if (msgId.startsWith('task:') && previousStart && step.traceStartedAt && previousStart !== step.traceStartedAt) {
        if (Date.parse(step.traceStartedAt) < Date.parse(previousStart)) continue;
        currentSteps = [];
        delete liveReasoning.value[msgId];
      }
      const idx = currentSteps.findIndex(item => item.id === step.id);
      const nextSteps = currentSteps.slice();
      if (idx >= 0) {
        const existing = nextSteps[idx];
        nextSteps[idx] = {
          ...existing,
          ...step,
          reasoning: step.reasoning ?? existing.reasoning,
        };
      } else {
        nextSteps.push(step);
      }
      nextStepsMap[msgId] = nextSteps;
    }
    liveTraceSteps.value = nextStepsMap;
  }

  function handleBuildJobProgress(payload: api.BuildJobProgressEvent) {
    if (!payload) return;
    liveBuildJob.value = { ...payload };
  }

  function connectStream() {
    stopStream();
    const id = conversation.value, current = epoch;
    if (!alive || !enabled.value || !id) return;
    const controller = new AbortController();
    streamAbort = controller;
    streamConnected = true;
    const isCurrent = () => alive && current === epoch && id === conversation.value && !controller.signal.aborted;
    void api.streamAssistantQueue(
      channel,
      id,
      {
        onSnapshot: async (payload) => {
          if (!isCurrent()) return;
          streamUpdates++;
          await applySnapshot(payload, false);
        },
        onAnswerDelta: (payload) => {
          if (!isCurrent()) return;
          handleAnswerDelta(payload);
        },
        onReasoningDelta: (payload) => {
          if (!isCurrent()) return;
          handleReasoningDelta(payload);
        },
        onTraceStep: (payload) => {
          if (!isCurrent()) return;
          handleTraceStep(payload);
        },
        onBuildJobProgress: (payload) => {
          if (!isCurrent()) return;
          handleBuildJobProgress(payload);
        },
      },
      controller.signal,
    ).catch(() => {
      if (streamAbort === controller) streamConnected = false;
    }).finally(() => {
      if (streamAbort === controller) streamConnected = false;
    });
  }

  let pendingThinking: boolean | undefined;
  function remember(nonce: string, thinking?: boolean) {
    if (nonce) sessionStorage.setItem(key(), thinking === undefined ? nonce : JSON.stringify({ nonce, thinking }));
    else sessionStorage.removeItem(key());
    pendingThinking = thinking;
    uncertain.value = nonce;
  }

  async function recover() {
    if (!uncertain.value || !enabled.value || submitting.value) return;
    const current = epoch, nonce = uncertain.value;
    try {
      const result = await api.recoverAssistantMessage(nonce);
      if (!alive || current !== epoch || nonce !== uncertain.value) return;
      if (result.found && result.item) {
        remember(''); error.value = '';
        if (!conversation.value || conversation.value === result.item.conversationId) {
          localMessage.value = { id: result.item.id, conversationId: result.item.conversationId, message: result.item.message };
          await accepted(result.item);
        } else {
          error.value = '原消息已接收，可从原会话查看处理进展。';
        }
      } else {
        error.value = '原消息尚未查到接收记录，可用原编号重试。';
      }
    } catch (cause) {
      if (current === epoch) error.value = cause instanceof Error ? cause.message : '暂时无法查询原排队消息';
    }
  }

  async function refresh(more = false) {
    clearTimeout(timer);
    const current = epoch, serial = ++request, id = conversation.value;
    try {
      if (uncertain.value) await recover();
      if (!enabled.value || !id) return;
      if (!streamConnected) connectStream();
      const beforeUpdates = streamUpdates;
      const result = await api.listAssistantQueue(channel, id, more ? nextBefore.value || 0 : 0);
      if (!alive || current !== epoch || serial !== request || id !== conversation.value) return;
      if (!more && beforeUpdates !== streamUpdates) return;
      await applySnapshot(result, more);
    } catch (cause) {
      if (current === epoch && id === conversation.value) {
        if (isApiError(cause) && [401, 403, 404].includes(cause.status)) items.value = [];
        error.value = cause instanceof Error ? cause.message : '暂时无法读取消息队列';
      }
    } finally {
      if (alive && current === epoch && enabled.value) {
        const delay = streamConnected ? (active.value ? 5000 : 14000) : (active.value || uncertain.value ? 1200 : 5000);
        timer = setTimeout(() => void refresh(), delay);
      }
    }
  }

  let pending: api.QueueInput | undefined;
  async function enqueue(
    message: string,
    mode: 'plan' | 'auto' = 'plan',
    retry = false,
    correctionContext?: api.CorrectionContext,
  ) {
    if (!enabled.value || submitting.value || !message.trim() || uncertain.value && !retry) return;
    const current = epoch;
    const body: api.QueueInput = retry && pending
      ? pending
      : {
          channel,
          conversationId: conversation.value || undefined,
          ...(channel === 'qa' && conversation.value && selectedTask?.value ? { taskId: selectedTask.value } : {}),
          message: message.trim(),
          mode,
          thinkingEnabled: retry ? pendingThinking : thinkingEnabled?.value,
          requestId: retry && uncertain.value ? uncertain.value : crypto.randomUUID(),
          ...(correctionContext ? { correctionContext } : {}),
        };
    submitting.value = true;
    localMessage.value = { id: body.requestId, conversationId: body.conversationId || '', message: body.message };
    try {
      pending = body; remember(body.requestId, body.thinkingEnabled);
      const item = await api.enqueueAssistant(body);
      if (!alive || current !== epoch) return;
      remember(''); pending = undefined; error.value = '';
      if ((body.conversationId || '') === conversation.value) {
        localMessage.value = { id: item.id, conversationId: item.conversationId, message: item.message };
        items.value = [...new Map([...items.value, item].map(entry => [entry.id, entry])).values()].sort((a, b) => a.sequence - b.sequence);
        await accepted(item);
      }
      await refresh();
      return item;
    } catch (cause) {
      if (current === epoch) {
        if (isApiError(cause) && [400, 401, 403, 404, 422].includes(cause.status)) { remember(''); pending = undefined; localMessage.value = null; }
        error.value = cause instanceof Error ? cause.message : '接收结果尚未确认，请核对原消息';
      }
    } finally {
      if (current === epoch) submitting.value = false;
    }
  }

  function markLocallyCancelled(itemId: string) {
    const nextStops = new Set(locallyStoppedIds.value);
    nextStops.add(itemId);
    locallyStoppedIds.value = nextStops;
    items.value = items.value.map(entry =>
      entry.id === itemId && ['queued', 'running', 'waiting'].includes(entry.state)
        ? { ...entry, state: 'cancelled' }
        : entry,
    );
    if (localMessage.value?.id === itemId) localMessage.value = null;
    pruneLiveMaps(items.value);
  }

  function unmarkLocallyCancelled(itemId: string) {
    if (!locallyStoppedIds.value.has(itemId)) return;
    const nextStops = new Set(locallyStoppedIds.value);
    nextStops.delete(itemId);
    locallyStoppedIds.value = nextStops;
  }

  async function cancel(item?: api.QueuedMessage | null): Promise<boolean> {
    const target =
      item ??
      items.value.find(
        entry => (!conversation.value || entry.conversationId === conversation.value) && ['running', 'waiting', 'queued'].includes(entry.state),
      ) ??
      null;
    if (!target) {
      if (localMessage.value) {
        localMessage.value = null;
        clearLiveMaps();
        return true;
      }
      return false;
    }
    const current = epoch;
    const targetId = target.id;
    if (cancellingIds.has(targetId)) return true;
    cancellingIds.add(targetId);
    error.value = '';
    // Optimistically signal stop in UI for waiting/running/queued items
    markLocallyCancelled(targetId);
    try {
      await api.changeQueuedMessage(target, 'cancel');
      if (current === epoch) await refresh();
      return true;
    } catch (cause) {
      if (current !== epoch) return false;
      if (isApiError(cause) && cause.status === 409) {
        // Retry once with fresh lock_version when worker bumped version concurrently
        if (cause.code === 'VERSION_CONFLICT' && conversation.value) {
          try {
            const freshSnap = await api.listAssistantQueue(channel, conversation.value, 0);
            if (current !== epoch) return false;
            const fresh = freshSnap.items.find(entry => entry.id === targetId);
            if (fresh && ['queued', 'running', 'waiting'].includes(fresh.state)) {
              await api.changeQueuedMessage(fresh, 'cancel');
            }
            error.value = '';
            await refresh();
            return true;
          } catch (retryCause) {
            if (current !== epoch) return false;
            if (isApiError(retryCause) && retryCause.status === 409) {
              error.value = '';
              await refresh();
              return true;
            }
            unmarkLocallyCancelled(targetId);
            error.value = retryCause instanceof Error ? retryCause.message : '队列状态已变化，请刷新';
            await refresh();
            return false;
          }
        }
        // Gracefully swallow 409 (e.g. ASSISTANT_QUEUE_STARTED / already settled) without raw 409 toast
        error.value = '';
        await refresh();
        return true;
      }
      unmarkLocallyCancelled(targetId);
      error.value = cause instanceof Error ? cause.message : '队列状态已变化，请刷新';
      await refresh();
      return false;
    } finally {
      cancellingIds.delete(targetId);
    }
  }

  async function change(item: api.QueuedMessage, operation: 'edit' | 'cancel' | 'retry', message?: string) {
    if (operation === 'cancel') {
      await cancel(item);
      return;
    }
    const current = epoch;
    try {
      await api.changeQueuedMessage(item, operation, message);
      if (current === epoch) await refresh();
    } catch (cause) {
      if (current === epoch) error.value = cause instanceof Error ? cause.message : '队列状态已变化，请刷新';
    }
  }

  watch(scope, () => {
    epoch++; request++; signature = ''; historyLoaded = false; pending = undefined; localMessage.value = null; items.value = []; submitting.value = false;
    locallyStoppedIds.value = new Set();
    cancellingIds.clear();
    clearLiveMaps();
    clearTimeout(timer); stopStream();
    pendingThinking = undefined;
    try {
      const saved = sessionStorage.getItem(key()) || '';
      if (saved.startsWith('{')) {
        const receipt = JSON.parse(saved);
        uncertain.value = receipt.nonce;
        pendingThinking = receipt.thinking;
      } else {
        uncertain.value = saved;
      }
    } catch { uncertain.value = ''; }
    connectStream();
    void refresh();
  }, { immediate: true, flush: 'sync' });

  watch([conversation, enabled], ([nextConversation, isEnabled]) => {
    request++; signature = ''; historyLoaded = false;
    items.value = isEnabled && nextConversation ? items.value.filter(entry => entry.conversationId === nextConversation) : [];
    if (!isEnabled || (localMessage.value && localMessage.value.conversationId !== nextConversation)) localMessage.value = null;
    locallyStoppedIds.value = new Set();
    cancellingIds.clear();
    clearLiveMaps();
    connectStream(); void refresh();
  });

  onBeforeUnmount(() => { alive = false; epoch++; clearTimeout(timer); stopStream(); });

  return {
    items,
    localMessage,
    active,
    error,
    submitting,
    uncertain,
    nextBefore,
    liveReasoning,
    liveAnswer,
    liveTraceSteps,
    liveBuildJob,
    refresh,
    recover,
    enqueue,
    cancel,
    change,
    retry: (message?: string, mode: 'plan' | 'auto' = 'plan') => pending
      ? enqueue(pending.message, pending.mode, true, pending.correctionContext)
      : message?.trim() ? enqueue(message, mode, true) : recover(),
  };
}
