<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { createFromWorkbench, type WorkshopOrigin } from '@/api/qaPages';
import { currentApiContext } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { qaWriteReal } from '../qaFallback';
import { errText } from '../useQaSession';

const props = defineProps<{ origin: WorkshopOrigin }>();
const app = useAppStore(), auth = useAuthStore(), route = useRoute(), router = useRouter();
const { readonly } = useReadonly();
const saving = ref(false);
let mounted = true;
onBeforeUnmount(() => { mounted = false; });
const enabled = computed(() => qaWriteReal.value && !readonly.value && (
  app.workspace?.role === 'owner' || app.workspace?.role === 'editor'
    && ['manage', 'view'].includes(auth.user?.functionPermissions?.['qa-pages'] || '')
));
function context() {
  return JSON.stringify([route.fullPath, currentApiContext(), auth.user?.code, props.origin]);
}
async function create() {
  if (!enabled.value || saving.value) return;
  const start = context();
  saving.value = true;
  try {
    const result = await createFromWorkbench(props.origin);
    if (mounted && start === context()) {
      await router.push({ name: 'qa-pages', query: { ontology: app.ontologyId, workshop: result.id } });
    }
  } catch (cause) {
    if (mounted && start === context()) message.error(errText(cause));
  } finally {
    saving.value = false;
  }
}
</script>
<template>
  <a-button v-if="enabled" size="small" :loading="saving" @click="create">生成操作页</a-button>
</template>
