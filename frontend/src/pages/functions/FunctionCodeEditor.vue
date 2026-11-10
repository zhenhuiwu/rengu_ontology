<script setup lang="ts">
import { computed, ref } from 'vue';
const model = defineModel<string>({ required: true });
defineProps<{ disabled?: boolean }>();
const area = ref<HTMLTextAreaElement>();
const gutter = ref<HTMLElement>();
const lines = computed(() => Math.max(model.value.split('\n').length, 1));
function sync() { if (gutter.value && area.value) gutter.value.scrollTop = area.value.scrollTop; }
function onInput(event: Event) { model.value = (event.target as HTMLTextAreaElement).value; }
function onKey(event: KeyboardEvent) {
  if (event.key !== 'Tab' || event.currentTarget !== area.value) return;
  event.preventDefault();
  const el = area.value;
  const start = el.selectionStart, end = el.selectionEnd;
  const insert = '    ';
  model.value = model.value.slice(0, start) + insert + model.value.slice(end);
  requestAnimationFrame(() => { el.selectionStart = el.selectionEnd = start + insert.length; });
}
</script>

<template>
  <div class="fn-code">
    <div ref="gutter" class="fn-code-gutter num" aria-hidden="true"><span v-for="n in lines" :key="n">{{ n }}</span></div>
    <textarea ref="area" class="num" :value="model" :disabled="disabled" spellcheck="false" wrap="off" aria-label="函数代码" @input="onInput" @keydown="onKey" @scroll="sync" />
  </div>
</template>

<style scoped>
.fn-code { display: grid; grid-template-columns: 44px minmax(0, 1fr); min-height: 280px; border: var(--border); border-radius: var(--radius); background: var(--g2); overflow: hidden; }
.fn-code:focus-within { outline: 2px solid var(--brand); outline-offset: 2px; }
.fn-code-gutter { overflow: hidden; padding: 12px 8px 12px 0; border-right: var(--border); color: var(--c-3); font-size: var(--fs-12); line-height: 24px; text-align: right; user-select: none; }
.fn-code-gutter span { display: block; }
textarea { box-sizing: border-box; width: 100%; min-height: 280px; margin: 0; padding: 12px 16px; border: 0; resize: vertical; background: transparent; color: var(--c-1); font-family: ui-monospace, Menlo, Consolas, monospace; font-size: var(--fs-14); line-height: 24px; outline: none; }
textarea:disabled { color: var(--c-2); cursor: not-allowed; }
</style>
