import type { SessionView } from './models';

export const recoveryLabels: Record<string, string> = {
  queued: '已排队', claimed: '队列已认领', running: '正在执行', waiting_service: '等待服务恢复', recovering: '正在恢复',
  manual_required: '需要手动处理', interrupted: '运行已中断', retrying: '正在短重试',
};

/** A time is a server hint, never a local retry scheduler or evidence of an attempt. */
export function retryTime(at?: number | null) {
  return typeof at === 'number' && Number.isFinite(at) && at > 0
    ? new Date(at * 1000).toLocaleString() : '';
}

export function exactRun(session: SessionView) {
  return session.snapshotReady && !!session.runId &&
    Number.isSafeInteger(session.executionEpoch) && session.executionEpoch! >= 0 &&
    (typeof session.stateRevision === 'string' ? session.stateRevision.length > 0 :
      Number.isSafeInteger(session.stateRevision) && session.stateRevision! >= 0);
}

/** Stable across page re-entry, scoped to this exact original run intent (no input replay). */
export async function continueRequestId(scope: string, key: string) {
  const bytes = new TextEncoder().encode(JSON.stringify([scope, key]));
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return 'continue-' + [...hash].map(b => b.toString(16).padStart(2, '0')).join('').slice(0, 48);
}

/** Same run's recovery revision/epoch may only move forwards. Event sequence is unrelated. */
export function applyRunSnapshot(session: SessionView, value: Record<string, any>) {
  const run = value.run_id ?? value.job_id ?? '';
  const epoch = value.execution_epoch, revision = value.state_revision;
  if (session.runId === run && Number.isSafeInteger(epoch)) {
    if (session.executionEpoch !== undefined && epoch < session.executionEpoch) return false;
    if (epoch === session.executionEpoch && Number.isSafeInteger(revision) && typeof session.stateRevision === 'number' && revision < session.stateRevision) return false;
  }
  session.runId = run;
  session.executionEpoch = epoch;
  session.stateRevision = revision;
  session.recovery = value.recovery ?? {};
  session.maintenance = value.maintenance ?? {};
  session.snapshotReady = true;
  return true;
}
