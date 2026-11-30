<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef } from 'vue';
import { CheckOutlined, CopyOutlined } from '@ant-design/icons-vue';
import { replyBlocks, replyInline } from '../replyText';

const props = defineProps<{ text: string }>();

const blocks = computed(() => replyBlocks(props.text));

const codeLangs = computed(() => {
  const langs: string[] = [];
  let open = false;
  for (const line of props.text.replace(/\r\n?/g, '\n').split('\n')) {
    const m = /^\s*```(.*)$/.exec(line);
    if (m) {
      if (!open) {
        langs.push(m[1].trim().split(/\s+/)[0] || '');
        open = true;
      } else {
        open = false;
      }
    }
  }
  return langs;
});

const codeLangByBlockIndex = computed(() => {
  const map: Record<number, string> = {};
  let codeIdx = 0;
  blocks.value.forEach((b, idx) => {
    if (b.kind === 'code') {
      map[idx] = codeLangs.value[codeIdx++] || '';
    }
  });
  return map;
});

const copiedKey = shallowRef('');
let copyTimer: ReturnType<typeof setTimeout> | undefined;

onBeforeUnmount(() => {
  if (copyTimer !== undefined) clearTimeout(copyTimer);
});

function plainCellText(cell: string): string {
  return replyInline(cell)
    .map(p => p.text)
    .join('')
    .replace(/[\t\r\n]+/g, ' ')
    .trim();
}

async function copyText(content: string, key: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(content);
    } else {
      const ta = document.createElement('textarea');
      ta.value = content;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    copiedKey.value = key;
    if (copyTimer !== undefined) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = '';
    }, 1800);
  } catch {
    /* Clipboard unavailable in restricted context */
  }
}

function copyCode(text: string | undefined, idx: number) {
  void copyText(text ?? '', `code-${idx}`);
}

function copyTableTsv(headers: string[], rows: string[][] | undefined, idx: number) {
  const lines = [
    headers.map(plainCellText).join('\t'),
    ...(rows ?? []).map(row => row.map(plainCellText).join('\t')),
  ];
  void copyText(lines.join('\n'), `table-${idx}`);
}
</script>

<template>
  <div class="qa-reply-text">
    <template v-for="(block, index) in blocks" :key="index">
      <div v-if="block.kind === 'code'" class="reply-code-shell">
        <div class="reply-block-bar">
          <span class="reply-block-label">{{ codeLangByBlockIndex[index] || '代码' }}</span>
          <button
            type="button"
            class="reply-copy-btn"
            :class="{ copied: copiedKey === `code-${index}` }"
            :aria-label="copiedKey === `code-${index}` ? '已复制代码' : '复制代码'"
            @click="copyCode(block.text, index)"
          >
            <CheckOutlined v-if="copiedKey === `code-${index}`" aria-hidden="true" />
            <CopyOutlined v-else aria-hidden="true" />
            <span>{{ copiedKey === `code-${index}` ? '已复制' : '复制' }}</span>
          </button>
        </div>
        <pre class="reply-code"><code>{{ block.text }}</code></pre>
      </div>
      <div v-else-if="block.kind === 'table' && block.headers?.length" class="reply-table-shell">
        <div class="reply-block-bar">
          <span class="reply-block-label num">{{ (block.rows?.length ?? 0) }} 行</span>
          <button
            type="button"
            class="reply-copy-btn"
            :class="{ copied: copiedKey === `table-${index}` }"
            :aria-label="copiedKey === `table-${index}` ? '已复制表格' : '复制表格为 TSV'"
            @click="copyTableTsv(block.headers, block.rows, index)"
          >
            <CheckOutlined v-if="copiedKey === `table-${index}`" aria-hidden="true" />
            <CopyOutlined v-else aria-hidden="true" />
            <span>{{ copiedKey === `table-${index}` ? '已复制' : '复制表格' }}</span>
          </button>
        </div>
        <div class="reply-table-wrap">
          <table class="reply-table">
            <thead>
              <tr>
                <th v-for="(head, hIdx) in block.headers" :key="hIdx">
                  <template v-for="(part, partIndex) in replyInline(head)" :key="partIndex">
                    <strong v-if="part.kind === 'strong'">{{ part.text }}</strong>
                    <code v-else-if="part.kind === 'code'">{{ part.text }}</code>
                    <a v-else-if="part.kind === 'link'" :href="part.href" rel="noopener noreferrer">{{ part.text }}</a>
                    <span v-else>{{ part.text }}</span>
                  </template>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rIdx) in block.rows ?? []" :key="rIdx">
                <td v-for="(cell, cIdx) in row" :key="cIdx">
                  <template v-for="(part, partIndex) in replyInline(cell)" :key="partIndex">
                    <strong v-if="part.kind === 'strong'">{{ part.text }}</strong>
                    <code v-else-if="part.kind === 'code'">{{ part.text }}</code>
                    <a v-else-if="part.kind === 'link'" :href="part.href" rel="noopener noreferrer">{{ part.text }}</a>
                    <span v-else>{{ part.text }}</span>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <component :is="block.ordered ? 'ol' : 'ul'" v-else-if="block.kind === 'list'" class="reply-list">
        <li v-for="(item, itemIndex) in block.items" :key="itemIndex" :value="item.ordinal"><template v-for="(part, partIndex) in replyInline(item.text)" :key="partIndex"><strong v-if="part.kind === 'strong'">{{ part.text }}</strong><code v-else-if="part.kind === 'code'">{{ part.text }}</code><a v-else-if="part.kind === 'link'" :href="part.href" rel="noopener noreferrer">{{ part.text }}</a><span v-else>{{ part.text }}</span></template></li>
      </component>
      <component :is="block.kind === 'heading' ? 'h4' : 'p'" v-else :class="{ 'reply-heading': block.kind === 'heading' }"><template v-for="(part, partIndex) in replyInline(block.text || '')" :key="partIndex"><strong v-if="part.kind === 'strong'">{{ part.text }}</strong><code v-else-if="part.kind === 'code'">{{ part.text }}</code><a v-else-if="part.kind === 'link'" :href="part.href" rel="noopener noreferrer">{{ part.text }}</a><span v-else>{{ part.text }}</span></template></component>
    </template>
  </div>
</template>

<style scoped>
.qa-reply-text { min-width: 0; color: var(--text-1); font-size: var(--font-body, 14px); line-height: 1.72; font-weight: 400; overflow-wrap: anywhere; }
.qa-reply-text p { margin: 0 0 10px; white-space: pre-wrap; }
.qa-reply-text p:last-child, .qa-reply-text > :last-child { margin-bottom: 0; }
.qa-reply-text strong, .reply-heading { font-weight: 600; color: var(--text-1); }
.reply-heading { color: var(--text-1); font-size: inherit; line-height: 1.7; margin: 16px 0 6px; }
.reply-heading:first-child { margin-top: 0; }
.reply-list { margin: 8px 0 12px; padding-left: 20px; }
.reply-list li { padding-left: 2px; margin: 4px 0; white-space: pre-wrap; }
.reply-list li::marker { color: var(--text-3); }
.qa-reply-text code { border-radius: 4px; padding: 1px 4px; font-size: .9em; background: var(--soft-chip-bg); border: 1px solid var(--divider-subtle); font-family: var(--font-mono); }

.reply-code-shell,
.reply-table-shell {
  max-width: 100%;
  margin: 12px 0;
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  border-radius: 8px;
  background: var(--surface-subtle, var(--g2));
  overflow: hidden;
}

.reply-block-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 30px;
  padding: 4px 10px 4px 12px;
  border-bottom: 1px solid var(--divider-subtle, var(--line-subtle));
  background: var(--table-head-bg, var(--g2));
}

.reply-block-label {
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
  font-family: var(--font-mono);
  text-transform: uppercase;
  letter-spacing: 0.02em;
}

.reply-copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--font-caption, 12px);
  line-height: 18px;
  cursor: pointer;
  transition: color 0.14s ease, background-color 0.14s ease, border-color 0.14s ease;
}

.reply-copy-btn:hover {
  color: var(--brand-chip-text, var(--brand));
  background: var(--soft-chip-bg);
}

.reply-copy-btn.copied {
  color: var(--success);
}

.reply-code {
  max-width: 100%;
  overflow: auto;
  padding: 12px 14px;
  margin: 0;
  border: 0;
  background: transparent;
  white-space: pre;
}

.reply-code code { padding: 0; background: transparent; border: 0; }

.reply-table-wrap {
  max-width: 100%;
  overflow-x: auto;
  background: var(--surface-panel, var(--g1));
}

.reply-table { width: 100%; border-collapse: collapse; font-size: var(--font-secondary, 13px); line-height: 1.6; font-variant-numeric: tabular-nums; }
.reply-table th, .reply-table td { padding: 8px 12px; text-align: left; border-bottom: 1px solid var(--divider-subtle); vertical-align: top; }
.reply-table th { background: var(--table-head-bg); color: var(--text-2); font-weight: 600; white-space: nowrap; }
.reply-table tbody tr:last-child td { border-bottom: none; }
.qa-reply-text a { color: var(--brand-text); text-decoration: underline; text-underline-offset: 3px; }
</style>
