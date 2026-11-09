import { computed } from 'vue';
import { useAppStore } from '@/stores/app';
import { RELEASES } from '@/api/releases';

export function formatDefinitionVersion(view: string | null, _working: string, _formal?: string, draft = false): string {
  if (view) return '本体历史快照（只读）';
  if (draft) return '草稿视图（未保存生效）';
  return '已保存生效';
}

export function useDefinitionVersion(draft: () => boolean = () => false) {
  const app = useAppStore();
  return computed(() => formatDefinitionVersion(app.viewVersion, app.ontologyVersion, RELEASES[0]?.ver, draft()));
}
