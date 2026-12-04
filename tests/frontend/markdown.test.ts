import test from 'node:test';
import assert from 'node:assert/strict';
import {parse, inlines} from '../../apps/desktop/src/markdown.ts';

test('chat Markdown covers headings, lists, code, quotes and inline styles', () => {
  const blocks = parse('# Plan\n\nIntro with **bold**, *em* and `code`.\nSecond line\n\n- one\n- two\n  continued\n\n3. three\n4. four\n\n> quoted\n\n```py\nprint("<b>")\n```\n\n---');
  assert.deepEqual(blocks.map(b => b.type), ['heading', 'paragraph', 'list', 'list', 'quote', 'code', 'rule']);
  assert.deepEqual(blocks[0], {type: 'heading', level: 1, inlines: [{type: 'text', text: 'Plan'}]});
  const para = blocks[1] as {type: 'paragraph'; lines: unknown[][]};
  assert.equal(para.lines.length, 2);
  assert.deepEqual(para.lines[0].map((i: any) => i.type), ['text', 'strong', 'text', 'em', 'text', 'code', 'text']);
  const list = blocks[2] as any;
  assert.equal(list.ordered, false); assert.equal(list.items.length, 2); assert.equal(list.items[1][0].text, 'two continued');
  const ordered = blocks[3] as any;
  assert.equal(ordered.ordered, true); assert.equal(ordered.start, 3);
  assert.deepEqual(blocks[5], {type: 'code', lang: 'py', text: 'print("<b>")'});
});

test('raw HTML stays literal text and links are data, never markup', () => {
  const [para] = parse('<img src=x onerror=alert(1)> [site](javascript:alert(1)) <script>x</script>') as any[];
  const kinds = para.lines[0].map((i: any) => i.type);
  assert.deepEqual(kinds, ['text', 'link', 'text']);
  assert.equal(para.lines[0][0].text, '<img src=x onerror=alert(1)> ');
  // The URL is plain data shown next to its label; the renderer never makes it clickable.
  assert.equal(para.lines[0][1].type, 'link'); assert.ok(para.lines[0][1].url.startsWith('javascript:'));
  assert.ok(para.lines[0][2].text.includes('<script>x</script>'));
  assert.deepEqual(inlines('a * b * c'), [{type: 'text', text: 'a * b * c'}]);
});

test('an unfinished code block while streaming still renders as code', () => {
  const blocks = parse('Here:\n```\nline 1\nline 2');
  assert.deepEqual(blocks.map(b => b.type), ['paragraph', 'code']);
  assert.equal((blocks[1] as any).text, 'line 1\nline 2');
});
