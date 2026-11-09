import { apiClient, currentApiContext } from './http';
import { useAppStore } from '@/stores/app';
import { hasConfirmedEmptyRelease } from './releases';

export type AssistantTarget = 'function' | 'object' | 'relation' | 'action' | 'metric' | 'dimension' | 'dictionary' | 'knowledge' | 'event' | 'rule';
export interface AssistantEdit { targetId: string; lockVersion: number; version: string; baseDigest?: string }
export interface AssistantEditBase extends AssistantEdit { target: AssistantTarget; name: string; base: Record<string, unknown> }
export type AssistantIntent = 'continue' | 'explain' | 'revise_draft' | 'edit_selected' | 'new_module';
export interface AssistantDraft { target: AssistantTarget | 'auto'; message: string; draft: Record<string, unknown>; warnings: string[]; edit?: AssistantEdit; intent?: AssistantIntent; fields?: string[]; dropFields?: string[]; editBase?: AssistantEditBase }
export interface AssistantContext { current?: { target: AssistantTarget; draft: Record<string, unknown>; edit?: AssistantEdit }; selected?: AssistantCurrentDefinition; pageTarget?: AssistantTarget }
export interface AssistantPrefill { target: AssistantTarget; draft: Record<string, unknown>; ontologyId: string; version: string; identity: string; edit?: AssistantEdit }

const api = apiClient('static');
export const generateAssistantDraft = (target: AssistantTarget | 'auto', prompt: string, history: { role: 'user' | 'assistant'; content: string }[], edit?: AssistantEdit, context?: AssistantContext) =>
  api.post<AssistantDraft>('/assistant:generate', { target, prompt, history, ...(edit ? { edit } : {}), ...(context ? { context } : {}) });
export const getAssistantEditBase = (target: AssistantTarget, targetId: string) => api.post<AssistantEditBase>('/assistant:edit-base', { target, targetId });
export const applyAssistantEdit = (target: AssistantTarget, edit: AssistantEdit, patch: Record<string, unknown>) => api.post<{ ver: string; targetId?: string }>('/assistant:apply', { target, edit, patch });

export interface AssistantCurrentDefinition { target: AssistantTarget; targetId: string; blocked: boolean }
export function assistantCurrentDefinition(): AssistantCurrentDefinition | undefined {
  const detail: { value?: AssistantCurrentDefinition } = {};
  window.dispatchEvent(new CustomEvent('assistant-current-definition', { detail }));
  return detail.value;
}

const PREFILL_KEY = 'ontology:assistant-prefill';
export function assistantVersionReady() {
  const app = useAppStore();
  return !app.workspaceLoading && !app.workspaceError && !!app.ontologyVersion && (app.ontologyVersion !== '—' || hasConfirmedEmptyRelease());
}
export function clearAssistantPrefill(expected?: Pick<AssistantPrefill, 'target' | 'ontologyId' | 'identity'>) {
  if (expected) {
    try {
      const value = JSON.parse(sessionStorage.getItem(PREFILL_KEY) ?? 'null') as AssistantPrefill | null;
      if (!value || value.target !== expected.target || value.ontologyId !== expected.ontologyId || value.identity !== expected.identity) return;
    } catch { return; }
  }
  sessionStorage.removeItem(PREFILL_KEY);
}
export function putAssistantPrefill(value: AssistantPrefill) {
  const content = JSON.stringify(value);
  if (/(?:api[_ -]?key|bearer\s+|password|密码|密钥|rg_(?:live|test)_[\w-]+|sk-[\w-]{8,})/i.test(content)) throw new Error('建议含凭据标记，不能保存到对话或表单缓存；请在原表单中核对。');
  sessionStorage.setItem(PREFILL_KEY, content);
}
export function isAssistantPrefillCurrent(value: AssistantPrefill) {
  const app = useAppStore(), context = currentApiContext();
  return value.ontologyId === context.ontologyId && value.version === app.ontologyVersion && assistantVersionReady() && value.identity === (context.demoAs || app.persona) && !context.ver && !context.previewAs;
}
export function consumeAssistantPrefill(target: AssistantTarget, ontologyId: string): AssistantPrefill | null {
  const raw = sessionStorage.getItem(PREFILL_KEY);
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as AssistantPrefill;
    if (value.ontologyId !== ontologyId || !isAssistantPrefillCurrent(value)) { clearAssistantPrefill(); return null; }
    if (value.target !== target) return null;
    clearAssistantPrefill();
    return value;
  } catch { clearAssistantPrefill(); return null; }
}
