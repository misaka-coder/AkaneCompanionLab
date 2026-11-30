import type { RequestedMemoryRef } from "../app/models";
import { formatMoodTags } from "../memory/memory-format";

export type QuickMemoryNodeType = "episodic" | "semantic";

export interface AtMemoryTrigger {
  start: number;
  end: number;
  query: string;
}

export interface QuickMemoryItem {
  memory_id: string;
  conversation: string;
  title: string;
  hint: string;
  node_type: QuickMemoryNodeType;
  period_start_at: string;
  period_end_at: string;
  period_label: string;
  mood_tags: string[];
  matched_terms: string[];
}

export const DEMO_QUICK_MEMORIES: QuickMemoryItem[] = [
  {
    memory_id: "demo-mem-1",
    conversation: "current",
    title: "窗边听《櫻ノ詩》与「她的角落」画卷定调",
    hint: "把音乐页做成了 100% 纯净自定义壁纸画卷，右下角留了一枚可折叠的陪伴低语小胶囊。",
    node_type: "episodic",
    period_start_at: "2026-11-20T09:49:00+08:00",
    period_end_at: "2026-11-20T13:35:00+08:00",
    period_label: "2026-11-20 上午",
    mood_tags: ["warm", "proud"],
    matched_terms: [],
  },
  {
    memory_id: "demo-mem-2",
    conversation: "current",
    title: "「她的记忆」窗边时光手账毫秒级提速上线",
    hint: "绕过全文表扫描改为摘要快路径，加上切页缓存后进页瞬间丝滑打开。",
    node_type: "episodic",
    period_start_at: "2026-11-22T22:44:00+08:00",
    period_end_at: "2026-11-22T23:06:00+08:00",
    period_label: "2026-11-22 深夜",
    mood_tags: ["happy", "proud"],
    matched_terms: [],
  },
  {
    memory_id: "demo-mem-3",
    conversation: "current",
    title: "桌宠与书桌角色会话双向实时同步落地",
    hint: "对齐了 Utterance 分句协议与语音开关，无论在哪边说话她都能跟着换表情。",
    node_type: "episodic",
    period_start_at: "2026-11-23T00:48:00+08:00",
    period_end_at: "2026-11-23T06:59:00+08:00",
    period_label: "2026-11-23 凌晨",
    mood_tags: ["warm", "determined"],
    matched_terms: [],
  },
  {
    memory_id: "demo-sem-1",
    conversation: "current",
    title: "「她的书桌」审美与长期陪伴偏好",
    hint: "偏好清透磨砂玻璃与自定义二次元壁纸，拒绝把半身立绘硬贴在阅读区背景上。",
    node_type: "semantic",
    period_start_at: "2026-11-18T22:16:00+08:00",
    period_end_at: "2026-11-22T09:38:00+08:00",
    period_label: "2026-11-18 ~ 2026-11-22",
    mood_tags: ["warm", "thoughtful"],
    matched_terms: [],
  },
];

/**
 * Detect an `@` memory trigger immediately preceding the caret.
 * Triggers only at the start of the input or right after whitespace
 * (avoiding emails like `name@example.com`), and stops if the token contains another `@`.
 */
export function detectAtMemoryQuery(text: string, caret: number): AtMemoryTrigger | null {
  if (caret <= 0 || caret > text.length) return null;
  const before = text.slice(0, caret);
  let start = caret;
  while (start > 0 && !/\s/.test(before[start - 1])) start--;
  const token = before.slice(start);
  if (!token.startsWith("@")) return null;
  const query = token.slice(1);
  if (query.includes("@")) return null;
  let end = caret;
  while (end < text.length && !/\s/.test(text[end])) end++;
  const fullToken = text.slice(start, end);
  if (fullToken.slice(1).includes("@")) return null;
  return { start, end, query };
}

export function removeAtMemoryToken(
  text: string,
  range: Pick<AtMemoryTrigger, "start" | "end">,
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

function extractDatePart(iso: string): string {
  const m = (iso || "").match(/(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[1]}-${m[2]}-${m[3]}` : "";
}

function extractShortDate(iso: string): string {
  const m = (iso || "").match(/(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[2]}-${m[3]}` : "";
}

function extractTimeBucket(iso: string): string {
  const m = (iso || "").match(/T(\d{2}):(\d{2})/);
  if (!m) return "";
  const hour = Number(m[1]);
  if (hour < 6) return "凌晨";
  if (hour < 11) return "上午";
  if (hour < 14) return "中午";
  if (hour < 18) return "下午";
  return "晚上";
}

export function formatQuickMemoryPeriodLabel(startAt: string, endAt: string): string {
  const startFull = extractDatePart(startAt);
  const endFull = extractDatePart(endAt);
  if (!startFull && !endFull) return "";
  if (startFull && endFull && startFull !== endFull) {
    return `${startFull} ~ ${endFull}`;
  }
  const day = startFull || endFull;
  const bucket = extractTimeBucket(startAt || endAt);
  return bucket ? `${day} ${bucket}` : day;
}

export function formatQuickMemoryShortDate(item: Pick<QuickMemoryItem, "period_start_at" | "period_end_at" | "period_label">): string {
  const startShort = extractShortDate(item.period_start_at);
  const endShort = extractShortDate(item.period_end_at);
  if (startShort && endShort && startShort !== endShort) {
    return `${startShort}~${endShort}`;
  }
  if (startShort) return startShort;
  const match = (item.period_label || "").match(/(\d{4})-(\d{2})-(\d{2})/);
  return match ? `${match[2]}-${match[3]}` : "";
}

export function formatQuickMemoryMetaLine(item: QuickMemoryItem): string {
  const hint = item.hint.replace(/\s+/g, " ").trim();
  if (hint) return hint;
  const moods = formatMoodTags(item.mood_tags).slice(0, 2);
  if (moods.length) return `余温 · ${moods.join(" / ")}`;
  return item.node_type === "semantic" ? "长期一直记得的印象" : "一段阶段回忆";
}

export function normalizeQuickMemoryCards(payload: unknown): QuickMemoryItem[] {
  if (!payload || typeof payload !== "object") return [];
  const rec = payload as Record<string, unknown>;
  const topConversation =
    typeof rec.conversation === "string" && rec.conversation.trim()
      ? rec.conversation.trim()
      : "current";
  const rawCards = Array.isArray(rec.cards) ? rec.cards : [];
  const seen = new Set<string>();
  const out: QuickMemoryItem[] = [];
  for (const entry of rawCards) {
    if (!entry || typeof entry !== "object") continue;
    const card = entry as Record<string, unknown>;
    const memoryId = typeof card.memory_id === "string" ? card.memory_id.trim() : "";
    if (!memoryId) continue;
    const conversation =
      typeof card.conversation === "string" && card.conversation.trim()
        ? card.conversation.trim()
        : topConversation;
    const key = `${conversation}\u001f${memoryId}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const startAt = typeof card.period_start_at === "string" ? card.period_start_at.trim() : "";
    const endAt = typeof card.period_end_at === "string" ? card.period_end_at.trim() : "";
    const periodLabel =
      typeof card.period_label === "string" && card.period_label.trim()
        ? card.period_label.trim()
        : formatQuickMemoryPeriodLabel(startAt, endAt);
    const rawDetail = card.detail && typeof card.detail === "object"
      ? (card.detail as Record<string, unknown>)
      : null;
    const rawHint =
      (typeof card.hint === "string" && card.hint.trim()) ||
      (rawDetail && typeof rawDetail.summary === "string" && rawDetail.summary.trim()) ||
      "";
    const title =
      (typeof card.title === "string" && card.title.replace(/\s+/g, " ").trim()) ||
      (typeof card.memory_title === "string" && card.memory_title.replace(/\s+/g, " ").trim()) ||
      "一段回忆";
    const nodeType: QuickMemoryNodeType =
      card.node_type === "semantic" ? "semantic" : "episodic";
    const moodTags = Array.isArray(card.mood_tags)
      ? card.mood_tags.filter((v): v is string => typeof v === "string" && !!v.trim())
      : [];
    const matchedTerms = Array.isArray(card.matched_terms)
      ? card.matched_terms.filter((v): v is string => typeof v === "string" && !!v.trim())
      : [];
    out.push({
      memory_id: memoryId,
      conversation,
      title,
      hint: rawHint.replace(/\s+/g, " ").trim(),
      node_type: nodeType,
      period_start_at: startAt,
      period_end_at: endAt,
      period_label: periodLabel,
      mood_tags: moodTags,
      matched_terms: matchedTerms,
    });
  }
  return out;
}

export function filterQuickMemoriesLocal(
  items: QuickMemoryItem[],
  nodeType: QuickMemoryNodeType,
  rawQuery: string,
): QuickMemoryItem[] {
  const scoped = items.filter((item) => item.node_type === nodeType);
  const terms = rawQuery
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 6);
  if (!terms.length) return [...scoped];
  return scoped.filter((item) => {
    const haystack = [
      item.title,
      item.hint,
      item.period_label,
      ...item.mood_tags,
      ...formatMoodTags(item.mood_tags),
    ]
      .join(" ")
      .toLowerCase();
    return terms.some((term) => haystack.includes(term));
  });
}

export function toRequestedMemoryRef(item: QuickMemoryItem): RequestedMemoryRef {
  return {
    memory_id: item.memory_id,
    conversation: item.conversation || "current",
    title: item.title,
    period_label: item.period_label,
    node_type: item.node_type,
  };
}
