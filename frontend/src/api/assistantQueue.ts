import { apiClient, currentApiContext } from './http';

export interface AgentTraceStepInput {
  label: string;
  value: string;
}

export interface AgentTraceStepTool {
  name: string;
  displayName?: string;
  inputs?: AgentTraceStepInput[];
  rawArguments?: Record<string, unknown>;
}

export interface AgentTraceStepObservation {
  rowCount?: number;
  matchedItems?: string[];
  warnings?: string[];
  error?: string;
  samplePreview?: Record<string, unknown>[];
}

export interface AgentTraceStepSteerable {
  hint?: string;
  targetRef?: Record<string, unknown>;
}

export interface AgentTraceStep {
  id: string;
  index?: number;
  kind: string;
  title: string;
  status: string;
  summary?: string;
  detail?: string;
  reasoning?: string;
  inputs?: Record<string, unknown> | AgentTraceStepInput[];
  tool?: AgentTraceStepTool;
  observation?: AgentTraceStepObservation;
  steerable?: AgentTraceStepSteerable;
  durationMs?: number;
  modelCall?: boolean;
  modelDurationMs?: number;
  traceStartedAt?: string;
  startedAt?: string;
  correctable?: boolean;
}

export interface AgentTracePayload {
  schemaVersion: number;
  stepCount?: number;
  channel?: 'qa' | 'goal' | 'build' | string;
  status?: 'running' | 'completed' | 'failed' | 'stopped' | string;
  summary: string;
  totalDurationMs?: number;
  modelDurationMs?: number;
  steps: AgentTraceStep[];
}

export interface CorrectionContext {
  stepId: string;
  stepTitle: string;
  originalSummary: string;
  userFeedback: string;
  turnId?: string;
  sourceTurnId?: string;
  stepSummary?: string;
  originalInputs?: string;
}

export interface AnswerDeltaEvent {
  messageId: string;
  conversationId?: string;
  text?: string;
  delta?: string;
  reset?: boolean;
  seq?: number;
}

export interface ReasoningDeltaEvent {
  messageId: string;
  conversationId?: string;
  text?: string;
  delta?: string;
  stepId?: string | null;
  reset?: boolean;
  seq?: number;
}

export interface TraceStepEvent {
  messageId: string;
  conversationId?: string;
  step: AgentTraceStep;
}

export interface BuildJobProgressEvent {
  conversationId?: string;
  jobId?: string;
  stage?: string;
  status?: string;
  state?: string;
  summary?: string;
  completed?: number;
  completedSteps?: number;
  total?: number;
  totalSteps?: number;
  [key: string]: unknown;
}

export interface AssistantQueueSnapshot {
  items: QueuedMessage[];
  nextBefore: number | null;
}

export interface AssistantQueueStreamHandlers {
  onSnapshot: (payload: AssistantQueueSnapshot) => void | Promise<void>;
  onAnswerDelta?: (payload: AnswerDeltaEvent) => void;
  onReasoningDelta?: (payload: ReasoningDeltaEvent) => void;
  onTraceStep?: (payload: TraceStepEvent) => void;
  onBuildJobProgress?: (payload: BuildJobProgressEvent) => void;
}

export interface QueuedMessage {
  startedAt?: string | null;
  thinkingEnabled?: boolean;
  id: string; sequence: number; channel: 'qa' | 'build'; conversationId: string; message: string; mode: 'plan' | 'auto';
  state: 'queued' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled'; version: number;
  editable: boolean; error?: string | null; result: { taskId?: string; planId?: string; turnId?: string };
  progress?: { id: number; kind: string; label: string; detail?: AgentTraceStep }[];
  progressHasMore?: boolean;
  previewText?: string;
}

export interface QueueInput {
  channel: 'qa' | 'build';
  conversationId?: string;
  taskId?: string;
  message: string;
  mode: 'plan' | 'auto';
  thinkingEnabled?: boolean;
  requestId: string;
  correctionContext?: CorrectionContext;
}

const api = apiClient('qa');
const options = () => ({ headers: { 'X-Ontology-Id': currentApiContext().ontologyId || '', 'X-Data-Purpose': currentApiContext().dataPurpose || '' }, readonlyParams: false });
export const enqueueAssistant = (body: QueueInput) => api.post<QueuedMessage>('/assistant-queue', body, options());
export const listAssistantQueue = (channel: string, conversationId: string, before = 0) => api.get<AssistantQueueSnapshot>('/assistant-queue', { ...options(), query: { channel, conversationId, before } });
export const recoverAssistantMessage = (nonce: string) => api.get<{ found: boolean; item?: QueuedMessage }>(`/assistant-queue/requests/${encodeURIComponent(nonce)}`, options());
export const changeQueuedMessage = (item: QueuedMessage, operation: 'edit' | 'cancel' | 'retry', message?: string) => api.patch<QueuedMessage>(`/assistant-queue/${encodeURIComponent(item.id)}`, { version: item.version, operation, message }, options());
export const assistantProgress = (id: string, after = 0) => api.get<{ items: { id: number; kind: string; label: string }[]; nextAfter: number | null }>(`/assistant-queue/messages/${encodeURIComponent(id)}/progress`, { ...options(), query: { after } });

export async function streamAssistantQueue(
  channel: 'qa' | 'build',
  conversationId: string,
  handlersOrOnSnapshot: AssistantQueueStreamHandlers | ((payload: AssistantQueueSnapshot) => void | Promise<void>),
  signal: AbortSignal,
): Promise<void> {
  const handlers: AssistantQueueStreamHandlers = typeof handlersOrOnSnapshot === 'function'
    ? { onSnapshot: handlersOrOnSnapshot }
    : handlersOrOnSnapshot;
  const ctx = currentApiContext();
  if (!ctx.ontologyId || ctx.ver || ctx.previewAs) return;
  const headers: Record<string, string> = {
    Accept: 'text/event-stream',
    'X-Ontology-Id': ctx.ontologyId,
  };
  if (ctx.dataPurpose) headers['X-Data-Purpose'] = ctx.dataPurpose;
  const params = new URLSearchParams({ channel, conversationId });
  const response = await fetch(`/api/qa/v1/assistant-queue/stream?${params.toString()}`, {
    method: 'GET',
    credentials: 'include',
    headers,
    signal,
  });
  if (!response.ok || !response.body) throw new Error(`SSE HTTP ${response.status}`);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
      let boundary = buffer.indexOf('\n\n');
      while (boundary !== -1) {
        const rawEvent = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf('\n\n');
        if (!rawEvent || rawEvent.startsWith(':')) continue;
        let eventName = 'message';
        const dataLines: string[] = [];
        for (const line of rawEvent.split('\n')) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (!dataLines.length) continue;
        let parsed: unknown;
        try {
          parsed = JSON.parse(dataLines.join('\n'));
        } catch {
          continue;
        }
        if (eventName === 'snapshot') {
          await handlers.onSnapshot(parsed as AssistantQueueSnapshot);
        } else if (eventName === 'answer_delta') {
          handlers.onAnswerDelta?.(parsed as AnswerDeltaEvent);
        } else if (eventName === 'reasoning_delta') {
          handlers.onReasoningDelta?.(parsed as ReasoningDeltaEvent);
        } else if (eventName === 'trace_step') {
          handlers.onTraceStep?.(parsed as TraceStepEvent);
        } else if (eventName === 'build_job_progress') {
          handlers.onBuildJobProgress?.(parsed as BuildJobProgressEvent);
        }
      }
    }
  } finally {
    try { await reader.cancel(); } catch { /* ignore */ }
  }
}
