import { ref, shallowRef, watch } from 'vue';
import { publicApi, PublicApiError, type PublicConfig, type PublicSession, type PublicTurn } from './api';

const POINTER_KEY = 'rengu-agent:public-session';
const publicId = (id: unknown): id is string => typeof id === 'string' && /^P_[A-Za-z0-9_-]{43}$/.test(id);
export const validOntology = (id: unknown): id is string => typeof id === 'string' && /^[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id));

/** Each mounted public app owns its state; no platform store, cached identity, or mock fallback. */
export function createAgentChat(api = publicApi, storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>) {
  const config = shallowRef<PublicConfig | null>(null);
  const ontologyId = ref(''), sessionId = ref(''), turns = ref<PublicTurn[]>([]);
  const draft = ref(''), pendingQuestion = ref(''), loading = ref(false), sending = ref(false), error = ref('');
  const needsSync = ref(false);
  let epoch = 0, controller = new AbortController();
  let draftVersion = 0;
  let pendingSync: { question: string; seen: Set<string>; restoredVersion: number | null; error: string } | undefined;
  watch(draft, () => { draftVersion++; }, { flush: 'sync' });
  function invalidate() { epoch++; controller.abort(); controller = new AbortController(); return epoch; }
  const pointerKey = (id: string) => `${POINTER_KEY}:${id}`;
  function forget(id = ontologyId.value) {
    try {
      if (id) storage?.removeItem(pointerKey(id));
      const legacy = JSON.parse(storage?.getItem(POINTER_KEY) ?? 'null');
      if (legacy?.ontologyId === id) storage?.removeItem(POINTER_KEY);
    } catch { /* Storage may be unavailable. */ }
  }
  function remember(id: string) {
    try { storage?.setItem(pointerKey(ontologyId.value), JSON.stringify({ ontologyId: ontologyId.value, sessionId: id })); } catch { /* Refresh recovery is optional. */ }
  }
  function savedId(id: string) {
    try {
      const saved = JSON.parse(storage?.getItem(pointerKey(id)) ?? 'null');
      if (saved?.ontologyId === id && publicId(saved.sessionId)) return saved.sessionId as string;
      const legacy = JSON.parse(storage?.getItem(POINTER_KEY) ?? 'null');
      if (legacy?.ontologyId !== id || !publicId(legacy.sessionId)) return '';
      try {
        storage?.setItem(pointerKey(id), JSON.stringify(legacy));
        storage?.removeItem(POINTER_KEY);
      } catch { /* A readable legacy pointer still supports this restoration. */ }
      return legacy.sessionId as string;
    } catch { return ''; }
  }
  function acceptSession(session: PublicSession, expected: string) {
    if (String(session.ontologyId) !== expected || !publicId(session.id) || !Array.isArray(session.turns)) throw new Error('会话范围不匹配，请新建会话');
    sessionId.value = session.id; turns.value = session.turns; remember(session.id);
  }
  async function load(raw: unknown) {
    const ticket = invalidate();
    config.value = null; ontologyId.value = ''; sessionId.value = ''; turns.value = [];
    draft.value = ''; pendingQuestion.value = ''; sending.value = false; needsSync.value = false; pendingSync = undefined; error.value = ''; loading.value = true;
    if (raw !== undefined && !validOntology(raw)) { error.value = '本体编号无效，请重新选择本体'; loading.value = false; return; }
    const id = typeof raw === 'string' ? raw : '';
    try {
      const result = await api.config(id, controller.signal);
      if (ticket !== epoch) return;
      if (id && (!result.selected || String(result.selected.id) !== id)) throw new Error('此本体尚未开放，请选择其他本体');
      config.value = result; ontologyId.value = id;
      const saved = id ? savedId(id) : '';
      if (saved) {
        try {
          const session = await api.session(id, saved, controller.signal, true);
          if (ticket === epoch) acceptSession(session, id);
        } catch (e) {
          if (ticket !== epoch) return;
          // A missing session cannot be restored. Temporary failures keep the only pointer.
          if (!(e instanceof PublicApiError && e.status === 404)) throw e;
          forget(id);
          error.value = '上次会话已失效，可直接开始新会话';
        }
      }
    } catch (e) {
      if (ticket === epoch) { config.value = null; ontologyId.value = ''; error.value = e instanceof Error ? e.message : '暂时无法连接问数服务'; }
    }
    finally { if (ticket === epoch) loading.value = false; }
  }
  function newSession() {
    invalidate(); forget(); sessionId.value = ''; turns.value = []; draft.value = ''; pendingQuestion.value = '';
    sending.value = false; loading.value = false; needsSync.value = false; pendingSync = undefined; error.value = '';
  }
  async function syncSession() {
    if (!sessionId.value || loading.value) return;
    const ticket = epoch, id = ontologyId.value, sid = sessionId.value;
    const valid = () => ticket === epoch && id === ontologyId.value && sid === sessionId.value;
    loading.value = true;
    try {
      const session = await api.session(id, sid, controller.signal, true);
      if (!valid()) return;
      acceptSession(session, id);
      const pending = pendingSync;
      const saved = pending && session.turns.some(t => !pending.seen.has(t.id) && t.question === pending.question);
      if (saved && pending?.restoredVersion === draftVersion && draft.value === pending.question) draft.value = '';
      needsSync.value = false; pendingSync = undefined;
      error.value = saved ? '' : `会话已同步，未确认原问题已保存${pending ? `（${pending.error}）` : ''}；请核对历史后再发送。`;
    } catch (e) {
      if (valid()) error.value = `会话同步失败：${e instanceof Error ? e.message : '连接中断'}。请同步会话后继续提问。`;
    } finally { if (valid()) loading.value = false; }
  }
  async function send(text = draft.value) {
    const question = text.trim();
    if (!question || sending.value || loading.value || needsSync.value || !ontologyId.value || !config.value?.selected) return;
    if (question.length > 500) { draft.value = question; error.value = '问题最多支持 500 个字符，请精简后发送'; return; }
    const ticket = epoch, id = ontologyId.value;
    let submitted = false;
    let seen = new Set<string>();
    sending.value = true; pendingQuestion.value = question; error.value = ''; draft.value = '';
    try {
      if (!sessionId.value) {
        const session = await api.create(id, controller.signal);
        if (ticket !== epoch) return;
        acceptSession(session, id);
      }
      seen = new Set(turns.value.map(t => t.id));
      const expectedHead = turns.value[turns.value.length - 1]?.id ?? null;
      submitted = true;
      const result = await api.ask(id, sessionId.value, question, controller.signal, expectedHead);
      if (ticket !== epoch) return;
      turns.value = [...turns.value, result.turn];
    } catch (e) {
      if (ticket === epoch) {
        const restore = !draft.value;
        if (restore) draft.value = question;
        error.value = e instanceof Error ? e.message : '提问失败，请稍后重试';
        if (submitted) {
          pendingSync = { question, seen, restoredVersion: restore ? draftVersion : null, error: error.value };
          needsSync.value = true;
          await syncSession();
        }
      }
    } finally { if (ticket === epoch) { sending.value = false; pendingQuestion.value = ''; } }
  }
  return { config, ontologyId, sessionId, turns, draft, pendingQuestion, loading, sending, needsSync, error, load, newSession, syncSession, send, dispose: invalidate };
}
