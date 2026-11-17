# C2 审计报告

- 会话：C2，Cursor `agent2`，Grok 4.7 Extra High
- 范围：规则页与流程编排前端、问数动作卡／确认／恢复、动作中心处置门禁
- 报告时间：2026-11-05
- 仅静态审计，复现步骤未执行，待 Codex 审阅

已读：`AGENTS.md`、`docs/AI-INTEGRATION.md`、本目录 README 与 C2 任务书、`docs/palantir-gap-development-plan.md` 的 `priority-current`、`docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`、`docs/26-11-05-persistent-automation.md`、`docs/26-11-05-automation-rule-proof.md`。对照源码：`Rules.vue`、`AutomationDrawer.vue`、`AutomationBindingEditor.vue`、`WorkflowRuleBindingEditor.vue`、`AutomationValueEditor.vue`、`automationPlan.ts`、`Workbench.vue`、`QaConversation.vue`、`ConfirmActionModal.vue`、`ActionEffects.vue`、`Actions.vue`、`frontend/src/api/automations.ts`、`frontend/src/pages/ops/localEffects.ts`，以及流程恢复与动作 `can` 的后端合同（只读，未运行）。

## 1. 切换运行期间仍可处置上一次运行，完成后会把视图拉回旧运行

- 影响：高。分类：**真实源码缺陷**。
- 调用链：运行列表 `@click="loadRun(item.id)"` → `loadRun` 在响应返回前不替换 `run` → 右侧按钮仍调用 `runOperation` → 请求返回后 `loadRun(旧运行 id)` 递增 `detailSeq`，丢弃用户刚点开的运行。

`blocked` 只包含只读、保存／处置中的 `busy`、定义加载中的 `loading` 和上下文变化，不包含运行详情的 `runLoading`：

```30:30:frontend/src/pages/ontology/parts/AutomationDrawer.vue
const blocked = computed(() => readonly.value || busy.value || loading.value || boundContext.value !== context());
```

`loadRun` 只有在响应通过序号校验后才写入 `run`。加载另一个运行时，上一份详情、游标和按钮保持不变；列表项在 `busy` 为假时仍可点击：

```158:168:frontend/src/pages/ontology/parts/AutomationDrawer.vue
async function loadRun(id: string, quiet=false) {
  if(run.value?.id!==id)runView.value='details';
  const key=context(), request=++detailSeq; stopPoll(); if(!quiet)runLoading.value=true;
  try {
    const result=await getAutomationRun(id);
    if(!open.value||key!==context()||request!==detailSeq||result.automationId!==selected.value?.id)return;
    run.value=result;detailApplied++;syncRunSummary(result);
```

处置函数在发出请求时捕获当时的 `run.value.id`。返回时若这份 id 仍是当前详情，会再次 `loadRun(旧 id)`。这次调用执行 `++detailSeq`，使用户已经发出的新运行读取变成过期响应：

```196:203:frontend/src/pages/ontology/parts/AutomationDrawer.vue
async function runOperation(operation:'resume'|'retry-step'|'compensate', step?:AutomationStepRun, action?:'confirm-action'|'query-action'|'restore-effects') {
  if(blocked.value||!run.value||step&&!activeStep(step))return;
  const id=run.value.id,key=context();busy.value=true;error.value='';stopPoll();
  try{
    if(action&&step)await automationActionControl(id,action,step.id,step.phase);
    else await controlAutomationRun(id,operation);
    if(!open.value||key!==context()||id!==run.value?.id)return;
    await Promise.all([loadRun(id),loadRuns()]);
```

同一模板行（`AutomationDrawer.vue` 第 253 行）在 `runLoading` 时仍渲染并启用：运行列表、`继续流程`、`重试失败步骤`、`执行补偿`、当前步骤的 `确认执行此动作`、`查询原回执`、`恢复平台效果`。这些按钮的禁用条件是 `blocked` 或 `busy`，不是 `runLoading`。

未执行的复现步骤：

1. 打开流程编排，进入运行记录，打开一次处于待确认、明确失败或可补偿状态的运行。未执行。
2. 点击同页另一次运行，在详情转圈、内容尚未替换时，对仍显示的上一次运行点击确认、重试、补偿或继续。未执行。
3. 源码结果：请求发往上一次运行的 id、步骤和 phase；若新运行的详情响应尚未写回，处置完成会再次读取旧运行并作废新运行的响应，界面回到旧运行。若新运行已经写回，处置函数看到 id 不同会停止二次加载，但上一次运行的确认、重试或补偿请求已经发出。应有行为：一旦选择另一次运行，旧运行的处置按钮立即失效，且任何旧请求的完成不得改写当前选中的运行。

用户影响：可能确认、重试或补偿用户已经离开的那次运行；外部写入、补偿动作或失败步骤重试会落在旧运行上。随后的详情刷新还会撤销用户刚做的运行切换。不涉及新的权限提升；风险是对错误运行执行已有处置入口。

最小建议：开始加载另一运行时立即停用全部处置按钮，并记录用户最后选择的运行 id；`runOperation` 返回后只有该 id 仍是最后选择时才刷新。加载期间不要保留旧 `run` 上的可点击确认。候选文件：`frontend/src/pages/ontology/parts/AutomationDrawer.vue`。未来验证：快速切换两次运行并在转圈时点击确认／重试，确认只有最后一次运行留在详情中，且旧运行没有新的执行请求。

已核对：`docs/26-11-05-priority-business-verification.md` 第 37 条已修复“流程详情刷新后，左侧摘要被更早的列表响应盖回”，对应 `loadRuns` 的 `detailApplied` 同步。该修复只合并列表摘要，不覆盖“处置完成时主动 `loadRun(旧 id)`”这条路径。

## 2. 问数里“查看状态”或刷新恢复的确认卡，取消会撤回已暂存动作

- 影响：高。分类：**真实源码缺陷**。
- 调用链：动作卡按钮或 `?confirm=1&run=` → `runAction` 读取已有 `runId` → `confirm.ask` → 取消 → `withdrawAction`。

卡片在已有 `runId` 且本地还没有动作状态时，按钮文字是“查看状态”，点击仍进入 `runAction`：

```151:151:frontend/src/pages/qa/components/QaConversation.vue
<a-tooltip v-else-if="t.answer.action.canStage !== false && (!actionRuns[t.id] || actionRuns[t.id].status === '待确认')" :title="reason || actionIssues[t.id] || actionRuns[t.id]?.can?.reasons?.confirm || (t.answer.action.dryRun.passed === false ? '动作校验未通过，请核对条件后重新提问' : '在当前页面确认目标和参数后执行')"><a-button size="small" :disabled="readonly || actionBusy || !!actionIssues[t.id] || actionRuns[t.id]?.can?.confirm === false || (t.answer.action.dryRun.passed === false && (!t.answer.action.runId || !!actionRuns[t.id]))" @click="suggestAction(t)">{{ t.answer.action.runId && !actionRuns[t.id] ? '查看状态' : '确认并执行' }}</a-button></a-tooltip>
```

页面带 `confirm=1` 时会自动用 URL 中的 `run` 打开同一函数。`getAction` 的注释写明这是取回已暂存动作，而不是再暂存一次：

```235:240:frontend/src/api/qa.ts
/** 刷新带 ?confirm=1&run= 的页面时取回已暂存的动作，不再重复暂存 */
export const getAction = (code: string, options: Omit<RequestOptions, 'method' | 'body'> = {}) => dyn.get<QaActionRun>(`/action-runs/${encodeURIComponent(code)}`, options);
...
export const withdrawAction = (code: string, reason = '确认卡取消', options: Omit<RequestOptions, 'method' | 'body'> = {}) => dyn.post<QaActionRun>(`/action-runs/${encodeURIComponent(code)}:withdraw`, { reason }, options);
```

```319:322:frontend/src/pages/qa/Workbench.vue
onMounted(() => {
  if (route.query.confirm !== '1') return;
  const r = route.query.run;
  runAction(typeof r === 'string' && r ? r : undefined);
});
```

`runAction` 对已有 `runId` 只调用 `getAction`。确认卡的取消按钮文字是“取消”（`ConfirmActionModal.vue` 第 22 行）。返回假时，无论这次点击有没有新建暂存，都会撤回该动作：

```249:252:frontend/src/pages/qa/Workbench.vue
    const runId = reuseId ?? suggest?.runId;
    if (qaApi.actionsReal() && runId) {
      try { run = await qaApi.getAction(runId, options); }
```

```307:310:frontend/src/pages/qa/Workbench.vue
      } else {
        // X2b：确认卡取消 → 已撤回 [推断]
        const r = await qaApi.withdrawAction(run.id, '确认卡取消', options);
        if (context === `${metaContextKey()}|${sess.activeId.value}`) rememberAction(turnId, r);
```

`restoreActions` 在读取失败时保持 `actionRuns` 为空（`Workbench.vue` 第 72 行），按钮会一直显示“查看状态”。动作中心同一确认卡在 `Actions.vue` 的 `submit`（第 279–296 行）里，取消只结束对话框，不调用撤回。

未执行的复现步骤：

1. 在问数中保留一张已经暂存、状态为待确认的动作卡。未执行。
2. 在状态尚未填入卡片时点击“查看状态”，或刷新仍带 `?confirm=1&run=<该动作>` 的页面，等待确认卡自动打开。未执行。
3. 点击确认卡的“取消”。未执行。
4. 源码结果：前端对该已有动作调用撤回，原因是“确认卡取消”。动作从待确认变为已撤回，不能再从这张卡确认。应有行为：查看状态和刷新恢复只关闭对话框；撤回只来自动作中心的撤回操作，或来自用户在同一次点击中刚刚新建、并明确放弃的暂存。

用户影响：一次查看或刷新后的取消会撤销尚未执行的原动作。需要重新提问才能再暂存，形成新的待确认记录。不会由此直接重发外部写入；丢失的是已提交的待确认记录及其幂等键。

最小建议：已有 `runId` 的查看、刷新和自动恢复路径，取消时只关闭卡片并保留待确认记录。若仍需要“新建暂存后取消即撤回”，只对本次 `stageTurnAction` 新建的记录执行。候选文件：`frontend/src/pages/qa/Workbench.vue`、`frontend/src/pages/qa/components/QaConversation.vue`。未来验证：对已暂存动作点击查看状态后取消，动作中心仍为待确认；刷新 `confirm=1` 后取消同样不撤回。

已核对：`docs/26-11-05-assistant-memory-time-verification.md` 已修复新建议替代旧卡，前端 `isSupersededAction` 会隐藏按钮，暂存入口对 `supersededBy` 返回 409。该修复不覆盖已有 `runId` 的取消撤回。`qa.ts` 第 225 行把“确认卡取消 → withdraw”写成总合同，但同一注释要求刷新只取回暂存；两条对已存在动作不能同时成立。

## 3. 规则确认对话框在更换事件筛选后仍可运行上一次选中的事件

- 影响：中。分类：**真实源码缺陷**。
- 调用链：问数规则卡“选择事件并确认” → `loadRuleEvents(true)` 替换列表但不清空 `selectedEvent` → `confirmRule` 只检查 `selectedEvent` 非空 → `runRule(ruleTurn, selectedEvent)`。

打开对话框时会清空选择，随后的搜索和“加载更多”不会清空：

```34:53:frontend/src/pages/qa/components/QaConversation.vue
async function loadRuleEvents(reset = false) {
  ruleBusy.value = true;
  try {
    const result = await ruleEvents(ruleTurn.value, reset ? undefined : ruleNext.value ?? undefined, ruleSearch.value);
    const choices = result.items.map(e => ({ value: e.id, label: `${e.label} · ${e.id} · ${e.at}` }));
    ruleChoices.value = reset ? choices : [...ruleChoices.value, ...choices];
    ruleNext.value = result.nextBefore ?? null;
  } catch (e) { message.error(e instanceof Error ? e.message : '无法读取事件'); }
  finally { ruleBusy.value = false; }
}
...
async function confirmRule() {
  if (!scheduledRule.value && !selectedEvent.value) { message.warning('请选择真实事件'); return; }
  ruleBusy.value = true;
  try {
    const result = await runRule(ruleTurn.value, selectedEvent.value);
```

确认按钮的禁用条件是“未选择事件”（同文件第 108 行），不是“当前选项仍在本次结果中”。新搜索返回空列表时，页面会显示“没有可用的真实事件”，但旧的 `selectedEvent` 仍使确认按钮可用。`loadRuleEvents` 也没有请求序号：后返回的“加载更多”会把旧结果追加到新搜索结果上。

未执行的复现步骤：

1. 在问数中打开一张事件规则卡，点击“选择事件并确认”，选中一个事件。未执行。
2. 修改搜索并执行搜索，使新的结果不包含该事件，或结果为空。未执行。
3. 不重新选择，直接点击“确认运行”。未执行。
4. 源码结果：请求仍携带上一次的 `eventId`。应有行为：每次新搜索清空选择；确认前要求该事件属于当前这一次结果；过期响应不得改写当前列表。

用户影响：规则会按旧事件运行，从而按该事件生成告警，并按规则配置自动执行或生成待确认动作。可能触发外部写入。用户看到的是新筛选或“没有可用事件”，提交的却是旧事件。

最小建议：新搜索开始时清空 `selectedEvent`；为事件列表增加请求序号；确认时要求所选 id 存在于当前 `ruleChoices`。候选文件：`frontend/src/pages/qa/components/QaConversation.vue`。未来验证：选中事件后搜索到空列表，确认按钮不可用；交错返回的加载更多不得把旧事件混入新结果。

已核对：规则运行后端在同一轮、同一事件上会返回已有结果，不同事件返回 409（`backend/app/modules/qa/router.py` 的 `rule:run`）。这只能挡住已经成功运行过的卡片，挡不住对话框里第一次就提交了旧事件。本次未把该后端幂等当成前端选择错误已修复。

## 已实现但未验收／本轮未验证

- 新建议替代旧卡、流程列表摘要不被迟到响应盖回、事件父摘要刷新、普通动作中心对流程步骤 `can.resubmit=false`、额度转人工和历史失败保留，均能在当前前端或既有验收记录中找到对应实现。本报告不把它们再列为缺陷。
- 动作中心的对账、查询回执、恢复本体效果和未知事件恢复按钮跟随服务端 `can`。流程内“继续”对 `waiting_confirmation` 保持禁用。这些门禁本次只做了静态对照。
- 真实未知通知恢复、过期补偿新入口、源提交瞬间故障、锁竞争和生产故障矩阵，优先项文档已标明未验收。本次没有发起动作、流程、规则或 HTTP 请求，不能把这些缺口写成新缺陷，也不能写成已通过。
- 规则编辑器里流程绑定的版本问题会显示在绑定区；保存是否被后端 `validate_binding` 拒绝，本次未实际保存。未发现前端在后端已拒绝后仍本地标成保存成功的路径。
- 跨分工线索：流程 `query-action` 在查询函数成功后会把运行改回 `running` 并驱动。查询函数对非未知状态会拒绝，拒绝发生在改状态之前。是否应在查询接口内驱动运行，留给 Q1 看后端合同；前端问题 1 已覆盖切换期间按钮未关闭。
