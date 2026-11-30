import type { MessageView, RunStatus, SessionView, ToolView } from '../app/models';

const activeStates = new Set(['running', 'queued']);
const attentionStates = new Set(['failed', 'stopped', 'paused', 'approval', 'unknown']);
export function toolNeedsAttention(tool: ToolView) {
  return attentionStates.has(tool.status) || (!!tool.processStatus && attentionStates.has(tool.processStatus)) ||
    !!tool.error || !!tool.processError || (tool.exitCode !== undefined && tool.exitCode !== 0) ||
    (tool.processExitCode !== undefined && tool.processExitCode !== 0);
}
export function hasTrace(message: MessageView) {
  return !message.isFinal || !!(message.reasoning || message.timing || message.usage || message.tools?.length || message.edit);
}
export interface ConversationGroup {
  id: string; role: MessageView['role']; speaker: string; runId?: string; items: MessageView[];
  trace: MessageView[]; final: MessageView[]; collapsible: boolean; active: boolean; attention: boolean;
  completed: boolean; ended: boolean; outcome?: RunStatus; toolCount: number; startedAt?: number; endedAt?: number;
}
export function formatRunDuration(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  if (whole < 60) return `${whole}s`;
  const mins = Math.floor(whole / 60);
  const secs = whole % 60;
  if (mins < 60) return secs ? `${mins}m ${secs}s` : `${mins}m`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  return remMins ? `${hours}h ${remMins}m` : `${hours}h`;
}
/** Adjacent runs only. Never merge across a human interjection/event/final delivery. */
export function conversationGroups(messages: MessageView[], session: SessionView): ConversationGroup[] {
  const groups: ConversationGroup[] = [];
  for (const message of messages) {
    const previous = groups.at(-1);
    if (message.role === 'assistant' && message.runId && previous?.role === 'assistant' &&
        previous.runId === message.runId && !previous.items.at(-1)?.isFinal) previous.items.push(message);
    else groups.push({ id: message.id, role: message.role, speaker: message.speaker, runId: message.runId,
      items: [message], trace: [], final: [], collapsible: false, active: false, attention: false, completed: false, ended: false, toolCount: 0 });
  }
  for (const group of groups) {
    const current = !!group.runId && session.runId === group.runId;
    const tools = group.items.flatMap(m => m.tools || []);
    // /state owns the current run; historical groups use observed lifecycle events.
    // Tool receipts (including background processes) are point-in-time observations,
    // not evidence that an already-ended conversation run is still executing.
    const outcome = current && session.status !== 'idle' ? session.status :
      [...group.items].reverse().find(m => m.turnStatus !== undefined)?.turnStatus;
    const ended = outcome === 'completed' || outcome === 'failed' || outcome === 'stopped';
    const recovering = current && ['waiting_service', 'recovering', 'manual_required', 'interrupted', 'retrying'].includes(session.recovery?.stage || '');
    group.active = !ended && (activeStates.has(outcome || '') ||
      (!outcome && (group.items.some(m => ['waiting', 'thinking', 'streaming'].includes(m.phase || '')) ||
        tools.some(t => activeStates.has(t.processStatus || t.status)))));
    group.attention = group.items.some(m => m.phase === 'failed' || m.phase === 'stopped' || (!!m.turnStatus && attentionStates.has(m.turnStatus))) ||
      tools.some(toolNeedsAttention) || (current && (attentionStates.has(session.status) ||
        ['waiting_service', 'recovering', 'manual_required', 'interrupted', 'retrying'].includes(session.recovery?.stage || '')));
    group.completed = outcome === 'completed' && !recovering;
    group.ended = ended && !recovering;
    group.outcome = outcome;
    // A delivered file arriving after a final must stay at its actual position and visible.
    const attachmentsOnly = group.items.every(m => !m.text && !m.phase && !m.tools?.length && !!m.resources?.length);
    group.collapsible = group.role === 'assistant' && !!group.runId && !attachmentsOnly;
    group.trace = group.items.filter(hasTrace);
    group.final = group.items.filter(m => m.isFinal);
    group.toolCount = tools.length;
    const starts = group.items
      .map(m => m.runStartedAt)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v) && v > 0);
    const ends = group.items
      .map(m => m.runEndedAt)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v) && v > 0);
    group.startedAt = starts.length ? Math.min(...starts) : undefined;
    group.endedAt = group.ended && ends.length ? Math.max(...ends) : undefined;
  }
  return groups;
}
export function traceIsOpen(group: ConversationGroup, detailed: boolean, workOpened: Record<string, boolean>, disclosure: Record<string, boolean>) {
  // The summary retains status/attention while closed; no status update may undo a reader choice.
  if (workOpened[group.id] !== undefined) return workOpened[group.id];
  const childOpened = group.items.some(m => ['reasoning', 'request', 'edit'].some(k => disclosure[`${k}:${m.id}`] === true) ||
    m.tools?.some(t => disclosure[`tool:${t.id}`] === true));
  return childOpened || detailed || !group.ended;
}
