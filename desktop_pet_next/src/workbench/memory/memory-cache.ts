import type {
  MemoryCardDetail,
  MemoryCardSummary,
  MemoryConversationItem,
  MemoryCoverage,
} from "./memory-format";

export interface MemoryViewSnapshot {
  conversations: MemoryConversationItem[];
  coverage: MemoryCoverage | null;
  cards: MemoryCardSummary[];
  nextCursor: string | null;
  pageComplete: boolean;
  selectedCardId: string;
  details: Record<string, MemoryCardDetail>;
}

const MAX_SNAPSHOTS = 16;
const snapshots = new Map<string, MemoryViewSnapshot>();

export function buildMemorySnapshotKey(parts: {
  scopeTarget: "character" | "agent";
  agentId: string;
  conversation: string;
  tab: "episodic" | "semantic";
  month: string;
  query: string;
}): string {
  return [
    parts.scopeTarget,
    parts.agentId || "_",
    parts.conversation || "current",
    parts.tab,
    parts.month || "_",
    parts.query.trim().toLowerCase() || "_",
  ].join("\u001f");
}

export function getMemorySnapshot(key: string): MemoryViewSnapshot | undefined {
  const hit = snapshots.get(key);
  if (!hit) return undefined;
  // Refresh LRU order
  snapshots.delete(key);
  snapshots.set(key, hit);
  return hit;
}

export function setMemorySnapshot(key: string, snapshot: MemoryViewSnapshot): void {
  snapshots.delete(key);
  snapshots.set(key, snapshot);
  while (snapshots.size > MAX_SNAPSHOTS) {
    const oldest = snapshots.keys().next().value;
    if (oldest === undefined) break;
    snapshots.delete(oldest);
  }
}

export function clearMemorySnapshots(): void {
  snapshots.clear();
}
