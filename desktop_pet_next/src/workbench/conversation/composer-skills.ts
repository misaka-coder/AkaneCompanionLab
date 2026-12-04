export const MAX_SELECTED_SKILLS = 3;

// Presentation only; selection, preload and history keep the catalog name.
const skillLabels = new Map([
  ["subagent-delegation", "子代理"],
  ["agent-room", "协作群"],
]);

export function skillLabel(name: string): string {
  return skillLabels.get(name) ?? name;
}

export interface WorkbenchSkillItem {
  name: string;
  description: string;
  source?: string;
  revision?: string;
}

export interface SlashSkillTrigger {
  start: number;
  end: number;
  query: string;
}

export const DEMO_WORKBENCH_SKILLS: WorkbenchSkillItem[] = [
  {
    name: "draw-cecilia",
    description: "准确生成塞西莉亚的形象与提示词规范，含环境自检与动态词组装",
    source: "bundled",
    revision: "demo-1",
  },
  {
    name: "coding-project",
    description: "开发、修改或调试需要真实运行验证的程序、脚本与交互网页",
    source: "bundled",
    revision: "demo-2",
  },
  {
    name: "browser-automation",
    description: "使用托管浏览器或已连接的个人 Chrome 浏览、操作页面并读取冻结快照",
    source: "bundled",
    revision: "demo-3",
  },
  {
    name: "web-media-download",
    description: "根据公开链接、BV/AV 号或标题检索、下载并交付公开音视频资源",
    source: "bundled",
    revision: "demo-4",
  },
  { name: "subagent-delegation", description: "让助手独立执行或复核当前任务" },
  { name: "agent-room", description: "在群聊中对齐分工、决定与交接" },
];

export function normalizeSkillNames(values: unknown, limit = MAX_SELECTED_SKILLS): string[] {
  if (!Array.isArray(values)) return [];
  const seen = new Set<string>();
  const result: string[] = [];
  for (const item of values) {
    if (typeof item !== "string") continue;
    const name = item.trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    result.push(name);
    if (result.length >= limit) break;
  }
  return result;
}

/**
 * Detect a `/` skill trigger immediately preceding the caret.
 * Triggers only at the start of the input or right after whitespace,
 * and stops if the token contains another `/` (avoiding URLs or paths like `src/app.ts`).
 */
export function detectSlashSkillQuery(text: string, caret: number): SlashSkillTrigger | null {
  if (caret <= 0 || caret > text.length) return null;
  const before = text.slice(0, caret);
  let start = caret;
  while (start > 0 && !/\s/.test(before[start - 1])) start--;
  const token = before.slice(start);
  if (!token.startsWith("/")) return null;
  const query = token.slice(1);
  if (query.includes("/")) return null;
  // Also extend `end` to the end of the current non-whitespace token if caret is mid-token,
  // unless the remainder contains another `/`.
  let end = caret;
  while (end < text.length && !/\s/.test(text[end])) end++;
  const fullToken = text.slice(start, end);
  if (fullToken.slice(1).includes("/")) return null;
  return { start, end, query };
}

export function removeSlashSkillToken(
  text: string,
  range: Pick<SlashSkillTrigger, "start" | "end">,
): { text: string; caret: number } {
  const before = text.slice(0, range.start);
  const after = text.slice(range.end);
  if (before && after && /[ \t]$/.test(before) && /^[ \t]/.test(after)) {
    const cleanedAfter = after.replace(/^[ \t]+/, "");
    return { text: before + cleanedAfter, caret: before.length };
  }
  if (!before && /^[ \t]+/.test(after)) {
    const cleanedAfter = after.replace(/^[ \t]+/, "");
    return { text: cleanedAfter, caret: 0 };
  }
  return { text: before + after, caret: before.length };
}

export function filterWorkbenchSkills(
  skills: WorkbenchSkillItem[],
  rawQuery: string,
): WorkbenchSkillItem[] {
  const query = rawQuery.trim().toLowerCase();
  if (!query) return [...skills];
  const scored: { item: WorkbenchSkillItem; rank: number; index: number }[] = [];
  skills.forEach((item, index) => {
    const name = item.name.toLowerCase();
    const alias = skillLabels.get(item.name);
    const desc = (item.description || "").toLowerCase();
    if (name === query || alias === query) scored.push({ item, rank: 0, index });
    else if (name.startsWith(query) || alias?.startsWith(query)) scored.push({ item, rank: 1, index });
    else if (name.includes(query) || alias?.includes(query)) scored.push({ item, rank: 2, index });
    else if (desc.includes(query)) scored.push({ item, rank: 3, index });
  });
  scored.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return scored.map((entry) => entry.item);
}
