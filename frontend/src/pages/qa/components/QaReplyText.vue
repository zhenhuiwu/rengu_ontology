<script setup lang="ts">
import { computed } from 'vue';
import { replyBlocks, replyInline } from '../replyText';

const props = defineProps<{ text: string }>();
const blocks = computed(() => replyBlocks(props.text));
</script>

<template>
  <div class="qa-reply-text">
    <template v-for="(block, index) in blocks" :key="index">
      <pre v-if="block.kind==='code'" class="reply-code"><code>{{ block.text }}</code></pre>
      <component :is="block.ordered ? 'ol' : 'ul'" v-else-if="block.kind==='list'" class="reply-list">
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex" :value="item.ordinal"><template v-for="(part, partIndex) in replyInline(item.text)" :key="partIndex"><strong v-if="part.kind==='strong'">{{ part.text }}</strong><code v-else-if="part.kind==='code'">{{ part.text }}</code><a v-else-if="part.kind==='link'" :href="part.href" rel="noopener noreferrer">{{ part.text }}</a><span v-else>{{ part.text }}</span></template></li>
      </component>
      <component :is="block.kind==='heading' ? 'h4' : 'p'" v-else :class="{ 'reply-heading':block.kind==='heading' }"><template v-for="(part, partIndex) in replyInline(block.text || '')" :key="partIndex"><strong v-if="part.kind==='strong'">{{ part.text }}</strong><code v-else-if="part.kind==='code'">{{ part.text }}</code><a v-else-if="part.kind==='link'" :href="part.href" rel="noopener noreferrer">{{ part.text }}</a><span v-else>{{ part.text }}</span></template></component>
    </template>
  </div>
</template>

<style scoped>
.qa-reply-text { min-width: 0; font-size: var(--font-body, 13px); line-height: 1.7; font-weight: 400; overflow-wrap: anywhere; }
.qa-reply-text p { margin: 0 0 10px; white-space: pre-wrap; }
.qa-reply-text p:last-child, .qa-reply-text > :last-child { margin-bottom: 0; }
.qa-reply-text strong, .reply-heading { font-weight: 500; }
.reply-heading { color: var(--text-1); font-size: inherit; line-height: 1.7; margin: 14px 0 6px; }
.reply-heading:first-child { margin-top: 0; }
.reply-list { margin: 8px 0 12px; padding-left: 20px; }
.reply-list li { padding-left: 2px; margin: 3px 0; white-space: pre-wrap; }
.qa-reply-text code { border-radius: 3px; padding: 1px 4px; font-size: .92em; background: var(--surface-subtle, var(--g3)); font-family: ui-monospace, Consolas, monospace; }
.reply-code { max-width: 100%; overflow: auto; padding: 12px 14px; margin: 10px 0; border: 1px solid var(--line-subtle, var(--g5)); border-radius: 6px; background: var(--surface-subtle, var(--g3)); white-space: pre; }
.reply-code code { padding: 0; background: transparent; }
.qa-reply-text a { color: var(--brand); text-decoration: underline; text-underline-offset: 3px; }
</style>
