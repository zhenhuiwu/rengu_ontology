# 05 · 前端开发与双主题视觉规范

[返回文档中心](../README.md) · [上一篇：权限、编排、沙盘与 AI/MCP](04-execution-ai-and-integration.md)

## 设计依据与 Token 单一来源

> **视觉标准来源**：遵循仓库 [AGENTS.md](../../AGENTS.md) 约定，前端界面与交互设计以 `mattpocock/skills`（本机路径 `C:/Users/15827/.codex/skills/prototype/SKILL.md` 及其 `UI.md`）为指导，沿用现有组件库与真实页面上下文。

全站所有主题变量唯一集中在以下两个文件中，**组件内部严禁手写颜色十六进制值、字号、字重、圆角或阴影**：
- **Ant Design Vue 主题配置**：`frontend/src/theme.ts`（`lightTheme` / `navyTheme` / `applyChrome`）
- **CSS 变量与通用工具类**：`frontend/src/styles/tokens.css`

### 双主题指定色板

| 语义角色 | CSS 变量 | 浅色模式（Light） | 海军蓝模式（Navy · `data-chrome="navy"`） |
| --- | --- | --- | --- |
| **品牌主色** | `--brand` | `#1f5fd1` | `#2563EB` |
| **品牌浅底** | `--brand-bg` | `#e8effb` | `#243A66` |
| **画布底色** | `--g3` / `--surface-canvas` | `#f5f5f5` | `#19233C` |
| **面板表面** | `--g1` / `--surface-panel` | `#ffffff` | `#212D4B` |
| **次级表面** | `--g2` / `--surface-subtle` | `#fafafa` | `#1D2845` |
| **抬升层 / 弹层** | `--g4` | `#f0f0f0` | `#2B395D` |
| **主/次/辅文字** | `--g10` / `--g9` / `--g8` | `#262626` / `#595959` / `#6E6E6E` | `#F4F7FC` / `#D5DEEE` / `#B7C4DA` |
| **状态色（成功/警告/错误）** | `--success` / `--warning` / `--error` | `#389e0d` / `#d46b08` / `#cf1322` | `#4ADE80` / `#FBBF24` / `#FCA5A5` |

- **时间线四态语义色**（`TIMELINE_TONES`）：全站统一灰（正常/已完成 `--tl-normal`）、橙（预警及 `结果未知 · 待对账` `--tl-attention`）、红（失败 `--tl-failed`）、蓝（仅当前选中 `--tl-current`），不用紫色或绿色做时间线节点。

---

## 排版、布局与三层页面原语

### 1. 字号、控件与单行表格规范
- **字号体系**：`12px`（`.t-12` 时间与角标、表头）、`13px`（次要信息与按钮）、`14px`（`.t-14` 正文/表格/表单/导航默认）、`16px`（`.t-16` 区块标题）、`20px`（`.t-20` 页面标题）、`24px`（`.t-kpi` 仅限少数关键指标数字，搭配 `.num` 等宽数字）。
- **字重体系**：常规内容 `400`（`.fw-400`），交互标题 `500`，必要强调 `600`（`.fw-600`）。
- **控件高度**：全局默认控件高度 `28px`（`--control-height`；小 `24px`，大 `32px`），第 1 级目录页工具栏（`.cp-tools`）按钮与输入框统一使用 `32px`。
- **表格单行裁切**：默认 `.ant-table-cell` 使用单行省略（`white-space: nowrap; text-overflow: ellipsis; overflow: hidden`），避免内容换行撑坏目录/列表节奏。

### 2. 整屏布局与唯一滚动区
- `AppLayout.vue` 占据完整视口 `100vh` / `100dvh`，`tokens.css` 故意不在根容器设置全局 `overflow: hidden`，以便内容超出一屏时在验收中直接暴露问题。
- 所有可滚动区域必须显式使用约定类名：
  - `.scroll-area`：常规区块内唯一滚动区；
  - `.paged-scroll`：分页列表容器（自动带表头 `position: sticky; top: 0` 吸顶）；
  - `.page-viewport`：配合 `useAdaptivePageSize` 使用的自适应固定条数表格视口。

### 3. 三层页面原语与导航扩展方式
近期界面重构（commits `2db9076`..`0828369`）将本体、数据与管理页面统一收敛至 `frontend/src/components/layout/` 下的三层卡片原语：
- **`CatalogPage.vue`**（第 1 级目录页）：全宽层次卡片，自动避免与顶部面包屑重复主标题，承载筛选栏、主操作、吸顶表头表格区与底部分页；
- **`DetailPage.vue` + `EntitySwitcher.vue`**（第 2 级详情页）：支持 **`popover` 模式**（顶部紧凑摘要卡 `.dp-hero-card` + 标题旁弹出切换器 + 下方页签内容卡 `.dp-body-card`）与 **`sidebar` 模式**（左侧固定实体选择卡 + 右侧详情主卡）一键切换（状态保存在 `ui-vue:detail-nav-mode`）；传统左侧分栏页面另沿用 `264px`（`--list-width`）；
- **`SubPage.vue`**（第 3 级子界面）：承载定义编辑、同步设置、CDC 与试跑记录，内置未保存状态标识与保存/取消动作条；
- **`FormModal.vue` / `OverlayShell.vue`**：标准弹窗与抽屉容器；
- **新增页面入口**：按 [frontend/src/nav.ts](../../frontend/src/nav.ts) 配置三级树结构，或通过 [pdePages.ts](../../frontend/src/router/pdePages.ts) 挂载二级页面组件，路由及面包屑会自动生成。

---

## 交互细节与高质量前端开发准则

1. **交互主路径零断层**：所有配置弹窗与表单主提交按钮（如“应用”“保存”“确认执行”）在提交前，必须自动归并用户已填妥但尚未点击次级“添加”的输入项；枚举、布尔与对象引用参数/筛选必须提供确定性选择控件，不退化为纯手输文本。
2. **上下文防串用与乱序丢弃**：切换工作空间或快切实体行时，务必结合 `app.workspaceEpoch`、请求序列号（`seq`）与 `AbortController` 丢弃迟到响应，防止旧数据覆盖当前页面。
3. **只读预览与权限按交集展示**：在 `?previewAs=` 或 `?ver=` 下保留筛选条件和界面结构，无权限动作按钮置灰或禁用，不抹除原有业务上下文。
4. **极简界面文案**：避免堆砌解释性辅助标签与大段引导文案；能通过布局、图标与状态控件直观理解的功能，不再叠加冗余说明。
5. **助手正文优先**：智能助手问答正文保持 13px，仅聚焦回答、澄清问题与待审批操作，运行证据与 SQL 详情放入独立抽屉。

---

## 前端自检与验证脚本（`frontend/scripts/`）

在获得测试授权后，除 `npm run build`（含 `vue-tsc --noEmit` 类型检查）外，可按改动范围运行对应的定向检查脚本：

| 脚本 | 覆盖范围 |
| --- | --- |
| `node scripts/check-platform-design.mjs` | 浅色与海军蓝双主题精确色板、字号/字重 token 检查 |
| `node scripts/check-platform-shell.mjs` | 三区外壳、导航、面包屑、工作空间切换与无溢出布局 |
| `node scripts/check-shared-layout-styles.mjs` | 三层共享布局样式、变量一致性与间距断言 |
| `node scripts/check-qa-unified-workbench.mjs` / `check-qa-reading.mjs` | 统一问答工作台、队列、阅读排版与上下文隔离 |
| `node scripts/check-workshop-filters.mjs` / `check-source-sync.mjs` | Workshop 筛选/控件交互与数据源同步状态检查 |
| `npm run shot -- <路由>` | 启动 dev/preview 服务后执行 1920×1080 与 2560×1440 双分辨率截图及布局/字体一屏检查 |
