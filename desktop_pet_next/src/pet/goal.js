/** Read only the scoped run snapshot needed for exact-run stop. */
export function createGoalController({
  state, resourceState, els, platform: platformPort, lifecycle, scope: runtimeScope,
  persistence: statePort, character: characterPort, backend: backendPort, status: statusPort
}) {
  let sequence = 0;
  let controller = null;
  let pending = null;
  let runSnapshot = null;
  let stopPending = false;

  function reset() {
    sequence += 1;
    controller?.abort();
    controller = null;
    pending = null;
    runSnapshot = null;
    stopPending = false;
  }

  async function refresh() {
    if (lifecycle.disposed) return;
    if (pending) return pending;
    if (resourceState.health !== "online" || !state.boundBotId || !state.sessionId) {
      runSnapshot = null;
      statusPort.updateActivityControls();
      return;
    }
    const ticket = runtimeScope.capture();
    const generation = ++sequence;
    const abort = new AbortController();
    controller = abort;
    const current = () => generation === sequence && runtimeScope.isCurrent(ticket);
    const timeout = lifecycle.setTimeout(() => abort.abort(), 10_000);
    const identity = {
      user_id: state.sessionId,
      real_user_id: statePort.getProfileUserId(),
      character_pack_id: characterPort.getCurrentCharacterPackId()
    };
    const read = async () => {
      const url = backendPort.buildBackendEndpointUrl("", "/workbench/state", identity);
      const response = await platformPort.backendFetch(url, { method: "GET", cache: "no-store", signal: abort.signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const body = await response.json();
      if (!body?.ok) throw new Error("workbench_read_failed");
      return body;
    };
    const operation = (async () => {
      const snapshot = await read().catch(() => null);
      if (!current()) return;
      // Opaque role revisions are only echoed; numeric Agent revisions may be ordered.
      if (snapshot && runSnapshot && (snapshot.run_id ?? snapshot.job_id) === (runSnapshot.run_id ?? runSnapshot.job_id) &&
          (snapshot.execution_epoch < runSnapshot.execution_epoch || snapshot.execution_epoch === runSnapshot.execution_epoch && typeof snapshot.state_revision === 'number' && typeof runSnapshot.state_revision === 'number' && snapshot.state_revision < runSnapshot.state_revision)) return;
      runSnapshot = snapshot;
      statusPort.updateActivityControls();
    })().finally(() => {
      lifecycle.clearTimeout(timeout);
      if (current()) { pending = null; controller = null; }
    });
    pending = operation;
    return operation;
  }

  function snapshotStoppable() {
    const revision = runSnapshot?.state_revision;
    return !!(runSnapshot?.run_id ?? runSnapshot?.job_id) &&
      Number.isSafeInteger(runSnapshot.execution_epoch) && runSnapshot.execution_epoch >= 0 &&
      (typeof revision === 'string' ? !!revision : Number.isSafeInteger(revision) && revision >= 0) &&
      (runSnapshot.recovery?.stage ? runSnapshot.recovery.stoppable === true : ['running', 'queued', 'accepted'].includes(runSnapshot.status));
  }

  function canStop() { return !stopPending && snapshotStoppable(); }

  async function stop() {
    if (stopPending) return false;
    const ticket = runtimeScope.capture();
    stopPending = true;
    try {
      if (!snapshotStoppable()) await refresh();
      if (!runtimeScope.isCurrent(ticket) || !snapshotStoppable()) throw Error('当前没有已确认可停止的运行，请在工作台检查状态。');
      const snapshot = runSnapshot;
      const identity = { user_id: state.sessionId, real_user_id: statePort.getProfileUserId(), character_pack_id: characterPort.getCurrentCharacterPackId(), agent_id: '' };
      const body = { ...identity, run_id: snapshot.run_id ?? snapshot.job_id, expected_execution_epoch: snapshot.execution_epoch, expected_revision: snapshot.state_revision };
      const url = backendPort.buildBackendEndpointUrl('', '/workbench/stop', identity);
      const response = await platformPort.backendFetch(url, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
      const receipt = await response.json();
      if (!runtimeScope.isCurrent(ticket)) return false;
      // Discard an older in-flight read before acceptance/conflict readback.
      sequence += 1; controller?.abort(); pending = null;
      await refresh();
      if (!response.ok || !receipt?.ok) throw Error(receipt?.detail || receipt?.reason || `HTTP ${response.status}`);
      return runtimeScope.isCurrent(ticket);
    } finally {
      if (runtimeScope.isCurrent(ticket)) { stopPending = false; statusPort.updateActivityControls(); }
    }
  }

  lifecycle.track(reset);
  // Refresh stop availability while input is visible; control actions also re-read.
  lifecycle.setInterval(() => { if (!els.chatForm.hidden) void refresh(); }, 10_000);
  return { refresh, reset, canStop, stop };
}
