import type { MessageView } from "../app/models";

export interface CornerThreadTurn {
  id: string;
  role: "user" | "assistant";
  text: string;
  streaming?: boolean;
}

export interface CoListenContext {
  hasActiveTrack: boolean;
  title: string;
  artist: string;
  activeLyric: string;
}

const CONTEXT_PREFIX_RE = /^（正在一起听《[^》\n]+》[^\n）]*）\r?\n/;

function clipText(value: string, maxChars: number): string {
  const cleaned = value.replace(/\s+/g, " ").trim();
  if (!cleaned || cleaned.length <= maxChars) return cleaned;
  return `${cleaned.slice(0, Math.max(1, maxChars - 1))}…`;
}

export function composeCoListenMessage(
  rawText: string,
  context: CoListenContext,
  attachContext: boolean,
): string {
  const clean = rawText.trim();
  if (!clean) return "";
  if (!attachContext || !context.hasActiveTrack) return clean;
  if (CONTEXT_PREFIX_RE.test(clean)) return clean;

  const title = clipText(context.title, 44);
  if (!title) return clean;

  const artist = clipText(context.artist, 28);
  const lyric = clipText(context.activeLyric, 48);

  let header = `（正在一起听《${title}》`;
  if (artist) header += ` - ${artist}`;
  if (lyric) header += `，唱到「${lyric}」`;
  header += "）";
  return `${header}\n${clean}`;
}

export function stripCoListenPrefix(text: string): string {
  if (!text) return "";
  return text.replace(CONTEXT_PREFIX_RE, "").trim();
}

export function buildCoListenChipLabel(context: CoListenContext, enabled: boolean): string {
  if (!context.hasActiveTrack || !context.title.trim()) return "";
  if (!enabled) return "不附带曲目语境";
  const lyric = clipText(context.activeLyric, 18);
  if (lyric) return `附这句「${lyric}」`;
  return `附曲目《${clipText(context.title, 14)}》`;
}

export function extractRecentCornerTurns(
  messages: readonly MessageView[],
  limit = 3,
): CornerThreadTurn[] {
  if (!messages.length || limit <= 0) return [];
  const collected: CornerThreadTurn[] = [];
  for (let i = messages.length - 1; i >= 0 && collected.length < limit; i--) {
    const msg = messages[i];
    if (msg.role !== "user" && msg.role !== "assistant") continue;
    const raw = (msg.text || "").trim();
    const text = msg.role === "user" ? stripCoListenPrefix(raw) : raw;
    const streaming = msg.role === "assistant" && (msg.phase === "streaming" || msg.phase === "thinking");
    if (!text && !streaming) continue;
    collected.push({
      id: msg.id,
      role: msg.role,
      text,
      streaming,
    });
  }
  return collected.reverse();
}
