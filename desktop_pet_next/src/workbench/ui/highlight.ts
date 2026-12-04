import hljs from "highlight.js/lib/core";
import python from "highlight.js/lib/languages/python";
import javascript from "highlight.js/lib/languages/javascript";
import typescript from "highlight.js/lib/languages/typescript";
import json from "highlight.js/lib/languages/json";
import xml from "highlight.js/lib/languages/xml";
import css from "highlight.js/lib/languages/css";
import bash from "highlight.js/lib/languages/bash";
import powershell from "highlight.js/lib/languages/powershell";
import sql from "highlight.js/lib/languages/sql";
import yaml from "highlight.js/lib/languages/yaml";
import rust from "highlight.js/lib/languages/rust";
import go from "highlight.js/lib/languages/go";
import cpp from "highlight.js/lib/languages/cpp";
import diff from "highlight.js/lib/languages/diff";

for (const [name, language] of Object.entries({ python, javascript, typescript, json, xml, css, bash,
  powershell, sql, yaml, rust, go, cpp, diff })) hljs.registerLanguage(name, language);

const extensions: Record<string, string> = {py: "python", js: "javascript", mjs: "javascript", cjs: "javascript",
  jsx: "javascript", ts: "typescript", tsx: "typescript", html: "xml", htm: "xml", svg: "xml", vue: "xml",
  sh: "bash", zsh: "bash", shell: "bash", ps1: "powershell", pwsh: "powershell", yml: "yaml", rs: "rust", c: "cpp", h: "cpp"};
export const escapeCode = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
export function codeLanguage(hint = "") {
  const name = hint.trim().toLowerCase();
  const extension = name.match(/\.([a-z0-9]+)$/)?.[1] || name.split(/\s/)[0];
  const language = extensions[extension] || extension;
  return hljs.getLanguage(language) ? language : "";
}
/** Explicit grammars only. Large previews remain complete, with a highlighted prefix. */
export function highlightCode(text: string, hint = "") {
  const language = codeLanguage(hint);
  if (!language) return escapeCode(text);
  const budget = 32000;
  const end = text.length <= budget ? text.length : Math.max(0, text.lastIndexOf("\n", budget));
  return hljs.highlight(text.slice(0, end), {language, ignoreIllegals: true}).value + escapeCode(text.slice(end));
}
