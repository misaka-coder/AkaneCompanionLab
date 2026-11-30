import { createSSRApp } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { describe, expect, it } from 'vitest';
import CodeBlock from './CodeBlock.vue';

describe('V10 code reading retains source boundaries', () => {
  it('uses explicit highlighter, independent line numbers, and escaped source', async () => {
    const html = await renderToString(createSSRApp(CodeBlock, { text: 'const x = "<img>";\n// second\n', language: 'js', numbered: true }));
    expect(html).toContain('hljs-keyword'); expect(html).toContain('&lt;img&gt;');
    expect(html).not.toContain('<img>');
    expect(html).toMatch(/code-line-numbers[^>]*>1\n2<\/pre>/);
  });
  it('retains all large-body text beyond highlighting budget and no fabricated language', async () => {
    const text = 'unknown < source\n'.repeat(4000) + '<script>tail</script>';
    const html = await renderToString(createSSRApp(CodeBlock, { text, language: 'unknown' }));
    expect(html).not.toContain('hljs-');
    expect(html).not.toContain('code-line-numbers');
    expect(html.match(/unknown &lt; source/g)?.length).toBe(4000);
    expect(html).toContain('&lt;script&gt;tail&lt;/script&gt;');
  });
});
