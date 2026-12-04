// Safe Markdown subset for chat replies (FLG-011). The parser returns plain data;
// the renderer builds React elements from it, so text is always escaped and raw
// HTML is shown literally, never interpreted. Links are displayed, never followed.

export type Inline = {type: 'text' | 'code' | 'strong' | 'em'; text: string} | {type: 'link'; text: string; url: string};

const UNSAFE_LINK_SCHEME = /^\s*(javascript|vbscript|data|file):/i;

export function safeLinkDisplay(url: string): string {
  const cleaned = url.replace(/[\u0000-\u001f\u007f]/g, '').trim();
  if (UNSAFE_LINK_SCHEME.test(cleaned)) return 'unsafe link scheme blocked';
  return cleaned;
}
export type Block =
  | {type: 'paragraph'; lines: Inline[][]}
  | {type: 'heading'; level: number; inlines: Inline[]}
  | {type: 'list'; ordered: boolean; start: number; items: Inline[][]}
  | {type: 'quote'; lines: Inline[][]}
  | {type: 'code'; lang: string; text: string}
  | {type: 'rule'};

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*|__[^_\n]+__)|(\*[^*\s][^*\n]*\*)|(\[[^\]\n]+\]\([^)\s]+\))/g;

export function inlines(text: string): Inline[] {
  const out: Inline[] = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    const at = match.index ?? 0;
    if (at > last) out.push({type: 'text', text: text.slice(last, at)});
    const token = match[0];
    if (match[1]) out.push({type: 'code', text: token.slice(1, -1)});
    else if (match[2]) out.push({type: 'strong', text: token.slice(2, -2)});
    else if (match[3]) out.push({type: 'em', text: token.slice(1, -1)});
    else {
      const close = token.indexOf('](');
      out.push({type: 'link', text: token.slice(1, close), url: token.slice(close + 2, -1)});
    }
    last = at + token.length;
  }
  if (last < text.length) out.push({type: 'text', text: text.slice(last)});
  return out;
}

const UNORDERED = /^\s{0,3}[-*+]\s+(.*)$/;
const ORDERED = /^\s{0,3}(\d{1,9})[.)]\s+(.*)$/;

export function parse(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {i++; continue;}
    const fence = /^\s{0,3}(```|~~~)\s*([\w+-]*)\s*$/.exec(line);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++]);
      i++;  // closing fence (or end of reply while streaming)
      blocks.push({type: 'code', lang: fence[2], text: body.join('\n')});
      continue;
    }
    const heading = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (heading) {blocks.push({type: 'heading', level: heading[1].length, inlines: inlines(heading[2])}); i++; continue;}
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {blocks.push({type: 'rule'}); i++; continue;}
    if (/^\s{0,3}>/.test(line)) {
      const quote: Inline[][] = [];
      while (i < lines.length && /^\s{0,3}>/.test(lines[i])) quote.push(inlines(lines[i++].replace(/^\s{0,3}>\s?/, '')));
      blocks.push({type: 'quote', lines: quote});
      continue;
    }
    const ordered = ORDERED.exec(line);
    if (ordered || UNORDERED.test(line)) {
      const pattern = ordered ? ORDERED : UNORDERED;
      const items: Inline[][] = [];
      while (i < lines.length && pattern.test(lines[i])) {
        const m = pattern.exec(lines[i++])!;
        let text = ordered ? m[2] : m[1];
        // Indented continuation lines belong to the item.
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !UNORDERED.test(lines[i]) && !ORDERED.test(lines[i])) text += ' ' + lines[i++].trim();
        items.push(inlines(text));
      }
      blocks.push({type: 'list', ordered: !!ordered, start: ordered ? Number(ordered[1]) : 1, items});
      continue;
    }
    const paragraph: Inline[][] = [];
    while (i < lines.length && lines[i].trim() && !/^\s{0,3}(```|~~~|#{1,6}\s|>)/.test(lines[i]) && !UNORDERED.test(lines[i]) && !ORDERED.test(lines[i])) {
      paragraph.push(inlines(lines[i++]));
    }
    if (paragraph.length) blocks.push({type: 'paragraph', lines: paragraph});
    else {blocks.push({type: 'paragraph', lines: [inlines(line)]}); i++;}
  }
  return blocks;
}
