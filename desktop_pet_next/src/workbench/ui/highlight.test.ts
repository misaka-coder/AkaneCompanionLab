import { describe, expect, it } from "vitest";
import { codeLanguage, highlightCode } from "./highlight";
describe("bounded, explicit source highlighting", () => {
  it("uses declared languages or filenames and preserves escaped code", () => {
    expect(codeLanguage('F:/src/main.py')).toBe('python');
    expect(codeLanguage('F:/My Project/my script.py')).toBe('python');
    expect(codeLanguage('pwsh')).toBe('powershell');
    expect(codeLanguage('ts')).toBe('typescript');
    expect(highlightCode('def hello():\n    return "<script>"', 'python')).toContain('hljs-keyword');
    expect(highlightCode('<script>alert(1)</script>', 'html')).not.toContain('<script>');
    expect(highlightCode('a < b && c > d', 'unknown')).toBe('a &lt; b &amp;&amp; c &gt; d');
  });
  it("keeps the full large body while limiting grammar work", () => {
    const body = 'const a = 1;\n'.repeat(10000) + '<script>tail</script>';
    const html = highlightCode(body, 'javascript');
    expect(html).toContain('hljs-keyword');
    expect(html).toContain('&lt;script&gt;tail&lt;/script&gt;');
    expect(html.match(/const a/g)!.length).toBeGreaterThan(7000);
  });
  it('preserves +/- and escapes text in fenced diff additions and deletions', () => {
    const html = highlightCode('-old\n+<new>', 'diff');
    expect(html).toContain('class="hljs-deletion">-old');
    expect(html).toContain('class="hljs-addition">+&lt;new&gt;');
  });
});
