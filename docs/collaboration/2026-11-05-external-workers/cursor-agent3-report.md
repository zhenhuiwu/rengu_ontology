# C3 待审报告：数据连接、授权绑定、同步诊断、分页与首屏调用链

- 会话：C3，Cursor `agent3`，模型保持 Grok 4.7 Extra High
- 审计范围：`Connections.vue`，受控/外部只读/源库动作授权弹窗，同步列表与诊断、CDC 事件映射，以及 `datasources.ts`、`sourceSync.ts` 的直接分页和上下文调用
- 报告时间：2026-11-05
- 仅静态审计，复现步骤未执行，待 Codex 审阅

本轮没有访问页面、接口、数据库或凭据，没有运行测试、构建或依赖同步，没有修改源码。下面 3 条是当前源码可以证明的新问题。性能只写请求如何被再次发出，不写耗时，也不把历史「约 5 秒」说成这次的根因。

## 1. 同步方式已从连接表单移除，CDC 和达梦保存仍被这个隐藏字段挡住

- 影响：高。分类：**真实源码缺陷**
- 用户无法按界面提示把已有连接改成「实时（CDC）」；工作空间 editor 保存达梦连接时会带着用户看不见的模式被拒绝。

调用链：

1. 新建表单的初始值把 `mode` 固定为 `实时（CDC）`，编辑只回填已保存的 `d.sync.mode`，保存体原样提交。表单模板已经没有同步方式或频率控件，并写明连接页不再要求配置它们。

```370:370:frontend/src/pages/data/Connections.vue
const blank = (): Form => ({ name: '', type: 'PostgreSQL', host: '', port: 5432, database: '', user: '', password: '', compatMode: 'Oracle', databaseMode: 'oracle', erpSystem: ERP_SYSTEMS[0], appId: '', ssl: true, owner: auth.user?.name || auth.user?.account || '', mode: '实时（CDC）', cron: '-' });
```

```376:383:frontend/src/pages/data/Connections.vue
watch([formMode, () => formMode.value === 'edit' ? selected.value?.id : '', contextKey], ([m]) => {
  const d = selected.value;
  Object.assign(form, m === 'edit' && d ? {
    name: d.name, type: d.type, host: d.host, port: d.port, database: d.database, user: d.user, password: '',
    compatMode: d.compatMode ?? 'Oracle', databaseMode: d.databaseMode ?? 'oracle', erpSystem: d.erpSystem ?? ERP_SYSTEMS[0], appId: d.appId ?? '',
    ssl: d.ssl, owner: d.owner, mode: d.sync.mode, cron: d.sync.cron,
  } : blank());
```

```415:418:frontend/src/pages/data/Connections.vue
const writeBody = (): DatasourceWrite => ({
  name: form.name, type: form.type, host: form.host, port: form.port, database: form.database, user: form.user, password: form.password,
  compatMode: form.compatMode, databaseMode: form.databaseMode, erpSystem: form.erpSystem, appId: form.appId,
  ssl: form.ssl, owner: form.owner, mode: form.mode, cron: form.cron,
```

```709:709:frontend/src/pages/data/Connections.vue
      <p class="t-12 c-3">数据同步由平台后台统一托管，连接页不再要求配置同步方式或频率。保存后密码加密保存，不再显示。</p>
```

2. 达梦/MySQL 的 CDC 弹窗在模式不是「实时（CDC）」时禁用启用、恢复和重新初始化，并要求用户去编辑连接后保存成该模式。全前端只有这一处还会提交 `mode`，没有另一个页面可以修改它。

```620:620:frontend/src/pages/data/Connections.vue
      <p v-if="cdcCurrent.supported && selected?.sync.mode !== '实时（CDC）'" class="t-12">启用前，请先编辑数据源，将同步方式保存为“实时（CDC）”；保存不会自动安装或启用任何对象。</p>
```

```637:641:frontend/src/pages/data/Connections.vue
        <a-button v-if="cdcCurrent.installed && !cdcCurrent.enabled && cdcCurrent.phase !== 'paused' && !cdcCurrent.restartRequired" type="primary" :disabled="readonly || !!cdcBusy || cdcCurrent.migrationRequired || selected?.sync.mode !== '实时（CDC）' || mirrorActive(mirrorStates[cdcDetail])" :loading="cdcBusy === 'enable'" @click="cdcAction('enable')">启用 CDC</a-button>
        ...
        <a-button v-if="cdcCurrent.phase === 'paused' && !cdcCurrent.restartRequired && cdcCurrent.recoveryAction !== 'reinitialize'" type="primary" :disabled="readonly || !!cdcBusy || selected?.sync.mode !== '实时（CDC）' || mirrorActive(mirrorStates[cdcDetail])" :loading="cdcBusy === 'resume'" @click="cdcAction('resume')">恢复消费</a-button>
        <a-button v-if="cdcCurrent.installed && (cdcCurrent.restartRequired || cdcCurrent.recoveryAction === 'reinitialize') && !cdcCurrent.enabled" :disabled="readonly || !!cdcBusy || selected?.sync.mode !== '实时（CDC）' || mirrorActive(mirrorStates[cdcDetail])" :loading="cdcBusy === 'reinitialize'" @click="cdcAction('reinitialize')">重新初始化</a-button>
```

3. 后端启用入口仍要求数据源 `sync_mode` 为 CDC。达梦创建和更新另有一条：模式不是「手动」且当前成员不是 owner 时直接 403。前端 `useReadonly` 只拦截 viewer、历史版本和预览，editor 仍能点保存。

```285:286:backend/app/modules/data/cdc_router.py
    if source.sync_mode != DsSyncMode.cdc:
        raise AppError('请先将数据源同步模式保存为实时（CDC）', code='CDC_MODE_REQUIRED', status_code=409)
```

```144:145:backend/app/modules/data/router.py
    if body.type.value == "达梦 DM8" and body.mode.value != "手动" and user.ontology_role != "owner":
        raise AppError("只有工作空间所有者可启用镜像定时同步", code="FORBIDDEN", status_code=403)
```

更新接口在 `backend/app/modules/data/router.py` 第 153–154 行使用同一条件。

未执行的复现：

- 前置：一个已保存、同步方式不是「实时（CDC）」的达梦或 MySQL 连接，当前用户可打开同步计划。不猜测具体连接编码。
- 操作：打开该连接的 CDC 面板。应看到启用/恢复/重新初始化被禁用，以及「请先编辑数据源并保存为实时（CDC）」。再打开编辑，表单没有同步方式；原样保存后重新打开 CDC。
- 源码可证明的结果：保存仍提交旧 `mode`，按钮继续禁用。应有行为：要么表单能明确改这个模式，要么 CDC 不再依赖一个页面已经不能编辑的字段。
- 另一条：以 editor（不是 owner、也不是 viewer）新建达梦连接并保存。请求体里的模式是「实时（CDC）」，接口按上面的 403 拒绝，文案却是「启用镜像定时同步」。应有行为：未提供模式选择时，不要把新建或普通字段修改当成用户正在启用定时同步。若该账号在更早的功能权限处就被拒绝，则停在那条权限错误，不把两条 403 叠成同一次失败。

影响：已有非 CDC 连接无法从当前页面进入 CDC 启用/恢复/重新初始化。editor 不能新建达梦连接，也不能保存一台已经是 CDC 模式的达梦连接上的其他字段，因为每次提交都带上这个模式。不会因此重放 CDC 或改写源库；失败发生在保存或按钮禁用。严重性来自操作死路，不是猜测的超时。

最小修复：在「连接页不再配置同步方式」和「CDC 仍要求该字段」之间选一条并让前后端一致。若模式仍要保留，编辑表单必须能改它，并让非 owner 的达梦保存不再误用这条定时同步拒绝。若对象 CDC 已独立于数据源模式，前端去掉该禁用和提示，后端启用不再读这个隐藏字段。候选文件：`frontend/src/pages/data/Connections.vue`、`backend/app/modules/data/router.py`、`backend/app/modules/data/cdc_router.py`。未来验证：owner 把非 CDC 连接改为可启用 CDC；editor 新建达梦连接，以及只改显示名后保存。未执行。

已核对：`docs/26-10-31-cdc-ui.md` 仍要求在编辑页把同步方式保存为实时 CDC，那是控件还在时的说明。`docs/26-11-03-first-screen-performance.md` 和 `docs/26-11-04-screen-load-audit.md` 修的是轮询重叠和迟到响应，没有恢复这个控件，也没有取消后端门禁。当前模板和门禁同时存在，所以问题仍在。

## 2. 默认同步分页先按 10 条请求，测量到不同条数后清掉 URL 页码并再请求

- 影响：中。分类：**真实源码缺陷**
- 不写某次打开花了多少毫秒。能证明的是：默认「自动」条数下，恢复中的 `syncPage` 会被清掉，并且同一次打开会多打一次已丢弃的列表请求。

调用链：

1. URL 没有 `syncSize` 时，`initialSize` 为 0，自适应组合得到的初始条数是 10，模式保持 `auto`。装载 watch 立即按当时的页码和 10 调用 `load()`。

```27:50:frontend/src/pages/data/SourceSyncPanel.vue
const initialSize = numberQuery('syncSize', 0, 200);
const { size, mode } = useAdaptivePageSize({ container: viewport, rowHeight: 80, reserve: 48, min: 5, max: 50, initialSize: initialSize || 10 });
if (initialSize) { size.value = initialSize; mode.value = initialSize; }
...
watch(size, () => { page.value = 1; });
watch(mode, value => { void setQuery({ syncSize: typeof value === 'number' ? String(value) : undefined, syncPage: undefined }); });
watch([context, () => props.datasourceId], () => { ++sequence; polling = undefined; busyId.value = ''; page.value = 1; rows.value = []; total.value = 0; drawer.value = false; error.value = ''; });
watch([context, () => props.datasourceId, page, size, query], () => { void load(); }, { immediate: true });
```

2. 页码来自路由，setter 只是异步 `router.replace`。条数 watch 没有 `immediate`，所以第一次请求发出时页码还在。测量发生在挂载之后：`ResizeObserver` 经 120ms 调用 `measure()`。模式为 `auto` 时，条数为 `floor((容器高度 - 48) / 80)`，再夹到 5–50。只有高度落在 [848, 928) 时结果才是 10。

```18:22:frontend/src/composables/useAdaptivePageSize.ts
export function pageSizeForHeight(height: number, rowHeight: number, reserve = 0, min = 5, max = 50, fallback = 10) {
  const count = Number.isFinite(height) && height > 0 && Number.isFinite(rowHeight) && rowHeight > 0
    ? Math.floor((height - (Number.isFinite(reserve) ? reserve : 0)) / rowHeight) : fallback;
  return Math.max(min, Math.min(max, count));
}
```

```38:47:frontend/src/composables/useAdaptivePageSize.ts
  const measure = () => {
    if (disposed) return;
    if (mode.value !== 'auto') { apply(mode.value); return; }
    const container = options.container.value;
    if (!container || container.clientHeight <= 0) return;
    ...
    apply(pageSizeForHeight(container.clientHeight, measuredRow, reserve, options.min ?? 5, options.max ?? 50));
  };
```

3. 测量值一旦不是 10，条数 watch 把页码设为 1。此时路由往往还没更新，紧接着的 `load()` 会用新条数和旧页码再请求一次；路由替换完成后页码 watch 再以第 1 页请求一次。每次 `load()` 都递增 `sequence`，较早的响应被丢弃。模式仍是 `auto`，测量结果不写回 `syncSize`，所以下次进入同步页会再走一遍。有明确 `syncSize` 时模式被设成数字，`measure()` 直接沿用该数字，这条链不发生。

未执行的复现：

- 前置：达梦或 MySQL 连接的同步对象多于一页；地址带 `syncPage` 大于 1，且不带 `syncSize`。不猜测对象编码。
- 操作：打开同步计划，或整页刷新该地址。
- 源码可证明的结果：先请求 `size=10` 和 URL 中的页码；若容器测出的条数不是 10，页码被改回 1，并再次请求。用户停留在第 1 页。应有行为：自动条数确定前不要发出占位请求，确定后若要保留页码，用一次查询同时提交最终条数和页码；只有用户主动改条数时才回到第 1 页。
- 对照：地址里已经有 `syncSize` 时，现有逻辑不会因为测量重设页码。这与已验收的「`syncSize=1` 且停在第 2 页」不是同一条路径。

影响：默认路径下刷新不能停在原来的同步页。同一次打开固定多 1 到 2 次 `GET .../sync-status`，次数不随对象总数增长，也不是轮询循环。不据此声称首屏变慢多少。无写库、无 CDC 重放。

最小修复：容器完成第一次测量后再发列表请求；自动条数变化与页码重置合并为一次 `replace`。初始测量不要把 URL 里的 `syncPage` 清掉，用户从分页控件改条数时再回第 1 页。候选文件：`frontend/src/pages/data/SourceSyncPanel.vue`，可对照 `frontend/src/composables/usePagedQuery.ts` 里「同一次 replace」的写法。未来验证：无 `syncSize` 时刷新 `syncPage=2`，网络面板只有最终条数的那一次当前页请求，且仍停在第 2 页。未执行。

已核对：`docs/source-sync-diagnostics-verification.md` 证明的是服务端分页，以及显式 `syncSize=1` 时刷新仍在第 2 页。`frontend/scripts/check-source-sync.mjs` 把自适应条数 mock 成固定 ref，没有走挂载后的测量。因此「真实分页已修好」不覆盖默认自动条数这条路径。

## 3. 补充来源保存后不同步诊断，冲突后再点保存仍用旧组合版本

- 影响：中。分类：**真实源码缺陷**
- 原生读取授权保存会刷新同步列表；同一弹窗里的补充来源保存不会。冲突后界面仍持有旧 `compositionVersion`，连续保存会重复提交同一次版本检查。

调用链：

1. 外部只读弹窗里的「配置补充来源」打开 `GovernedBindingModal`，没有监听保存。连接页只在外部只读弹窗自己的 `saved` 上刷新同步列表。

```67:73:frontend/src/pages/data/ExternalReadBindingModal.vue
      <a-button v-if="binding.version" style="margin-bottom:16px" :disabled="readonly || busy || mirror?.migrationRequired" @click="compositionOpen = true">配置补充来源</a-button>
      ...
  <GovernedBindingModal v-model:open="compositionOpen" :object-id="objectId" external />
```

```671:671:frontend/src/pages/data/Connections.vue
  <ExternalReadBindingModal v-if="governedObject && ['达梦 DM8', 'MySQL'].includes(selected?.type ?? '')" v-model:open="governedOpen" :object-id="governedObject" @saved="syncPanel?.refresh()" />
```

2. 组合保存只提交 `compositionVersion` 和 `supplementary`，成功后关掉自己的弹窗，不通知父级。失败只把错误写进当前表单，不重新读取版本。`data.compositionVersion` 仍是打开时的值。

```73:81:frontend/src/pages/data/GovernedBindingModal.vue
async function save() {
  if (!valid.value) return;
  busy.value = true;
  try {
    const supplementary = sources.value.length ? legacy.value && initial.value === JSON.stringify(specs()) ? legacy.value : { version: 2, sources: specs() } : null;
    await api.put(bindingPath(), props.external ? { compositionVersion: data.value?.compositionVersion, supplementary } : { readColumns: reads.value, writeColumns: writes.value, ...(data.value?.supplementaryAvailable ? { bindingVersion: data.value.bindingVersion, supplementary } : {}) });
    message.success('受控绑定与对象组合已保存'); open.value = false;
  } catch (e) { error.value = e instanceof Error ? e.message : '保存失败'; }
  finally { busy.value = false; }
}
```

后端对应合同是版本不一致即冲突，成功时组合版本加 1，且这个更新不改原生绑定锁版本：`backend/app/modules/data/governed_router.py` 第 331–332 行和第 343–347 行。

3. 同步列表的 4 秒轮询只在当前页存在已启用 CDC，或镜像状态为 `running`/`queued` 时发生。空闲的已完成镜像不会自己刷新。

```43:64:frontend/src/pages/data/SourceSyncPanel.vue
const hasActive = computed(() => rows.value.some(row => row.cdc.enabled || ['running', 'queued'].includes(row.mirror.status)));
...
const timer = setInterval(() => { if (!document.hidden && hasActive.value) void load(true); }, 4000);
```

未执行的复现：

- 保存后的列表：在达梦/MySQL 同步页对一个空闲、已完成镜像的对象打开读取授权，再打开补充来源，改一处已通过校验的映射后保存。源码可证明组合弹窗关闭，同步列表的 `refresh()` 不会被调用；该行若没有启用 CDC 或进行中的镜像，4 秒轮询也不跑。应有行为：与读取授权保存一样，成功后重读当前页同步状态。关闭弹窗前，列表仍显示保存前的读取状态和问题。
- 冲突重试：两个已登录会话打开同一对象的补充来源。会话 A 保存成功。会话 B 不关闭弹窗，再次保存。第一次响应为版本冲突；B 的表单仍带着打开时的 `compositionVersion`，再点保存会提交同一个数字。应有行为：冲突后重新读取组合版本，或明确要求关闭后重开，并且不要让第二次点击重复同一次过期检查。重开会执行 `load()`，未保存的映射会丢失。

影响：保存已经成功时，用户要手动点「刷新」才能看到新的读取状态；诊断侧栏本身不展示 `compositionVersion`，只展示原生授权版本。保存因版本冲突失败时，连续点击不会前进。请求体不含原生绑定版本，这条路径不是在抬 CDC 代次。不把并发保存说成会写坏源表。

最小修复：外部组合保存成功后向父级发出与读取授权相同的刷新；失败且错误为版本冲突时重新 GET 组合详情，保留用户刚编辑的来源或明确提示必须重开。候选文件：`frontend/src/pages/data/GovernedBindingModal.vue`、`frontend/src/pages/data/ExternalReadBindingModal.vue`、`frontend/src/pages/data/Connections.vue`。未来验证：空闲镜像上保存补充来源后，当前页同步请求自行再发一次；两个会话先后保存时，第二个会话在不重开的情况下用新版本重试或看到明确的重开提示。未执行。

已核对：`docs/26-11-05-object-composition.md` 和优先项验收记录的是组合版本与原生 CDC 代次分离，以及本体 8 上两路聚合的问数结果。那些记录没有覆盖「保存组合后同步列表是否重读」或「冲突后的版本重取」。当前 PUT 仍然只带 `compositionVersion`，所以这不是已修复的代次问题。

## 已实现但未验收 / 本轮未验证

- 同步列表的服务端分页、替换页、轮询不重叠、本体切换丢弃迟到响应、历史版本不再每 4 秒重试，已有 `docs/source-sync-diagnostics-verification.md`、`docs/26-11-04-screen-load-audit.md` 第 8 条，以及 `check-source-sync.mjs`、`check-connection-polling.mjs`。本轮没有重跑这些脚本，也不把它们写成新的通过或失败。
- 多个源动作授权按单个动作合并保存，已有 `frontend/scripts/check-source-database-grants.mjs` 和 `backend/app/modules/integration/source_database.py` 的保存实现。本轮没有把它再报成缺失。
- 原生镜像主对象的组合版本不抬 CDC 代次，已有 0056 合同和优先项里本体 8 的指定验收。本轮只核对前端外部保存没有提交原生绑定版本。
- 真实达梦重连、生产规模分页、非 owner 的达梦保存、默认自动条数下的页码保持，都不在 2026-11-05 指定合成验收里。未验证不等于本报告第 1–3 条之外还有新的静态缺陷。
- 定义页首屏的历史约 5 秒没有在本轮复测，也不能从连接页源码推出。

## 交接线索

CDC 启用门禁在 `cdc_router._enable`，达梦非 owner 拒绝在数据源创建/更新路由。前端表单已经不再收集这个字段。这是同一条合同的两端，修复时需要一起改；本报告不把后端组合编译或源事务扩进主审范围。
