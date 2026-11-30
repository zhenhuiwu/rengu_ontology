import * as goalApi from '@/api/goals';
import { returnBuildToQuestion } from '@/api/autoOntologyPlans';
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { currentApiContext, isApiError } from '@/api/http';
import * as api from '@/api/workbench';
import * as tasks from '@/api/qaTasks';
import { currentWorkspace } from '@/api/workspaces';
import { errText } from './useQaSession';

export function useUnifiedWorkbench() {
  const app = useAppStore(), auth = useAuthStore(), route = useRoute(), router = useRouter();
  const detail = ref<api.WorkbenchSession | null>(null), legacyTask = ref<tasks.ReadTask | null>(null);
  const rows = ref<api.WorkbenchHistoryItem[]>([]), pageSize = ref(10), total = ref(0);
  const historyOffset = ref(0);
  const page = computed({
    get: () => Math.floor(historyOffset.value / pageSize.value) + 1,
    set: (value: number) => { historyOffset.value = (value - 1) * pageSize.value; },
  });
  const lastHistoryPage = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));
  const draft = ref(''), busy = ref(false), loading = ref(false), historyLoading = ref(false), error = ref('');
  const historyError = ref(''), detailError = ref('');
  const resumingBuild = ref(false), resumeError = ref('');
  let activeResumeKey = '';
  const deleteTarget = ref<api.WorkbenchHistoryItem | null>(null), deleting = ref(false), deleteError = ref('');
  const renameTarget = ref<api.WorkbenchHistoryItem | null>(null), renameTitle = ref(''), renaming = ref(false), renameError = ref('');
  const workspaceStateError = ref('');
  const taskAvailability = ref<api.TaskAvailability>({ ready: true });
  const pending = ref<{ id: string; body?: api.WorkbenchDispatch; snapshot?: string; notaccepted?: boolean; retryReady?: boolean } | null>(null);
  const storageReady = ref(false);
  const uncertainAction = ref('');
  const attached = ref(true);
  const sessionId = computed(() => typeof route.query.session === 'string' ? route.query.session : '');
  const legacyId = computed(() => !sessionId.value && typeof route.query.task === 'string' ? route.query.task : '');
  const goalMode = ref<'plan'|'auto'>('plan'), runtimeEnabled = ref(false);
  const thinkingEnabled = ref(true);
  let modeTask = '';
  let hasModePreference = false;
  let modeOverride: 'plan'|'auto'|null = null;
  let queryDraft: { text:string; ontology:string; source:string; owner?:string } | null = null;
  const task = computed(() => legacyTask.value ?? detail.value?.activeTask ?? null);
  const available = computed(() => attached.value && !!auth.user && !app.workspaceLoading && !app.workspaceError
    && String(app.workspace?.id) === app.ontologyId && app.ontologyId === currentApiContext().ontologyId
    && (!route.query.ontology || route.query.ontology === app.ontologyId));
  const readonly = computed(() => !!currentApiContext().ver || !!currentApiContext().previewAs || app.workspace?.role === 'viewer');
  const paused = computed(() => available.value && app.workspace?.workersPaused === true);
  const contextKey = () => JSON.stringify([currentApiContext(), auth.user?.code, app.workspaceEpoch,
    app.ontologyId, app.workspace?.id, app.workspace?.role, app.workspaceLoading, app.workspaceError, app.ontologyVersion, route.query.ontology]);
  const storageKey = () => `rg.qa.workbench.pending.${auth.user?.code ?? ''}.${app.ontologyId}`;
  const modeStorageKey = () => `rg.qa.workbench.mode.${auth.user?.code ?? ''}.${app.ontologyId}`;
  const thinkingStorageKey = computed(() => auth.user && app.ontologyId
    ? `rg.qa.workbench.thinking.${JSON.stringify([auth.user.code, app.ontologyId])}` : '');
  watch(thinkingStorageKey, key => {
    try { thinkingEnabled.value = !key || localStorage.getItem(key) !== 'false'; }
    catch { thinkingEnabled.value = true; }
  }, { immediate: true, flush: 'sync' });
  function selectThinking(enabled: boolean) {
    thinkingEnabled.value = enabled;
    try { if (thinkingStorageKey.value) localStorage.setItem(thinkingStorageKey.value, String(enabled)); }
    catch { /* Keep the current choice when browser preference storage is unavailable. */ }
  }
  let epoch = 0, selection = 0, historySeq = 0, readSeq = 0, workspaceSeq = 0, alive = true, timer: ReturnType<typeof setTimeout> | undefined;
  const valid = (key: number) => alive && key === epoch && available.value;
  const stopPoll = () => { if (timer) clearTimeout(timer); timer = undefined; };
  async function refreshWorkspaceState() {
    if (!available.value) return;
    const key = epoch, seq = ++workspaceSeq, workspace = app.workspace, id = app.ontologyId;
    try {
      const value = await currentWorkspace(id);
      if (!valid(key) || seq !== workspaceSeq || app.workspace !== workspace || String(value.id) !== id) return;
      if (typeof value.workersPaused !== 'boolean') throw new Error('本体运行状态未返回');
      app.workspace = { ...workspace!, workersPaused: value.workersPaused };
      workspaceStateError.value = '';
    } catch {
      if (valid(key) && seq === workspaceSeq && app.workspace === workspace)
        workspaceStateError.value = '暂时无法同步本体运行状态，当前提示可能不是最新状态。';
    }
  }
  const onWindowFocus = () => { void refreshWorkspaceState(); };
  if (typeof window !== 'undefined') window.addEventListener('focus', onWindowFocus);
  const sourceReady = computed(() => (!sessionId.value || detail.value?.id === sessionId.value)
    && (typeof route.query.task !== 'string' || !route.query.task || task.value?.id === route.query.task));
  const canDelete = computed(() => available.value && !currentApiContext().ver && !currentApiContext().previewAs
    && !busy.value && !resumingBuild.value && !pending.value && !deleting.value && !renaming.value);
  const canSend = computed(() => available.value && !readonly.value && storageReady.value && sourceReady.value && !busy.value && !resumingBuild.value && !loading.value && !pending.value && !deleting.value && !renaming.value);
  function consumeQueryDraft() {
    const incoming = queryDraft;
    if (!incoming || !auth.user || app.workspaceLoading) return;
    if (incoming.ontology !== app.ontologyId && String(route.query.ontology) === incoming.ontology) return;
    if (incoming.ontology !== app.ontologyId || incoming.owner && incoming.owner !== auth.user.code
      || incoming.source !== JSON.stringify([sessionId.value,route.query.task])) {
      queryDraft = null;
    } else {
      if (!available.value || !storageReady.value || !sourceReady.value || loading.value) return;
      if (!pending.value && !busy.value && !draft.value.trim()) draft.value = incoming.text;
      queryDraft = null;
    }
    if (route.query.q === incoming.text) void router.replace({ query:{ ...route.query, q:undefined } });
  }
  function selectGoalMode(mode: 'plan'|'auto') {
    if (!available.value || busy.value || pending.value) return;
    goalMode.value = mode;
    modeOverride = task.value ? mode : null;
  }
  function requestRename(item: api.WorkbenchHistoryItem) {
    if (!canDelete.value || item.kind !== 'session' || !rows.value.some(row => row.kind === item.kind && row.id === item.id)) return;
    renameError.value = ''; renameTitle.value = item.title; renameTarget.value = { ...item };
  }
  async function renameHistory() {
    const item = renameTarget.value, title = renameTitle.value.trim(), key = epoch;
    if (!item || !canDelete.value || !title || title.length > 60) return;
    if (title === item.title) { renameTarget.value = null; return; }
    renaming.value = true; renameError.value = '';
    try {
      const value = await api.renameWorkbenchSession(item.id, title);
      if (!valid(key)) return;
      ++historySeq; historyLoading.value = false; ++readSeq; loading.value = false;
      rows.value = rows.value.map(row => row.kind === 'session' && row.id === item.id ? { ...row, title: value.title } : row);
      if (detail.value?.id === item.id) detail.value = { ...detail.value, title: value.title };
      renameTarget.value = null;
      schedule();
    } catch (cause) { if (valid(key)) renameError.value = `重命名失败：${errText(cause)}`; }
    finally { if (valid(key)) renaming.value = false; }
  }
  function requestDelete(item: api.WorkbenchHistoryItem) {
    if (!canDelete.value || !rows.value.some(row => row.kind === item.kind && row.id === item.id)) return;
    deleteError.value = ''; deleteTarget.value = { ...item };
  }
  async function deleteHistory() {
    const item = deleteTarget.value, key = epoch;
    if (!item || !canDelete.value) return;
    deleting.value = true; deleteError.value = '';
    try {
      try { await api.deleteWorkbenchHistory(item); }
      catch (cause) { if (!isApiError(cause) || cause.status !== 404) throw cause; }
      if (!valid(key)) return;
      ++historySeq;
      rows.value = rows.value.filter(row => row.kind !== item.kind || row.id !== item.id);
      total.value = Math.max(0, total.value - 1); deleteTarget.value = null;
      if (item.kind === 'session' && sessionId.value === item.id
        || item.kind === 'tasklegacy' && legacyId.value === (item.taskId || item.id)) {
        ++selection; ++readSeq; stopPoll(); detail.value = null; legacyTask.value = null;
        loading.value = false; draft.value = ''; error.value = ''; detailError.value = '';
        await router.replace({ query: { ...route.query, session: undefined, task: undefined, qaMode: undefined, confirm: undefined, run: undefined } });
      }
      if (page.value > lastHistoryPage.value) page.value = lastHistoryPage.value;
      else await loadHistory();
    } catch (cause) { if (valid(key)) deleteError.value = `删除失败：${errText(cause)}`; }
    finally { if (valid(key)) deleting.value = false; }
  }
  function semanticSnapshot() {
    const { version: _version, budget: _budget, updatedAt: _updatedAt, ...semanticTask } = task.value ?? {};
    return JSON.stringify({ sessionId: sessionId.value, head: detail.value?.head ?? null, scope: detail.value?.scope,
      caliber: detail.value?.caliber, owner: detail.value?.ownerId, conversationReadOnly: detail.value?.conversationReadOnly,
      paused: paused.value, task: task.value ? semanticTask : null },
    (_key, value) => value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(value).sort(([left], [right]) => left.localeCompare(right))) : value);
  }
  const canRetry = computed(() => !!pending.value?.notaccepted && pending.value.retryReady === true
    && !!pending.value.body && pending.value.snapshot === semanticSnapshot() && sourceReady.value);
  function savePending(value: typeof pending.value) {
    // Persist the opaque nonce only. Never store user goals, parameters or evidence in browser storage.
    if (value) sessionStorage.setItem(storageKey(), value.id); else sessionStorage.removeItem(storageKey());
    pending.value = value;
  }
  async function select(item?: api.WorkbenchHistoryItem) {
    if (busy.value || pending.value || deleting.value || renaming.value) return;
    draft.value = ''; error.value = '';
    await router.replace({ query: { ...route.query, session: item?.kind === 'session' ? item.id : undefined,
      task: item?.kind === 'tasklegacy' ? item.taskId || item.id : undefined, q:undefined, qaMode: undefined, confirm: undefined, run: undefined } });
  }
  async function selectTask(id: string) {
    if (busy.value || pending.value || deleting.value || renaming.value) return;
    await router.replace({ query: { ...route.query, task: id, q:undefined } });
  }
  function acceptTask(value: tasks.ReadTask) {
    if (detail.value && detail.value.activeTask?.id === value.id) detail.value = { ...detail.value, activeTask: value };
    else if (legacyTask.value?.id === value.id) legacyTask.value = value;
    syncHistoryState();
  }
  function syncHistoryState() {
    rows.value = rows.value.map(row => {
      const value = row.kind === 'session' && row.id === detail.value?.id ? detail.value.activeTask
        : row.kind === 'tasklegacy' && (row.taskId || row.id) === legacyTask.value?.id ? legacyTask.value : null;
      return value ? { ...row, state: value.state } : row;
    });
  }
  function schedule() {
    stopPoll();
    if (task.value && ['queued', 'running', 'waiting_action'].includes(task.value.state))
      timer = setTimeout(() => { void loadDetail(true); }, task.value.state === 'waiting_action' ? 2000 : 900);
    else if (detail.value?.linkedTasks.some(item => ['queued', 'running', 'waiting_action'].includes(item.state)))
      timer = setTimeout(() => { void loadDetail(true); }, 2000);
  }
  async function loadHistory() {
    if (!available.value) return;
    void refreshWorkspaceState();
    const key = epoch, seq = ++historySeq;
    const requestedPage = page.value, requestedSize = pageSize.value;
    const current = () => valid(key) && seq === historySeq && page.value === requestedPage && pageSize.value === requestedSize;
    historyLoading.value = true;
    try {
      const result = await api.getWorkbenchHistory(requestedPage, requestedSize);
      if (!current()) return;
      total.value = result.total; taskAvailability.value = result.taskAvailability; historyError.value = '';
      if (requestedPage > lastHistoryPage.value) {
        page.value = lastHistoryPage.value;
        return;
      }
      rows.value = result.items;
      syncHistoryState();
    } catch (e) { if (current()) historyError.value = `读取历史失败：${errText(e)}`; }
    finally { if (valid(key) && seq === historySeq) historyLoading.value = false; }
  }
  async function loadDetail(quiet = false) {
    const key = epoch, selected = selection, seq = ++readSeq, sid = sessionId.value, tid = legacyId.value;
    if (!available.value || (!sid && !tid)) return;
    void refreshWorkspaceState();
    stopPoll();
    if (!quiet) loading.value = true;
    const current = () => valid(key) && selected === selection && seq === readSeq && sid === sessionId.value && tid === legacyId.value;
    try {
      if (sid) {
        const value = await api.getWorkbenchSession(sid);
        if (!current()) return;
        const chosen = typeof route.query.task === 'string' ? route.query.task : '';
        if (chosen && chosen !== value.activeTask?.id && value.linkedTasks.some(item => item.id === chosen)) {
          const previous = await tasks.getReadTask(chosen);
          if (!current()) return;
          legacyTask.value = previous;
        } else legacyTask.value = null;
        detail.value = value; taskAvailability.value = value.taskAvailability;
      } else {
        const value = await tasks.getReadTask(tid);
        if (!current()) return;
        if (value.conversationId) {
          await router.replace({ query: { ...route.query, session: value.conversationId, task: value.id, qaMode: undefined } });
          return;
        }
        legacyTask.value = value;
      }
      detailError.value = '';
      if (task.value && task.value.id !== modeTask) {
        const runtime = task.value.goalRuntime;
        const mode = runtime?.mode || task.value.officeGoal?.mode;
        if (mode && !hasModePreference && !task.value.readOnlyConstraint && runtime?.deliverable !== 'report')
          goalMode.value = runtime?.authorization === 'approved_plan' ? 'plan' : mode;
        modeTask = task.value.id;
      }
      syncHistoryState();
      if (task.value?.actionRun?.runId || !task.value?.pendingAction) uncertainAction.value = '';
      schedule();
      return true;
    } catch (e) {
      if (current()) {
        detailError.value = `读取会话失败：${errText(e)}`;
        // Retry only reads after transient failures; authorization failures require user intervention.
        if (!isApiError(e) || e.status >= 500 || e.status === 429) schedule();
      }
    }
    finally { if (current()) loading.value = false; }
  }
  async function accepted(reply: api.WorkbenchReply, key: number, selected: number, sent?: api.WorkbenchDispatch) {
    if (!valid(key) || selected !== selection) return;
    try { savePending(null); } catch { error.value = '消息已接收，浏览器恢复标识尚未清理，请先查询原请求。'; return; }
    if (sent && draft.value.trim() === sent.message) draft.value = '';
    if (sent?.revisionMode === modeOverride) modeOverride = null;
    // Select only the original accepted session; never create a replacement after an uncertain response.
    if (
      reply.sessionId !== sessionId.value
      || (reply.operation === 'start_task' || (reply.route === 'task' && reply.operation === 'single_action')) && route.query.task
    ) {
      await router.replace({ query: { ...route.query, session: reply.sessionId, task: undefined, qaMode: undefined } });
    } else await loadDetail(true);
    if (valid(key)) void loadHistory();
  }
  async function recover() {
    const value = pending.value;
    if (!value || busy.value || !available.value) return;
    const key = epoch, selected = selection;
    pending.value = { ...value, notaccepted: false, retryReady: false };
    busy.value = true; error.value = '';
    try {
      const result = await api.getWorkbenchRequest(value.id);
      if (!valid(key) || selected !== selection || pending.value?.id !== value.id) return;
      if (result.accepted) await accepted(result, key, selected, value.body);
      else {
        pending.value = { ...value, notaccepted: true, retryReady: false };
        const sameSource = value.body && (value.body.sessionId ?? '') === sessionId.value
          && (value.body.taskId ?? null) === (task.value?.id ?? null);
        const refreshed = sameSource && (sessionId.value || legacyId.value ? await loadDetail(true) : true);
        if (!valid(key) || selected !== selection || pending.value?.id !== value.id) return;
        const unchanged = !!refreshed && !!value.snapshot && value.snapshot === semanticSnapshot();
        const body = unchanged && value.body?.taskId && task.value
          ? { ...value.body, expectedTaskVersion: task.value.version } : value.body;
        pending.value = { ...value, body, notaccepted: true, retryReady: unchanged };
        error.value = unchanged ? '已核对原请求尚未接收；可明确重试同一请求，不会自动发送。'
          : '原请求未接收，请先核对最新进展。当前上下文已有变化或尚未确认，已阻止重绑重试；草稿仍保留，可放弃未接收的请求后再发送。';
      }
    } catch (e) { if (valid(key) && selected === selection) error.value = `原请求尚未确认：${errText(e)}`; }
    finally { if (valid(key)) busy.value = false; }
  }
  async function submit(text?: string, retry = false, questionId?: string) {
    const message = (text ?? draft.value).trim();
    if (!available.value || readonly.value || !storageReady.value || !sourceReady.value || busy.value || loading.value || !message || Array.from(message).length > 500) return;
    if (pending.value && !retry) return;
    if (retry && (!canRetry.value || !pending.value?.body || pending.value.body.message !== message)) return;
    const key = epoch, selected = selection;
    const body: api.WorkbenchDispatch = retry ? pending.value!.body! : {
      thinkingEnabled: thinkingEnabled.value,
      goalMode: goalMode.value, message, clientMessageId: crypto.randomUUID(), ...(sessionId.value ? { sessionId: sessionId.value, expectedHead: detail.value?.head ?? null } : {}),
      ...(task.value ? { taskId: task.value.id, expectedTaskVersion: task.value.version } : {}),
      ...(task.value && modeOverride ? { revisionMode:modeOverride } : {}),
      ...(questionId ? { questionId } : {}),
    };
    ++readSeq; stopPoll();
    try { savePending({ id: body.clientMessageId, body, snapshot: retry ? pending.value?.snapshot : semanticSnapshot() }); }
    catch { error.value = '无法保存原请求恢复标识，请检查浏览器存储后重试；本次尚未发送。'; return; }
    busy.value = true; error.value = '';
    try { await accepted(await api.dispatchWorkbench(body), key, selected, body); }
    catch (e) {
      if (!valid(key) || selected !== selection) return;
      // A completed validation/auth rejection is safe to correct. Network/5xx/conflicts require settled lookup.
      if (isApiError(e) && [400, 401, 403, 404, 422].includes(e.status)) {
        try { savePending(null); } catch { /* Keep the nonce visible if storage cannot be cleared. */ }
        error.value = errText(e);
      } else error.value = `发送结果尚未确认：${errText(e)}。请先查询原请求。`;
    } finally {
      if (valid(key)) { busy.value = false; if (selected === selection) schedule(); }
    }
  }
  async function chooseCandidate(choice: tasks.TaskCandidateChoice) {
    const value = task.value;
    if (deleting.value || !value || value.id !== choice.taskId || value.version !== choice.expectedTaskVersion || value.state !== 'waiting_input'
      || value.question?.id !== choice.questionId || paused.value || value.evidenceUnavailable
      || !value.question.options?.some(item => (typeof item === 'string' ? item : item.label) === choice.label)) return;
    await submit(choice.label, false, choice.questionId);
  }
  async function retryPending() {
    if (!pending.value?.body || !pending.value.notaccepted) return;
    await recover(); // Explicit retry rechecks settled acceptance and the latest semantic snapshot before its only POST.
    if (canRetry.value && pending.value?.body) await submit(pending.value.body.message, true);
  }
  function releaseUnaccepted() {
    if (busy.value || !pending.value?.notaccepted) return;
    try { savePending(null); error.value = ''; } catch { error.value = '无法清理原请求标识，请检查浏览器存储。'; }
  }
  async function taskAction(kind: 'confirm' | 'query' | 'pause' | 'resume' | 'cancel', body?: tasks.TaskConfirmation) {
    const value = task.value, key = epoch, selected = selection;
    if (!value || busy.value || deleting.value || pending.value || readonly.value || kind === 'confirm' && uncertainAction.value === value.id) return;
    busy.value = true; error.value = '';
    try {
      const result = kind === 'pause' ? await tasks.pauseReadTask(value.id, value.version)
        : kind === 'resume' ? await tasks.resumeReadTask(value.id, value.version)
        : kind === 'cancel' ? await tasks.cancelReadTask(value.id, value.version)
        : kind === 'confirm' && body ? await tasks.confirmTaskAction(value.id, body) : await tasks.queryTaskAction(value.id, value.version);
      if (valid(key) && selected === selection && task.value?.id === value.id) { acceptTask(result); schedule(); }
    } catch (e) {
      if (valid(key) && selected === selection) { if (kind === 'confirm') uncertainAction.value = value.id;
        error.value = `请求尚未确认：${errText(e)}。仅重新读取原任务和原运行，不重复提交。`; await loadDetail(true); }
    } finally { if (valid(key)) busy.value = false; }
  }
  async function consumeResumeBuild(force = false) {
    const buildId = typeof route.query.resumeBuild === 'string' ? route.query.resumeBuild.trim() : '';
    if (!buildId) {
      activeResumeKey = '';
      return;
    }
    if (!available.value || readonly.value || resumingBuild.value) return;
    const key = epoch;
    const resumeKey = `${key}:${buildId}`;
    if (!force && activeResumeKey === resumeKey) return;
    activeResumeKey = resumeKey;
    resumingBuild.value = true;
    resumeError.value = '';
    try {
      const result = await returnBuildToQuestion(buildId);
      if (!valid(key)) return;
      const nextSession = result.sessionId || sessionId.value || undefined;
      const currentTask = typeof route.query.task === 'string' && route.query.task ? route.query.task : undefined;
      const nextTask = result.mode === 'restore_task' ? (result.taskId || currentTask) : undefined;
      const targetChanged = nextSession !== (sessionId.value || undefined) || nextTask !== currentTask;
      await router.replace({
        query: {
          ...route.query,
          resumeBuild: undefined,
          session: nextSession,
          task: nextTask,
          qaMode: undefined,
        },
      });
      if (!valid(key)) return;
      if (!targetChanged) await loadDetail(true);
      void loadHistory();
    } catch (cause) {
      if (!valid(key)) return;
      resumeError.value = `未能自动续查原问题：${errText(cause)}`;
      if (isApiError(cause) && [400, 403, 404, 409, 422].includes(cause.status)) {
        await router.replace({ query: { ...route.query, resumeBuild: undefined } });
      }
    } finally {
      if (valid(key)) {
        resumingBuild.value = false;
        if (!route.query.resumeBuild) activeResumeKey = '';
      }
    }
  }
  watch(contextKey, () => {
    ++epoch; ++selection; ++readSeq; stopPoll(); detail.value = null; legacyTask.value = null; rows.value = [];
    deleteTarget.value = null; deleting.value = false; deleteError.value = '';
    renameTarget.value = null; renameTitle.value = ''; renaming.value = false; renameError.value = '';
    draft.value = ''; pending.value = null; uncertainAction.value = ''; error.value = ''; historyError.value = ''; detailError.value = ''; workspaceStateError.value = ''; busy.value = false; loading.value = false;
    resumingBuild.value = false; resumeError.value = ''; activeResumeKey = '';
    storageReady.value = false; taskAvailability.value = { ready: true };
    if (!available.value) return;
    hasModePreference=false; modeOverride=null;
    let preferredMode: 'plan'|'auto' = 'plan';
    try {
      const id = sessionStorage.getItem(storageKey());
      if (id) pending.value = { id };
      const mode = sessionStorage.getItem(modeStorageKey());
      if (mode === 'plan' || mode === 'auto') { preferredMode=mode; hasModePreference=true; }
      storageReady.value = true;
    }
    catch { error.value = '无法读取原请求恢复标识，已阻止发送，请检查浏览器存储。'; }
    modeTask=''; runtimeEnabled.value=false; goalMode.value=preferredMode; const current=epoch; void goalApi.status().then(s=>{if(current===epoch)runtimeEnabled.value=s.enabled;}).catch(()=>{});
    void loadHistory(); void loadDetail();
    if (pending.value) void recover();
  }, { immediate: true, flush: 'sync' });
  watch(() => JSON.stringify([sessionId.value, route.query.task]), () => {
    ++selection; ++readSeq; modeTask=''; modeOverride=null; stopPoll(); detail.value = null; legacyTask.value = null; loading.value = false;
    void loadDetail();
  }, { flush: 'sync' });
  watch(() => route.query.q, value => {
    queryDraft = typeof value === 'string' && value.trim()
      ? { text:value, ontology:String(route.query.ontology || app.ontologyId), source:JSON.stringify([sessionId.value,route.query.task]), owner:auth.user?.code } : null;
    consumeQueryDraft();
  }, { immediate:true, flush:'sync' });
  watch([available,storageReady,sourceReady,loading], consumeQueryDraft);
  watch([() => route.query.resumeBuild, available, readonly], () => { void consumeResumeBuild(); }, { immediate: true });
  watch([page, pageSize], loadHistory);
  watch(goalMode, mode => {
    if (!available.value || !storageReady.value) return;
    try { sessionStorage.setItem(modeStorageKey(),mode); hasModePreference=true; }
    catch { /* The execution choice remains usable when preference storage is unavailable. */ }
  });
  onBeforeUnmount(() => { attached.value = false; alive = false; ++epoch; stopPoll(); if (typeof window !== 'undefined') window.removeEventListener('focus', onWindowFocus); });
  return { goalMode, selectGoalMode, thinkingEnabled, selectThinking, runtimeEnabled, detail, task, rows, page, pageSize, total, draft, busy, loading, historyLoading, error, historyError, detailError, pending,
    resumingBuild, resumeError, retryResumeBuild: () => consumeResumeBuild(true),
    deleteTarget, deleting, deleteError, canDelete, requestDelete, deleteHistory,
    renameTarget, renameTitle, renaming, renameError, requestRename, renameHistory,
    available, readonly, paused, canSend, canRetry, taskAvailability, sessionId, legacyId, uncertainAction, select, selectTask, submit, chooseCandidate, recover, retryPending, releaseUnaccepted,
    loadHistory, loadDetail, taskAction, refreshWorkspaceState, workspaceStateError };
}
