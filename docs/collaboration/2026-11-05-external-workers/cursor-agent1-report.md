# C1 报告：前端智能助手上下文与刷新／切本体边界

- 会话：C1，Cursor `agent1`，模型保持 Grok 4.7 Extra High，未改模型或会话标题。
- 审计范围：问数工作台会话选择、发送、迟到响应、草稿、澄清、范围／口径、刷新与切本体／身份；独立公共问数组件；构建助手已有定义编辑的恢复边界。动作确认、工作流步骤、执行结果 UI 归 C2，后端记忆算法归 Q3，本轮未展开。
- 报告时间：2026-11-05。
- 仅静态审计，下面复现步骤均未执行，待 Codex 审阅。

本轮读过 `AGENTS.md`、`docs/AI-INTEGRATION.md`、`docs/palantir-gap-development-plan.md` 的 `priority-current`、`docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`（含 API14/15）。已修的新建／发送门禁、选择序号、路由双向同步、服务端 pending、普通 text 来源和旧动作卡失效，下面不重复报。

## 1. 提问失败时用原问题覆盖等待期间新输入的草稿

- 影响：中。分类：**真实源码缺陷**。
- 调用链：`QaComposer.vue` 输入框绑定 `useQaSession` 的 `draft` → `send()` → `sendReal()`。发送开始时清空草稿；失败且本次发送仍有效时，把闭包里的原问题写回草稿。

```97:116:frontend/src/pages/qa/useQaSession.ts
    draft.value = '';
    try {
      // ...
    } catch (e) {
      if (valid()) { draft.value = q; sendError.value = `提问失败：${errText(e)}`; message.error(sendError.value); }
```

输入框在发送中只因只读被禁用，不因 `sending` 被禁用：

```55:55:frontend/src/pages/qa/components/QaComposer.vue
      <a-textarea ref="input" v-model:value="text" @keydown="onKey" :disabled="readonly" :title="reason || undefined" :bordered="false" :auto-size="{ minRows: 1, maxRows: 1 }" placeholder="输入问题，或描述要执行的动作和目标；Enter 发送" />
```

`valid()` 只比较发送序号、会话、本体上下文和取消信号，不比较当前草稿是否仍等于 `q`。成功返回时不会再改草稿，所以等待期间输入的文字在成功时还在；失败时被原问题整段替换。

- 前置条件：问数工作台走真实接口，当前会话已加载。未执行。
- 操作：发送一个会失败的问题；在“正在查询”时于输入框修改文字；等待失败提示。未执行。
- 源码行为：失败后输入框变成刚发送的原文，等待期间的修改丢失。应有行为：恢复的是失败那次的问题，但不能盖掉此后已经写进同一草稿的内容。
- 用户影响：只影响尚未成功保存的草稿，不改已落库轮次，也不换会话或本体。没有重发；用户需要重打被盖掉的修改。
- 最小建议：失败回填前若 `draft` 非空且不等于 `q`，保留现有草稿，原问题只放进错误提示。发送中的输入框仍可编辑时，这是必要的。候选文件：`frontend/src/pages/qa/useQaSession.ts`，可选 `QaComposer.vue`（发送中禁用输入则不必合并草稿）。验证：失败时保留等待期间的新文字；未改草稿时仍恢复原问题；切会话或切本体后仍不回填。
- 排除依据：`26-11-05-assistant-memory-time-verification.md` 要求失败后原问题留在输入框，并已用 `draft.value = q` 实现。该记录没有覆盖“发送中又改了草稿”。选择序号和发送门禁只阻止换会话后的回写，`valid()` 为真时仍会覆盖。

## 2. 公共问数恢复会话失败时删掉唯一指针

- 影响：中。分类：**真实源码缺陷**。
- 调用链：`AgentChat.vue` 监听 `route.query.ontology` 调用 `chat.load` → `useAgentChat.load` → `api.config` 成功后 `api.session`。会话 id 只存在 `sessionStorage` 键 `rengu-agent:public-session`，公共界面没有会话列表。

```41:53:frontend/src/agent/useAgentChat.ts
      if (saved) {
        try {
          const session = await api.session(id, saved, controller.signal);
          if (ticket === epoch) acceptSession(session, id);
        } catch (e) {
          if (ticket !== epoch) return;
          forget();
          if (!(e instanceof PublicApiError && e.status === 404)) throw e;
          error.value = '上次会话已失效，可直接开始新会话';
        }
      }
    } catch (e) {
      if (ticket === epoch) { config.value = null; ontologyId.value = ''; error.value = e instanceof Error ? e.message : '暂时无法连接问数服务'; }
```

`forget()` 在世代号仍匹配时无条件执行。404 表示会话已不存在，删除指针是合理的。网络错误、非 404 HTTP 错误，或 `acceptSession` 因响应形状抛出的普通 `Error`，也会先删除指针，再把本体配置清掉。之后同页“重试连接”再次 `load`，`savedId` 已经为空，不会再请求原来的 `P_…` 会话。切本体导致的取消在 `ticket !== epoch` 时返回，不会误删，这条路径是对的。

- 前置条件：公共问数已选定本体，并且本标签页存有该本体的公开会话指针。未执行。
- 操作：刷新页面或点击错误区“重试连接”，使配置接口成功、随后的会话读取失败（非 404）。未执行。
- 源码行为：指针被删除，界面回到未选中的错误态；再试只会打开没有历史轮次的新状态。已保存在服务端的轮次失去入口。应有行为：只有确认会话不存在时删除指针；暂时失败保留指针，重试仍读取同一会话。
- 用户影响：同一标签页内已保存的公开对话无法再打开。不写入其他本体；不会自动重发提问。公开会话 id 为长随机串，界面没有别的入口。
- 最小建议：非 404 且非过期世代时不要 `forget()`，保留配置与错误，让重试继续用原指针。候选文件：`frontend/src/agent/useAgentChat.ts`。验证：会话读取 500 或断网后指针仍在，重试能载入原轮次；404 仍提示失效并不再使用该 id；切本体的取消仍不删除新本体的指针。
- 排除依据：API14/15 验收的是工作台会话 S0012/S0014 和本体 9 的普通对话隔离，记录写明公共匿名组件未逐一实操。工作台会话 id 在路由和列表中，`loadDetail` 失败只清空详情、不删当前会话 id，不能外推到这个唯一指针。

## 3. 构建助手保存成功后，若上下文已变，本地不记回执

- 影响：中。分类：**真实源码缺陷**。
- 调用链：构建助手 `apply()` → `applyAssistantEdit` 已返回成功 → 再检查请求世代、`currentApiContext()` 和 `route.fullPath`。任一变化则直接 return，不写 `receipt`，也不把建议标成 `historical`。本体或身份变化会同步清空 `editing` 并更换 `sessionKey`，从而增加 `requestId`，使这次检查失败。旧的定义对话仍留在原来的 `sessionStorage` 键里，内容是保存前的可编辑建议。

```304:320:frontend/src/components/BuildAssistant.vue
    const path = route.fullPath, context = JSON.stringify(currentApiContext()), id = ++requestId;
    saving.value = true;
    try {
      const saved = await applyAssistantEdit(result.value.target, edit, draft);
      if (id !== requestId || context !== JSON.stringify(currentApiContext()) || path !== route.fullPath) return;
      // ...
      if (context !== JSON.stringify(currentApiContext()) || path !== route.fullPath) return;
      receipt.value={version:saved.ver,baseVersion:edit.version,fields:Object.keys(draft),at:new Date().toISOString()};
      // ...
      needsRebase.value = true;historical.value=true;rememberEdit();saveSession();
    } catch (cause) {
      if (id === requestId) { error.value = (cause as Error).message || '保存失败，建议已保留'; needsRebase.value = (cause as { code?: string }).code === 'VERSION_CONFLICT'; }
```

保存按钮进行中只禁用助手自己的按钮，不阻止页面其余位置切换本体或路由。`applyAssistantEdit` 使用调用时的本体上下文；返回后的检查只能决定要不要写本地回执，不能撤销已经成功的保存。

- 前置条件：已有定义的 AI 修改，目标不是函数，建议已勾选字段并开始保存。未执行。
- 操作：保存请求尚未回到本地时切换本体或离开当前页面；再回到原本体、原定义的构建对话。未执行。
- 源码行为：第一次成功没有本地回执，恢复出来的建议仍可点击“采用所选修改并保存”，请求里仍是保存前的 `lockVersion`。应有行为：服务端已经成功时，原对话恢复为已保存、只读，并保留回执；不能把同一次成功显示成尚未保存。
- 用户影响：界面与已保存定义不一致。再次点击会带着旧版本号提交。前端只有在响应码为 `VERSION_CONFLICT` 时才转入重新读取；本轮没有把第二次提交证明成一定会再写一份，也不把它记成重复写入。
- 最小建议：保存请求发出前记下目标会话键；成功返回后即使当前画面已切走，也把回执和只读状态写回那个键，而不是丢弃。候选文件：`frontend/src/components/BuildAssistant.vue`。验证：保存过程中切走再回来，原建议为只读且能看到工作修订；未成功时仍保留可编辑建议。
- 排除依据：`26-11-05-priority-business-verification.md` 的 BUILD-01 整页刷新恢复回执，发生在保存处理函数已经写完本地状态之后。本路径是成功响应到达时世代或上下文已经变化，回执赋值没有执行。

## 已实现但未验收／本轮未验证

以下代码已有隔离，本轮没有运行页面，不能当成新的通过记录，也不算上面的缺陷：

- 工作台切本体／身份会同步作废加载、发送和新建序号，并中止对应 `AbortController`；详情计算属性要求上下文和会话 id 同时匹配。
- 新建会话用选择序号避免迟到结果改写当前选择，并只把新建期间的草稿带入这次主动选中的新会话。
- 范围／口径 PATCH 用 `scopeSeq`、本体键和会话 id 丢弃迟到响应；发送门禁包含 `updatingScope`。
- 澄清按钮只对当前最后一轮可用，点击发送选项原文。服务端 pending 存的是选项 `label`，与工作台和公共组件发送的 `option.label` 一致。
- 路由与 `activeId` 双向写入；离开问数页再进入时，若不在发送或加载中会重读详情。
- 公共组件切本体会增加世代并中止旧请求；`ticket !== epoch` 时不会把旧回答追加到新本体。
- API14/15 已验收的工作台记忆、排序、动作卡替代、刷新后称呼和秒级时间展示，本轮没有重跑。
- 公共组件的图表切换只留在组件内存里，刷新后按问题文本重选表格或图。这不是服务端结果丢失，本轮未把它列为缺陷。
- 人为延迟下的全部竞态、权限中途变化、长会话上限和公共组件全部分支，文档原已声明未逐一实操；本轮仍未执行。

## 交接

无需要 C2/Q3 立即处理的新线索。流式提问使用单独的 `fetch`，不走 `workspaceFetch`；当前由 `sendRequest` 的 `signal` 在切会话或切上下文时中止。中止后服务端是否仍写完该轮，属于 Q3 的服务端行为，本轮没有把它报成前端写错会话。

## 第一批修复（2026-11-05，工作单 cursor-agent1-fix1）

Codex 确认后只修了前两项。第 3 项构建助手回执不在本批授权内，未改。

- `frontend/src/pages/qa/useQaSession.ts`：发送失败且本次请求仍有效时，只有草稿仍为空才写回原问题；等待期间已有新草稿则保留。会话、本体、身份、请求序号和取消判断未改。
- `frontend/src/agent/useAgentChat.ts`：只有 `PublicApiError` 且状态为 404 时删除公开会话指针。500、网络错误和其他暂时失败保留指针，重试仍读取原会话。404 的失效提示、世代号隔离和“不自动重发”保持原样。
- 内存检查：`frontend/scripts/check-qa-session-context.mjs`、`frontend/scripts/check-agent-state.mjs`。新增断言覆盖失败期间新输入保留、空草稿恢复原问题、切上下文不回填；500 与网络失败保留指针并成功重试、404 清指针、上一本体的迟到失败不删除当前指针。
- 已执行且通过：`node scripts/check-qa-session-context.mjs`、`node scripts/check-agent-state.mjs`。这只是内存行为检查，不是真实前端业务验收。
- 未做：后台测试、业务接口、依赖同步、服务控制、提交推送、凭据读取，以及第 3 项修复。
- 完成通知已写入本地消息箱：`worker_status` / C1 / completed，id `54f955c46c1624464db28fb4ce5d331ee88fed8697cdfb23b316094fc5601eab`。

## 第二批修复（2026-11-05，工作单 cursor-agent1-fix2）

第一批两项已由 Codex 复核。本批只改三个已确认的前端问题，未改后台。真实页面仍未验收。

- `frontend/src/pages/ontology/parts/AutomationDrawer.vue`：切换到另一条运行时立即清空当前详情。显式加载期间 `runLocked` 禁止继续、重试、补偿、确认、查回执和恢复效果。失败不把旧运行放回可操作状态。操作完成和轮询仍只更新当时仍选中的运行；请求世代、关闭和切本体边界保持。
- `frontend/src/pages/qa/Workbench.vue`：确认卡关闭或取消不再调用 `withdrawAction`，已暂存的 runId 保留。只有“确认并执行”调用 `confirmAction`。失败仍按原 runId 再读，错误文案只称提交未确认，不再称撤回失败。
- `frontend/src/pages/qa/components/QaConversation.vue`：重置搜索或打开规则时清空已选事件和分页。事件列表按请求世代、对话框、规则轮次、筛选词以及本体、身份、版本和会话判断是否可写。关闭、切会话或切上下文、卸载都会作废旧结果。加载更多沿用当前筛选并按事件 id 去重。确认的事件必须在当前列表中；加载或执行中不能再次确认。执行请求记下当时的轮次和 eventId，迟到结果不写入新对话框或新上下文。定时规则仍不要求事件。
- 已执行且通过：`node scripts/check-automation-plan.mjs`、`node scripts/check-qa-inline-action.mjs`。自动化检查在非组件环境注册卸载钩子时有一条 Vue 警告，断言本身通过。这两项只是内存行为检查，不是真实业务验收。
- 未做：后台测试、业务接口、依赖同步、服务控制、提交推送、凭据读取，以及第一批范围外的构建助手回执修复。
- 本批完成通知已写入本地消息箱：`worker_status` / C1 / completed，id `693bc57c987d6301b384e100ed6b1d022db7a73406ba386b37494736e3be965e`。

## 第二批复核补丁（2026-11-05，cursor-agent1-fix2-review）

规则确认与事件列表原来共用 `ruleBusy` 和 `ruleSeq`。确认尚未结束时，搜索会再递增序号，列表结束把忙状态清掉，于是可以再次确认，而第一次结果因序号变化被丢掉。运行选择和关闭动作卡的改动未再改。

- `QaConversation.vue`：列表加载用 `ruleLoading` / `ruleSeq`，规则执行用 `ruleRunning` / `ruleRunSeq`。执行未结束时，搜索、加载更多、换规则和再次确认直接返回，不发列表请求，也不释放执行状态。列表的 `finally` 只结束自己的加载。执行成功先记下结果，再由这次执行自己放开门禁并关闭对话框。执行期间对话框不能通过关闭、遮罩或键盘关掉。切本体或会话仍作废这次执行的迟到结果，不把它写成成功，也不自动重发。
- `check-qa-inline-action.mjs`：确认进行中调用搜索和加载更多，断言没有新的列表请求、执行门禁仍在、再次确认不新增运行；该次执行结束后原结果显示。切上下文后的迟到结果仍不覆盖已完成结果。
- 已执行且通过：`node scripts/check-qa-inline-action.mjs`。未重跑自动化检查，未做真实页面验收、后台测试、业务调用、服务控制或提交。
- 本补丁完成通知已写入本地消息箱：`worker_status` / C1 / completed，id `82d59925e45cbdaebe02a6bcbae0cc3bee9d6f03f02dfd9a3aa6914b93514c85`。

## 第三批修复（2026-11-05，工作单 cursor-agent1-fix3）

第二批复核已由 Codex 独立复核。本批只补达梦 DM8 / MySQL 连接的同步方式。问数、自动化、规则和后台都未改。真实页面仍未验收。

- `Connections.vue`：新建和编辑抽屉只在达梦 DM8、MySQL 显示同步方式，选项为手动、定时全量、实时（CDC），沿用原来的两列表单。新建这两类源时默认手动。编辑回填真实 mode；只改名称或负责人不会改 mode。遗留定时增量仍出现在选项中并提示改选，保存会拒绝原样提交，不会自动改成手动或实时（CDC）。定时全量才显示 Cron；空值或 `-` 仍用 `0 * * * *`，保存时校验五个字段。手动和实时（CDC）不要求 Cron。`writeBody` 继续提交 mode 和 cron。编辑时密码留空、测试连接的参数规则未改。
- 工作空间角色先用已经进入的 `app.workspace`，并且 id 必须就是当前本体。对不上时，只在表单打开后读取 `currentWorkspace`，并记下当时的本体和身份。表单关闭、切换本体或身份之后返回的结果不回填。读取失败时，错误显示在同步方式下面，定时全量和实时（CDC）禁用，不会当成 owner。非 owner 即使把模式改成非手动，保存也会拦住。手动仍走原来的只读门禁。保存实时（CDC）只写连接配置，不检测、不安装、不启用 CDC。接口返回的失败仍由原来的 `apiFail` 显示，抽屉保持打开，不切演示，也不发起同步。CDC 弹层里“先编辑数据源，将同步方式保存为实时（CDC）”的提示保留，已删除“连接页不再要求配置同步方式或频率”。
- `check-data-connection-state.mjs`：原来的测试连接和过期上下文断言保留。受控执行实际 SFC，覆盖达梦和 MySQL 的新建默认手动、编辑回填、旧值不转换、非 owner 拒绝、手动仍可保存、五段 Cron、已有角色不重复请求、`currentWorkspace` 迟到和错误 id 不回填，以及读取失败可见且保守禁用。没有真实 HTTP。测试连接的受控结果补了一条成功文案，因为现有处理函数会读取 `t.msg`。
- 已执行且通过：`node scripts/check-data-connection-state.mjs`。这只是内存行为检查，不是真实业务验收。
- 未做：后台测试、其他前端检查、浏览器、业务接口、凭据、服务或 worker 控制、提交推送，以及 SourceSyncPanel 等其他模块。
- 本批完成通知已写入本地消息箱：`worker_status` / C1 / completed，id `4ba08a708196e591b2ca825ff4a3bee45f87c0274b6ec52093cd5288a5bebdfe`。

## 第三批复核补充（2026-11-05，cursor-agent1-fix3-review）

前端原来的 `CRON_ATOM` 只接受数字、星号、范围和步长，会拒绝后端 croniter 已经支持的 `MON-FRI`、`JAN` 这类名称。已删掉这套不完整解析。定时全量现在只检查去掉首尾空白后是不是恰好五段；字段内容不再在前端判断。默认 `0 * * * *`、手动和实时（CDC）不校验 Cron、owner 门禁和旧值改选都保持原样。表达式不会被静默改写。

- `Connections.vue`：`validCron` 只数五段。服务端若返回 422，仍由原来的 `apiFail` 显示，抽屉和 Cron 输入保留。
- `check-data-connection-state.mjs`：`0 9 * * MON-FRI` 与 `0 0 1 JAN *` 按原文字提交。三段、六段和单词仍被拦住。受控 422 后表单仍开着，Cron 仍是提交前的名称表达式。
- 已执行且通过：`node scripts/check-data-connection-state.mjs`。未重跑其他检查，未做真实页面验收、后台测试、业务调用、服务控制或提交。
- 本补充完成通知已写入本地消息箱：`worker_status` / C1 / completed，id `ef4df5f848ed924812225eff55bbbad5c7cf950c4c539a3e88f81426dee15c5c`。
