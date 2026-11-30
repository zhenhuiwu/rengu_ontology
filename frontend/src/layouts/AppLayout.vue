<script setup lang="ts">
/**
 * 公共布局：顶栏 + 左侧两级导航 + 面包屑/页面标题 + 页面主体。
 * 整页占满视口，页面主体分配剩余空间；列表按实际可用高度分页。
 * 各页面负责分区和布局收缩，完整内容通过原详情及编辑入口访问。
 * DetailDrawer / ConfirmActionModal 全站各挂一个。
 */
import { computed, watch, ref, onMounted, onBeforeUnmount } from 'vue';
import { useRoute } from 'vue-router';
import { message } from 'ant-design-vue';
import { MenuOutlined } from '@ant-design/icons-vue';
import TopBar from './TopBar.vue';
import SideNav from './SideNav.vue';
import PageHeader from '@/components/PageHeader.vue';
import DetailDrawer from '@/components/DetailDrawer.vue';
import ConfirmActionModal from '@/components/ConfirmActionModal.vue';
import CommandPalette from '@/components/CommandPalette.vue';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { PAGES } from '@/nav';
import VersionBanner from '@/components/VersionBanner.vue';
import PreviewBanner from '@/components/PreviewBanner.vue';
import PreviewScope from '@/components/PreviewScope.vue';
import BuildAssistant from '@/components/BuildAssistant.vue';
import { assistantCurrentDefinition, clearAssistantPrefill } from '@/api/assistant';

const route = useRoute();
const app = useAppStore();
const auth = useAuthStore();
const workspaceKey = computed(() => app.workspaceEpoch);
const workbench = computed(() => route.name === 'qa-workbench');
const navigationCollapsed = ref(true), navigationDrawer = ref(false), compactWorkbench = ref(false);
const paletteOpen = ref(false);
const navigationTrigger = ref<{ focus: () => void }>();
let returnNavigationFocus = false;
function closeWorkbenchNavigation() { if (navigationDrawer.value) returnNavigationFocus = true; navigationDrawer.value = false; }
function afterNavigationChange(open: boolean) {
  if (open || !returnNavigationFocus) return;
  returnNavigationFocus = false;
  if (!navigationDrawer.value && compactWorkbench.value) navigationTrigger.value?.focus();
}
function updateWorkbenchLayout() { compactWorkbench.value = window.innerWidth < 1100; }
function toggleWorkbenchNavigation() {
  if (compactWorkbench.value) { returnNavigationFocus = false; navigationDrawer.value = true; }
  else navigationCollapsed.value = !navigationCollapsed.value;
}
onMounted(() => { updateWorkbenchLayout(); window.addEventListener('resize', updateWorkbenchLayout); });
onBeforeUnmount(() => window.removeEventListener('resize', updateWorkbenchLayout));
watch(() => route.path, () => { returnNavigationFocus = false; navigationDrawer.value = false; });
watch(compactWorkbench, compact => { if (!compact) { navigationDrawer.value = false; returnNavigationFocus = false; } });
const definitionRefresh = ref(0);
function refreshDefinition(event: Event) {
  const detail = (event as CustomEvent).detail;
  if (detail?.ontologyId && String(detail.ontologyId) !== app.ontologyId) return;
  if (detail?.path !== route.fullPath && !(detail?.all && page.value?.area.key === 'build')) return;
  const current = assistantCurrentDefinition();
  if (current?.blocked) {
    message.info('构建结果已保存。当前页面有进行中的编辑，完成编辑后可重新打开查看最新定义。');
    return;
  }
  if (detail?.all && !current) return;
  definitionRefresh.value++;
}
onMounted(() => window.addEventListener('assistant-definition-saved', refreshDefinition));
onBeforeUnmount(() => window.removeEventListener('assistant-definition-saved', refreshDefinition));
watch(workspaceKey, () => clearAssistantPrefill());
const page = computed(() => PAGES.find((p) => p.key === route.meta.navKey));
const showBuildAssistant = computed(() => route.name !== 'workspaces' && auth.canBuildOntology && app.can('build') && !app.workspaceLoading && !app.workspaceError);
watch(showBuildAssistant, visible => { if (!visible) app.setAssistantOpen(false); });
watch(workbench, (isWorkbench, wasWorkbench) => {
  if (isWorkbench && !wasWorkbench && app.assistantOpen && !app.assistantConversationRequest) {
    app.setAssistantOpen(false);
  }
});
const title = computed(() => (route.meta.title as string) ?? page.value?.title ?? '');
const crumbs = computed(() => {
  if (route.meta.crumbs) return route.meta.crumbs as { title: string; to?: string }[];
  if (!page.value) return [{ title: '首页' }];
  return [{ title: page.value.area.title }, { title: page.value.module.title }, { title: title.value }];
});
</script>

<template>
  <div class="app">
    <TopBar @open-search="paletteOpen = true" />
    <VersionBanner v-if="!app.workspaceError && route.name !== 'workspaces'" />
    <PreviewBanner v-if="!app.workspaceError && route.name !== 'workspaces'" />
    <div class="app-main">
      <SideNav v-if="route.name !== 'workspaces' && !compactWorkbench && (!workbench || !navigationCollapsed)" />
      <main class="app-content">
        <PageHeader :crumbs="crumbs" :title="title">
          <template #extra><a-button v-if="route.name !== 'workspaces' && (workbench || compactWorkbench)" ref="navigationTrigger" type="text" size="small" class="navigation-toggle" aria-label="切换业务导航" :aria-expanded="compactWorkbench ? navigationDrawer : !navigationCollapsed" :title="compactWorkbench ? '业务导航' : navigationCollapsed ? '展开导航' : '收起导航'" @click="toggleWorkbenchNavigation"><MenuOutlined aria-hidden="true" /></a-button><PreviewScope /><div id="page-extra" class="page-extra" /></template>
        </PageHeader>
        <div class="page-body">
          <div v-if="app.workspaceLoading" class="panel workspace-skeleton" aria-busy="true" aria-label="正在加载本体工作空间">
            <a-skeleton active :paragraph="{ rows: 6 }" />
          </div>
          <a-result v-else-if="app.workspaceError && route.name !== 'workspaces'" status="error" title="无法进入本体工作空间" :sub-title="app.workspaceError">
            <template #extra><a-button type="primary" @click="$router.push({ name: 'workspaces' })">选择本体工作空间</a-button></template>
          </a-result>
          <router-view v-else :key="`${workspaceKey}:${definitionRefresh}`" />
        </div>
      </main>
      <div v-if="showBuildAssistant" class="app-assistant-dock" :class="{ 'dock-active': app.assistantOpen && !compactWorkbench }">
        <BuildAssistant :key="workspaceKey" />
      </div>
    </div>
    <a-drawer :open="route.name !== 'workspaces' && compactWorkbench && navigationDrawer" title="业务导航" width="260" :body-style="{ padding: 0, display: 'flex', minHeight: 0 }" @close="closeWorkbenchNavigation" @after-open-change="afterNavigationChange"><SideNav overlay class="sn-overlay" /></a-drawer>
    <CommandPalette v-model:open="paletteOpen" />
    <DetailDrawer v-if="!app.workspaceLoading && !app.workspaceError" :key="workspaceKey" />
    <ConfirmActionModal v-if="!app.workspaceLoading" :key="workspaceKey" />
  </div>
</template>

<style scoped>
.app { height: 100vh; height: 100dvh; display: flex; flex-direction: column; }
.app-main { flex: 1; min-height: 0; min-width: 0; display: flex; }
.app-content { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; }
.workspace-skeleton { flex: 1; padding: 24px; }
.page-extra { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; min-width: 0; }
.page-body { flex: 1; min-height: 0; min-width: 0; padding: var(--gap); display: flex; flex-direction: column; }
.navigation-toggle { width:28px;height:28px;padding:0;color:var(--text-3); }
.sn-overlay { width:100%;border:0; }
.app-assistant-dock { display: contents; }
@media (min-width: 1100px) {
  .app-assistant-dock.dock-active { display: flex; flex: none; height: 100%; min-height: 0; }
  .app-assistant-dock.dock-active :deep(.assistant:not(.maximized)) {
    position: relative;
    top: auto;
    right: auto;
    max-width: none;
    width: clamp(360px, 28vw, 420px);
    height: 100%;
    min-height: 0;
    flex: none;
    z-index: auto;
    border-left: 1px solid var(--line-subtle, var(--g5));
  }
  .app-assistant-dock.dock-active :deep(.assistant:not(.maximized) .assistant-panel) {
    width: 100%;
    height: 100%;
    border: 0;
    border-radius: 0;
    box-shadow: none;
  }
}
</style>
