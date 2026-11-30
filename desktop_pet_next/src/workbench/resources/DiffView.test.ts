import { createSSRApp } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { describe, expect, it } from 'vitest';
import DiffView from './DiffView.vue';

describe('V10 diff retains production data boundaries', () => {
  it('escapes real paths and content while retaining counts, both line numbers and truncation', async () => {
    const html = await renderToString(createSSRApp(DiffView, { text: '', truncated: true, sections: [
      { label: '未暂存', text: '--- a/<script>.ts\n+++ b/<script>.ts\n@@ -12 +13 @@\n-old\n+<img onerror=alert(1)>\n' },
      { label: '已暂存', text: '?? untracked.txt' },
    ] }));
    expect(html).toContain('&lt;script&gt;.ts');
    expect(html).toContain('&lt;img onerror=alert(1)&gt;');
    expect(html).not.toMatch(/<(script|img)[ >]/);
    expect(html).toMatch(/diff-add-count[^>]*>\+1</);
    expect(html).toMatch(/diff-remove-count[^>]*>−1</);
    expect(html).toMatch(/diff-line-number[^>]*>12</);
    expect(html).toMatch(/diff-line-number[^>]*>13</);
    expect(html).toContain('未暂存'); expect(html).toContain('已暂存');
    expect(html).toContain('?? untracked.txt');
    expect(html).toContain('增删数仅覆盖当前预览');
  });
  it('keeps an honest empty state without manufacturing files or counts', async () => {
    const html = await renderToString(createSSRApp(DiffView, { text: '' }));
    expect(html).toContain('暂无差异');
    expect(html).not.toContain('diff-add-count');
  });
});
