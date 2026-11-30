import { describe, expect, it } from "vitest";
import { createMarkdown, renderMarkdown } from "./markdown";

const count = (html: string, marker: string) => html.split(marker).length - 1;
describe("safe body Markdown", () => {
  it("escapes HTML, unsafe links and external images while retaining safe links", () => {
    const html = renderMarkdown('<script>alert(1)</script> <img src=x onerror=alert(1)>\n\n[x](javascript:alert(1)) [x](data:text/html,x) [x](file:///etc/passwd) ![x](https://example.test/a.png)\n\n[safe](https://example.test) [mail](mailto:x@example.test) [anchor](#one)');
    expect(html).not.toMatch(/<(?:script|img)\b|href="(?:javascript:|data:|file:)/);
    expect(html).toContain('&lt;script&gt;');
    expect(html).toContain('target="_blank" rel="noopener noreferrer"');
    expect(html).toContain('href="#one"');
  });
  it("renders all formula delimiters, display LaTeX copying and literal highlight", () => {
    const html = renderMarkdown('Inline $x^2$ and \\(a+b\\). ==important <b>==\n\n$$\n\\frac{1}{2}\n$$\n\n$$x+y$$');
    expect(count(html, 'class="katex"')).toBe(4);
    expect(count(html, 'class="md-equation"')).toBe(2);
    expect(html).toContain('<mark>important &lt;b&gt;</mark>');
    expect(html).toContain('data-copy-text="\\frac{1}{2}\n"');
  });
  it("keeps currencies and incomplete stream delimiters as readable text", () => {
    for (const text of ['$20 and $30', '$100$', '$20.00 to $30.00', '$x', '$$', '$$\nx^2', '==not closed', '\\(x', '$x$2', '\\$x\\$']) {
      const html = renderMarkdown(text);
      expect(html, text).not.toMatch(/class="(?:katex|md-math)|<mark>/);
    }
    expect(renderMarkdown('$2+3$')).toContain('class="katex"');
    expect(renderMarkdown('$x^2')).not.toContain('class="katex"');
    expect(renderMarkdown('$x^2$')).toContain('class="katex"');
  });
  it("does not parse math/highlight/aside inside code or link labels", () => {
    const html = renderMarkdown('`$x$ ==code== (code)`\n\n```js\nconst x = "$x$ ==code== (code)";\n```\n\n[$x$ ==link== (link)](https://example.test)\n\n    $$indented$$', true);
    expect(html).not.toMatch(/class="(?:katex|md-aside)|<mark>/);
    expect(html).toContain('hljs-keyword');
    expect(html).toContain('code-line-numbers');
  });
  it("enables narration only explicitly and excludes other inline tokens", () => {
    const text = '（微笑）正文 (aside) [（link）](https://example.test) `（code）` $f(x)$ ==（mark）==';
    expect(count(renderMarkdown(text, true), 'class="md-aside"')).toBe(2);
    expect(renderMarkdown(text)).not.toContain('class="md-aside"');
    expect(renderMarkdown(text, false)).not.toContain('class="md-aside"');
    expect(renderMarkdown('（<img src=x>）', true)).toContain('（&lt;img src=x&gt;）');
  });
  it("isolates errors and bounds formula expansion without trusted HTML or network content", () => {
    expect(renderMarkdown('$\\notacommand{<script>}$')).toContain('class="md-math-error"');
    expect(renderMarkdown('$\\notacommand{<script>}$')).toContain('&lt;script&gt;');
    const html = renderMarkdown('$\\href{javascript:alert(1)}{click}$ $\\includegraphics{https://example.test/x}$ $\\htmlClass{evil}{x}$');
    expect(html).not.toMatch(/<img\b|<a\b|class="evil"|href="javascript:/);
    expect(renderMarkdown('$\\def\\x{\\x}\\x$')).toContain('class="md-math-error"');
    expect(renderMarkdown('$$\n' + 'x'.repeat(16001) + '\n$$')).toContain('class="md-math-error"');
    renderMarkdown('$\\gdef\\foo{leaked}$');
    expect(renderMarkdown('$\\foo$')).toContain('class="md-math-error"');
  });
  it("keeps original code in copy attributes and never copies line numbers or formatted text", () => {
    const source = 'const x = "<img onerror=alert(1)> & \\"";\n// $x$ ==y== （z）\n';
    const html = renderMarkdown('```js\n' + source + '```', true);
    const escape = createMarkdown().utils.escapeHtml;
    expect(html).toContain(`data-copy-text="${escape(source)}"`);
    expect(html).toContain('aria-hidden="true">1\n2</pre>');
    expect(html).not.toContain('<img');
  });
  it("wraps tables for bounded keyboard-scrollable reading", () => {
    expect(renderMarkdown('| A | B |\n| - | - |\n| one | two |')).toContain('class="md-table" tabindex="0"');
  });
});
