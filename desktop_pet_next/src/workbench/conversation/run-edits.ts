import type { MessageView } from "../app/models";
import { parseDiff } from "../resources/diff";

export interface RunEditFileEntry {
  path: string;
  dir: string;
  fileName: string;
  operation: string;
  editCount: number;
  added: number;
  removed: number;
  statsComplete: boolean;
  latestMessage: MessageView;
}

export interface RunEditsDigest {
  files: RunEditFileEntry[];
  totalAdded: number;
  totalRemoved: number;
  statsComplete: boolean;
}

function splitPath(rawPath: string): { dir: string; fileName: string } {
  const normalized = rawPath.replace(/\\/g, "/");
  const idx = normalized.lastIndexOf("/");
  if (idx < 0) return { dir: "", fileName: normalized };
  return { dir: normalized.slice(0, idx + 1), fileName: normalized.slice(idx + 1) };
}

const diffTotalsCache = new WeakMap<
  MessageView,
  {
    text: string;
    truncated: boolean;
    previewUnavailable: boolean;
    textTotal: number;
    textOffset: number | null | undefined;
    result: { added: number; removed: number; complete: boolean };
  }
>();

function diffTotals(message: MessageView): { added: number; removed: number; complete: boolean } {
  const edit = message.edit;
  if (typeof edit?.addedLines === 'number' && Number.isSafeInteger(edit.addedLines) && edit.addedLines >= 0 &&
      typeof edit.removedLines === 'number' && Number.isSafeInteger(edit.removedLines) && edit.removedLines >= 0) {
    return { added: edit.addedLines, removed: edit.removedLines, complete: true };
  }
  const hasMore = message.textOffset !== undefined && message.textOffset !== null;
  const truncated = Boolean(edit?.truncated);
  const previewUnavailable = Boolean(edit?.previewUnavailable);
  const textTotal = message.textTotal || 0;
  const cached = diffTotalsCache.get(message);
  if (
    cached &&
    cached.text === message.text &&
    cached.truncated === truncated &&
    cached.previewUnavailable === previewUnavailable &&
    cached.textTotal === textTotal &&
    cached.textOffset === message.textOffset
  ) {
    return cached.result;
  }
  let result: { added: number; removed: number; complete: boolean };
  if (!edit || previewUnavailable || truncated || hasMore || textTotal > message.text.length || !message.text.trim()) {
    result = { added: 0, removed: 0, complete: false };
  } else {
    const { files } = parseDiff(message.text);
    if (!files.length) {
      result = { added: 0, removed: 0, complete: false };
    } else {
      let added = 0;
      let removed = 0;
      for (const file of files) {
        added += file.added;
        removed += file.removed;
      }
      result = { added, removed, complete: true };
    }
  }
  diffTotalsCache.set(message, {
    text: message.text,
    truncated,
    previewUnavailable,
    textTotal,
    textOffset: message.textOffset,
    result,
  });
  return result;
}

export function summarizeRunEdits(items: MessageView[]): RunEditsDigest | null {
  const byPath = new Map<string, RunEditFileEntry>();
  for (const message of items) {
    const edit = message.edit;
    if (!edit?.path) continue;
    const totals = diffTotals(message);
    const existing = byPath.get(edit.path);
    if (existing) {
      existing.operation = edit.operation;
      existing.editCount += 1;
      existing.added += totals.added;
      existing.removed += totals.removed;
      existing.statsComplete = existing.statsComplete && totals.complete;
      existing.latestMessage = message;
    } else {
      const { dir, fileName } = splitPath(edit.path);
      byPath.set(edit.path, {
        path: edit.path,
        dir,
        fileName,
        operation: edit.operation,
        editCount: 1,
        added: totals.added,
        removed: totals.removed,
        statsComplete: totals.complete,
        latestMessage: message,
      });
    }
  }
  if (!byPath.size) return null;
  const files = [...byPath.values()];
  let totalAdded = 0;
  let totalRemoved = 0;
  let statsComplete = true;
  for (const entry of files) {
    totalAdded += entry.added;
    totalRemoved += entry.removed;
    if (!entry.statsComplete) statsComplete = false;
  }
  return { files, totalAdded, totalRemoved, statsComplete };
}
