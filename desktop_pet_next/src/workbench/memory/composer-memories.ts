import type { RequestedMemoryRef } from "../app/models";

export const MAX_SELECTED_MEMORIES = 2;

export function memoryRefKey(item: Pick<RequestedMemoryRef, "memory_id" | "conversation">): string {
  return `${(item.conversation || "current").trim() || "current"}\u001f${item.memory_id.trim()}`;
}

export function normalizeRequestedMemories(raw: unknown): RequestedMemoryRef[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: RequestedMemoryRef[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object") continue;
    const rec = entry as Record<string, unknown>;
    const memoryId = typeof rec.memory_id === "string" ? rec.memory_id.trim() : "";
    if (!memoryId) continue;
    const conversation =
      typeof rec.conversation === "string" && rec.conversation.trim()
        ? rec.conversation.trim()
        : "current";
    const key = memoryRefKey({ memory_id: memoryId, conversation });
    if (seen.has(key)) continue;
    seen.add(key);
    const title = typeof rec.title === "string" ? rec.title.replace(/\s+/g, " ").trim() : "";
    const periodLabel =
      typeof rec.period_label === "string" ? rec.period_label.replace(/\s+/g, " ").trim() : "";
    const nodeType =
      rec.node_type === "semantic" || rec.node_type === "episodic" ? rec.node_type : undefined;
    out.push({
      memory_id: memoryId,
      conversation,
      ...(title ? { title } : {}),
      ...(periodLabel ? { period_label: periodLabel } : {}),
      ...(nodeType ? { node_type: nodeType } : {}),
    });
    if (out.length >= MAX_SELECTED_MEMORIES) break;
  }
  return out;
}

export function toRequestedMemoryPayload(
  items: RequestedMemoryRef[] | undefined,
): Array<{ memory_id: string; conversation: string }> {
  return normalizeRequestedMemories(items).map((item) => ({
    memory_id: item.memory_id,
    conversation: item.conversation,
  }));
}

export function formatMemoryChipLabel(item: RequestedMemoryRef): string {
  const title = (item.title || "").replace(/\s+/g, " ").trim();
  const shortTitle = title.length > 20 ? `${title.slice(0, 19)}…` : title || "一段回忆";
  const period = (item.period_label || "").trim();
  const dateMatch = period.match(/(\d{4})-(\d{2})-(\d{2})/);
  const shortDate = dateMatch ? `${dateMatch[2]}-${dateMatch[3]}` : "";
  return shortDate ? `${shortDate} · ${shortTitle}` : shortTitle;
}
