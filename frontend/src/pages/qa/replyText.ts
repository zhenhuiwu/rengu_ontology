export type ReplyInline = { kind: 'text' | 'strong' | 'code' | 'link'; text: string; href?: string };
export type ReplyBlock = { kind: 'paragraph' | 'heading' | 'code' | 'list'; text?: string; ordered?: boolean; items?: { text:string; ordinal?:number }[] };

export function replyInline(value: string): ReplyInline[] {
  const parts: ReplyInline[] = [];
  const pattern = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\(([^\s)]+)\)/g;
  let offset = 0;
  for (const match of value.matchAll(pattern)) {
    const index = match.index!;
    if (index > offset) parts.push({ kind: 'text', text: value.slice(offset, index) });
    if (match[1]) parts.push({ kind: 'code', text: match[1] });
    else if (match[2]) parts.push({ kind: 'strong', text: match[2] });
    else if (/^https?:\/\//i.test(match[4]) || /^\/(?!\/)/.test(match[4]) || /^#[\w-]+$/.test(match[4])) {
      parts.push({ kind: 'link', text: match[3], href: match[4] });
    } else parts.push({ kind: 'text', text: match[0] });
    offset = index + match[0].length;
  }
  if (offset < value.length) parts.push({ kind: 'text', text: value.slice(offset) });
  return parts;
}

export function replyBlocks(value: string): ReplyBlock[] {
  const blocks: ReplyBlock[] = [];
  let paragraph: string[] = [], code: string[] | null = null;
  function flush() {
    if (paragraph.length) blocks.push({ kind: 'paragraph', text: paragraph.join('\n') });
    paragraph = [];
  }
  for (const line of value.replace(/\r\n?/g, '\n').split('\n')) {
    if (/^\s*```/.test(line)) {
      flush();
      if (code) { blocks.push({ kind: 'code', text: code.join('\n') }); code = null; }
      else code = [];
      continue;
    }
    if (code) { code.push(line); continue; }
    if (!line.trim()) { flush(); continue; }
    const heading = /^\s{0,3}#{1,6}\s+(.+)$/.exec(line);
    if (heading) { flush(); blocks.push({ kind: 'heading', text: heading[1] }); continue; }
    const item = /^(?:([-*+])|(\d{1,9})[.)])\s+(.+)$/.exec(line);
    if (item) {
      flush();
      const ordered = !!item[2], last = blocks[blocks.length - 1];
      const entry = { text:item[3], ...(ordered ? {ordinal:Number(item[2])} : {}) };
      if (last?.kind === 'list' && last.ordered === ordered) last.items!.push(entry);
      else blocks.push({ kind: 'list', ordered, items: [entry] });
      continue;
    }
    paragraph.push(line);
  }
  flush();
  if (code) blocks.push({ kind: 'code', text: code.join('\n') });
  return blocks;
}
