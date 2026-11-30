import MarkdownIt from "markdown-it";
import katex from "katex";
import { highlightCode } from "./highlight";

/** Rendering only: never execute HTML, fetch images or mutate the source being copied. */
export function createMarkdown() {
  const md = new MarkdownIt({
    html: false, linkify: false, typographer: false, breaks: true,
    highlight: (code, language) => highlightCode(code, language),
  }).disable("image");
  const escape = md.utils.escapeHtml;
  md.validateLink = (value) => /^(https?:\/\/|mailto:|#)/i.test(value);
  const link = md.renderer.rules.link_open || ((tokens, index, options, _env, renderer) => renderer.renderToken(tokens, index, options));
  md.renderer.rules.link_open = (tokens, index, options, env, renderer) => {
    tokens[index].attrSet("target", "_blank");
    tokens[index].attrSet("rel", "noopener noreferrer");
    return link(tokens, index, options, env, renderer);
  };
  const copy = (text: string, label: string, className: string) =>
    `<button type="button" class="text-button ${className}" aria-label="${label}" data-copy-text="${escape(text)}">${label}</button>`;
  const fence = md.renderer.rules.fence!;
  md.renderer.rules.fence = (tokens, index, options, env, renderer) => {
    const source = tokens[index].content;
    const lines = Math.max(1, source.replace(/\n$/, "").split("\n").length);
    return `<div class="code-block"><div class="code-toolbar">${copy(source, "复制代码", "code-copy")}</div><div class="source-code"><pre class="code-line-numbers" aria-hidden="true">${Array.from({ length: lines }, (_, i) => i + 1).join("\n")}</pre>${fence(tokens, index, options, env, renderer)}</div></div>`;
  };
  md.renderer.rules.table_open = () => '<div class="md-table" tabindex="0" aria-label="表格，可横向滚动"><table>';
  md.renderer.rules.table_close = () => '</table></div>';

  function math(tex: string, display: boolean) {
    try {
      // Fresh options on every formula: macros cannot leak into subsequent messages.
      if (tex.length > 16000) throw new Error("Formula exceeds rendering budget");
      const html = katex.renderToString(tex, { displayMode: display, throwOnError: true,
        trust: false, strict: "error", maxExpand: 200, maxSize: 10, output: "htmlAndMathml" });
      return display
        ? `<section class="md-equation"><div class="md-equation-body" tabindex="0">${html}</div><div class="md-equation-tools">${copy(tex, "复制 LaTeX", "math-copy")}</div></section>`
        : `<span class="md-math">${html}</span>`;
    } catch {
      return `<${display ? 'div' : 'span'} class="md-math-error" title="公式未能解析，保留原始 LaTeX"><code>${escape(tex)}</code>${display ? copy(tex, "复制 LaTeX", "math-copy") : ''}</${display ? 'div' : 'span'}>`;
    }
  }
  md.inline.ruler.before("escape", "desk_math", (state, silent) => {
    const pos = state.pos, src = state.src;
    let open: string, close: string;
    if (src.startsWith('\\(', pos)) { open = '\\('; close = '\\)'; }
    else if (src[pos] === '$' && src[pos + 1] !== '$' && src[pos - 1] !== '$') { open = '$'; close = '$'; }
    else return false;
    if (state.linkLevel > 0) return false;
    let end = src.indexOf(close, pos + open.length);
    // A dollar preceded by an odd number of backslashes is escaped.
    while (end >= 0 && close === '$') {
      let slashes = 0;
      for (let at = end - 1; at >= 0 && src[at] === '\\'; at--) slashes++;
      if (slashes % 2 === 0) break;
      end = src.indexOf(close, end + 1);
    }
    if (end < 0 || end >= state.posMax) return false;
    const content = src.slice(pos + open.length, end);
    if (!content || content.length > 2000 || content.includes('\n') || /^\s|\s$/.test(content)) return false;
    // Currency is ordinary text; a digit-leading expression needs a math operator.
    if (open === '$' && ((/^\d/.test(content) && !/[=+^_\\]/.test(content)) || /\d/.test(src[end + 1] || '') || src[end + 1] === '$')) return false;
    if (!silent) state.push("desk_math", "", 0).content = content;
    state.pos = end + close.length;
    return true;
  });
  md.renderer.rules.desk_math = (tokens, index) => math(tokens[index].content, false);
  md.block.ruler.before("fence", "desk_math_block", (state, start, end, silent) => {
    if (state.sCount[start] - state.blkIndent >= 4) return false;
    const line = state.src.slice(state.bMarks[start] + state.tShift[start], state.eMarks[start]).trim();
    if (!line.startsWith('$$')) return false;
    let next = start, content: string;
    if (line.length > 4 && line.endsWith('$$')) content = line.slice(2, -2);
    else {
      if (line !== '$$') return false;
      next++;
      while (next < end && state.src.slice(state.bMarks[next] + state.tShift[next], state.eMarks[next]).trim() !== '$$') next++;
      if (next === end) return false; // Streamed, unclosed math stays readable text.
      content = state.getLines(start + 1, next, state.blkIndent, true);
    }
    if (silent) return true;
    const token = state.push("desk_math_block", "", 0);
    token.content = content;
    token.map = [start, next + 1];
    state.line = next + 1;
    return true;
  }, { alt: ['paragraph', 'reference', 'blockquote', 'list'] });
  md.renderer.rules.desk_math_block = (tokens, index) => math(tokens[index].content, true);
  md.inline.ruler.before("emphasis", "desk_mark", (state, silent) => {
    if (state.linkLevel > 0 || !state.src.startsWith('==', state.pos)) return false;
    const end = state.src.indexOf('==', state.pos + 2);
    if (end < 0 || end >= state.posMax) return false;
    const content = state.src.slice(state.pos + 2, end);
    if (!content.trim() || content.includes('\n')) return false;
    if (!silent) state.push("desk_mark", "mark", 0).content = content;
    state.pos = end + 2;
    return true;
  });
  md.renderer.rules.desk_mark = (tokens, index) => `<mark>${escape(tokens[index].content)}</mark>`;
  // Only ordinary text in explicitly opted-in character replies. No code, links or math.
  md.core.ruler.after("inline", "desk_aside", (state) => {
    if (!state.env?.characterNarration) return;
    for (const block of state.tokens) {
      if (!block.children) continue;
      const result: typeof block.children = [];
      let links = 0;
      for (const token of block.children) {
        if (token.type === 'link_open') links++;
        if (token.type === 'text' && !links) {
          let at = 0;
          for (const match of token.content.matchAll(/（[^（）\n]{1,240}）|\([^()\n]{1,240}\)/g)) {
            if (match.index! > at) {
              const before = new state.Token('text', '', 0);
              before.content = token.content.slice(at, match.index); result.push(before);
            }
            const aside = new state.Token('desk_aside', 'span', 0);
            aside.content = match[0]; result.push(aside);
            at = match.index! + match[0].length;
          }
          if (!at) result.push(token);
          else if (at < token.content.length) {
            const tail = new state.Token('text', '', 0); tail.content = token.content.slice(at); result.push(tail);
          }
        } else result.push(token);
        if (token.type === 'link_close') links--;
      }
      block.children = result;
    }
  });
  md.renderer.rules.desk_aside = (tokens, index) => `<span class="md-aside">${escape(tokens[index].content)}</span>`;
  return md;
}

const markdown = createMarkdown();
export function renderMarkdown(source: string, characterNarration = false) {
  return markdown.render(source, { characterNarration });
}
