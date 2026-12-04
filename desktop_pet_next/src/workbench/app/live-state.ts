import { computed, reactive, ref, watch } from "vue";
import { binaryKind, resourceMetadata } from '../resources/preview-policy';
import type {
  MessageView,
  RequestedMemoryRef,
  ResourceView,
  SessionView,
  ToolView,
  ProjectChoice,
  ProjectOption,
} from "./models";
import { createEventProjection, runStatus } from "./projection";
import { createTyping } from "./typing";
import { createArtifactPreviewCache, type PreviewLease } from './artifact-preview-cache';
import { applyRunSnapshot, exactRun, continueRequestId } from './recovery';
import { createCollaborationState } from "./collaboration-state";
import type { RoomPostBody } from "../rooms/types";
import type { ModelSelectionApi } from './model-selection';
import type { PromptApi } from './custom-prompts';
import {
  MAX_SELECTED_SKILLS,
  normalizeSkillNames,
  type WorkbenchSkillItem,
} from "../conversation/composer-skills";
import {
  MAX_SELECTED_MEMORIES,
  memoryRefKey,
  normalizeRequestedMemories,
  toRequestedMemoryPayload,
} from "../memory/composer-memories";
import { extractRoleTurnContext } from "./role-turn-context";
import { fileAction } from '../transport/file-actions';
import {
  createWorkbenchApi,
  type HostState,
  type ViewEvent,
  type WorkbenchApi,
  type WorkbenchHost,
} from "../transport/api";

export function createLiveState(host: WorkbenchHost) {
  const typing = createTyping();
  const collaboration = createCollaborationState();
  // A lost POST receipt may be retried with the same intent; a confirmed POST
  // followed by a failed list read must only repeat the read.
  const pendingBranches = new Map<string, { requestId: string; targetId?: string }>();
  const branchBusy = new Map<string, symbol>();
  const LIVE_PHASES = ["waiting", "thinking", "streaming"];
  const state = reactive({
    sessions: [] as SessionView[],
    messages: {} as Record<string, MessageView[]>,
    resources: {} as Record<string, ResourceView[]>,
  });
  const selectedId = ref(""),
    query = ref(""),
    archived = ref(false),
    error = ref(""),
    connecting = ref(false),
    connected = ref(false);
  const connectionLabel = ref("");
  const draftScope = ref("");
  const attachmentNames = reactive<Record<string, string[]>>({});
  const attachments = new Map<string, string[]>();
  const selectedSkills = reactive<Record<string, string[]>>({});
  const selectedMemories = reactive<Record<string, RequestedMemoryRef[]>>({});
  const sessionSkills = reactive<Record<string, WorkbenchSkillItem[]>>({});
  const skillsLoading = reactive<Record<string, boolean>>({});
  const skillsError = reactive<Record<string, string>>({});
  const skillsLoaded = new Set<string>();
  const skillControllers = new Map<string, AbortController>();
  const earlier = reactive<Record<string, boolean>>({});
  const observed = reactive<Record<string, boolean>>({});
  const windowAnchor = ref("");
  const historyMore = reactive<Record<string, boolean>>({});
  const loadingEarlier = ref(false), historyError = ref("");
  const legacyMore = computed(() => historyMore[selectedId.value] !== false);
  const selected = computed(() =>
    state.sessions.find((s) => s.id === selectedId.value),
  );
  const sessions = computed(() =>
    state.sessions.filter(
      (s) =>
        s.archived === archived.value &&
        s.name.toLowerCase().includes(query.value.trim().toLowerCase()),
    ),
  );
  const allMessages = computed(() => state.messages[selectedId.value] ?? []);
  const windowStart = computed(() => {
    const index = windowAnchor.value ? allMessages.value.findIndex((m) => m.id === windowAnchor.value) : -1;
    return index >= 0 ? index : Math.max(0, allMessages.value.length - 100);
  });
  // Expanding the beginning never removes later messages from the scroll.
  const messages = computed(() => allMessages.value.slice(windowStart.value));
  const more = computed(() => windowStart.value > 0 || !!earlier[selectedId.value]);
  const hasEarlier = computed(() => !!observed[selectedId.value] && (more.value || legacyMore.value));
  const resources = computed(() => state.resources[selectedId.value] ?? []);
  const events = new Map<string, ViewEvent[]>(),
    legacy = new Map<string, MessageView[]>(),
    before = new Map<string, number>();
  const knownTools = new Map<string, ToolView>();
  const knownMessages = new Map<string, MessageView>();
  const projections = new Map<string, {first:number; count:number; fold:ReturnType<typeof createEventProjection>}>();
  const legacyResources = new Map<string, ResourceView[]>();
  const expandedMessages = new Map<string, { text: string; textOffset: number | null; textTotal: number }>();
  const pendingSends = new Map<string, { signature: string; requestId: string }>();
  let pendingCreate: { version: number; signature: string; requestId: string } | undefined;
  const pendingContinues = new Map<string, string>();
  const snapshotTickets = new Map<string, number>();
  const readingTools = new Set<string>();
  const readingHistory = new Set<string>();
  const readingMessages = new Set<string>();
  const readingProcesses = new Set<string>();
  let api: WorkbenchApi,
    context: HostState,
    timer: ReturnType<typeof setTimeout> | undefined,
    sessionsTimer: ReturnType<typeof setTimeout> | undefined;
  let sessionsVersion = 0;
  const statusVersions = new Map<string, number>();
  let controller: AbortController | undefined,
    generation = 0,
    connectionVersion = 0,
    previewVersion = 0,
    disposed = false;
  let previewRead: { sessionId: string; target: ResourceView; controller: AbortController } | undefined;
  let deskSnapshot: Record<string, unknown> | null = null;
  let deskSnapshotListening = false;
  let unlistenDeskSnapshot: (() => void) | null = null;

  function ensureDeskSnapshotBridge() {
    if (disposed || deskSnapshotListening || !host.listenDeskSnapshot) return;
    deskSnapshotListening = true;
    void host
      .listenDeskSnapshot((snapshot) => {
        if (disposed) return;
        deskSnapshot = snapshot && typeof snapshot === "object" ? snapshot : null;
      })
      .then((unlisten) => {
        if (disposed) {
          unlisten();
          return;
        }
        unlistenDeskSnapshot = unlisten;
        if (host.sendPetCommand) {
          void host.sendPetCommand("requestSnapshot").catch(() => {});
        }
      })
      .catch(() => {
        deskSnapshotListening = false;
      });
  }
  let viewerLease: PreviewLease | undefined, viewerTarget: ResourceView | undefined;
  let viewerBinaryUrl: string | undefined;
  const modelApi = computed<ModelSelectionApi | undefined>(() => {
    // Depend only on connection/selection, not polling mutations of SessionView.
    void draftScope.value;
    const id = selectedId.value;
    if (!connected.value || !id || id === 'character') return undefined;
    const localApi = api, version = connectionVersion;
    const request = (path: string, body?: Record<string, unknown>) => {
      if (disposed || !connected.value || api !== localApi || version !== connectionVersion || id !== selectedId.value)
        return Promise.reject(Object.assign(Error('workbench_model_scope_changed'), {outcome: 'rejected'}));
      return localApi.request(path, selectedAgent(id), body);
    };
    return { snapshot: () => request('/model'), options: () => request('/model/options', {}),
      select: (input) => request('/model', {...input}) };
  });
  const selectedAgent = (id: string) => (id === "character" ? "" : id);
  let selectionEpoch = 0;
  watch(selectedId, () => { selectionEpoch++; }, {flush: 'sync'});
  const promptApi = computed<PromptApi | undefined>(() => {
    void draftScope.value;
    const id = selectedId.value, localApi = api, version = connectionVersion, epoch = selectionEpoch;
    if (!connected.value || !id) return undefined;
    function request(body?: Record<string, unknown>) {
      if (disposed || !connected.value || api !== localApi || version !== connectionVersion || epoch !== selectionEpoch)
        return Promise.reject(Object.assign(Error('custom_prompt_scope_changed'), {outcome: 'rejected'}));
      return localApi.request('/custom-prompts', selectedAgent(id), body);
    }
    return { read: () => request(), write: input => request({ ...input }) };
  });
  const previewCache = createArtifactPreviewCache({
    metadata: async (id, signal) => {
      const localApi = api, sessionId = selectedId.value, connection = connectionVersion;
      const data = await localApi.request(`/resources/${encodeURIComponent(id)}`, selectedAgent(sessionId), undefined, {}, signal);
      if (!signal.aborted && !disposed && localApi === api && connection === connectionVersion && sessionId === selectedId.value) {
        const target = state.resources[sessionId]?.find(r => r.id === id);
        if (target) Object.assign(target, resourceMetadata(data));
      }
      return data;
    },
    image: (id, metadata, signal) => api.image(selectedAgent(selectedId.value), id, metadata, signal),
  });
  function acquireThumbnail(id: string, retry = false): PreviewLease {
    const target = resources.value.find(r => r.id === id);
    if (disposed || !connected.value || !target || target.kind === 'diff')
      return { state: reactive({status:'error', error:'preview_resource_unavailable'}), ready:Promise.resolve(), release() {} };
    return previewCache.acquire(id, {retain:true, retry});
  }
  function report(e: unknown) {
    error.value = e instanceof Error ? e.message : String(e);
  }
  const lastModelBySession = new Map<string, string>();
  const assignChanged = <T extends Record<string, any>>(target: T, patch: Partial<T>) => {
    for (const key of Object.keys(patch) as (keyof T)[]) {
      const val = patch[key];
      if (!Object.is(target[key], val)) target[key] = val as T[keyof T];
    }
    return target;
  };
  const isPageHidden = () => typeof document !== "undefined" && document.hidden === true;
  let lastSessionsAt = 0;
  let wakeViewing: (() => void) | undefined;
  let visibilityBound = false;
  function handleVisibilityChange() {
    if (disposed || isPageHidden() || !connected.value) return;
    wakeViewing?.();
    if (Date.now() - lastSessionsAt >= 2500) {
      clearTimeout(sessionsTimer);
      const version = connectionVersion;
      void refreshSessions()
        .catch(e => { if (version === connectionVersion) report(e); })
        .finally(() => { if (!disposed && version === connectionVersion) followSessions(); });
    }
  }
  function bindVisibility() {
    if (visibilityBound || typeof document === "undefined" || typeof document.addEventListener !== "function") return;
    document.addEventListener("visibilitychange", handleVisibilityChange);
    visibilityBound = true;
  }
  function unbindVisibility() {
    if (!visibilityBound || typeof document === "undefined" || typeof document.removeEventListener !== "function") return;
    document.removeEventListener("visibilitychange", handleVisibilityChange);
    visibilityBound = false;
  }
  function cancelViewing() {
    generation++;
    wakeViewing = undefined;
    collaboration.clear();
    clearTimeout(timer);
    controller?.abort();
    typing.reset();
    loadingEarlier.value = false;
    historyError.value = "";
  }
  function render(id: string) {
    const session = state.sessions.find((s) => s.id === id);
    if (!session) return;
    const rows = events.get(id) ?? [];
    let cache = projections.get(id);
    if (!cache || cache.first !== rows[0]?.sequence || cache.count > rows.length) {
      cache = { first: rows[0]?.sequence, count: 0, fold: createEventProjection(session) };
      projections.set(id, cache);
    }
    const projection = cache.fold.append(rows.slice(cache.count));
    cache.count = rows.length;
    const displayed = projection.messages.map(raw => {
      const key = `${id}:${raw.id}`;
      const old = knownMessages.get(key);
      const full = expandedMessages.get(`${id}:${raw.sequence}`);
      const message = {...raw};
      if (full) Object.assign(message, full);
      message.tools = message.tools?.map((tool) => {
        const toolKey = `${id}:${tool.id}`;
        const prevTool = knownTools.get(toolKey);
        if (prevTool) {
          const { input, output, ...facts } = tool;
          assignChanged(prevTool, facts);
          return prevTool;
        }
        // Keep the same reactive target while an async body read is in flight.
        const stableTool = reactive({...tool});
        knownTools.set(toolKey, stableTool);
        return stableTool;
      });
      if (old && sameItems(old.tools, message.tools)) message.tools = old.tools;
      if (message.resources) message.resources = sameItems(old?.resources, message.resources) ? old?.resources : [...message.resources];
      const wasLive = old && LIVE_PHASES.includes(old.phase || '');
      const stable = old ? assignChanged(old, message) : reactive(message);
      knownMessages.set(key, stable);
      const live = LIVE_PHASES.includes(message.phase || "");
      if (live || wasLive || stable.streamText !== undefined || stable.streamReasoning !== undefined) typing.follow(stable, live);
      return stable;
    });
    const next = [...(legacy.get(id) ?? []), ...displayed];
    if (!sameItems(state.messages[id], next)) state.messages[id] = next;
    const oldResources = state.resources[id] ?? [];
    const oldById = new Map(oldResources.map((o) => [o.id, o]));
    const nextResources = [
      ...[...new Map([...(legacyResources.get(id) ?? []), ...projection.resources].map(r => [r.id, r])).values()].map((r) => oldById.get(r.id) ?? r),
      ...oldResources.filter((r) => r.kind === "diff"),
    ];
    if (!sameItems(oldResources, nextResources)) state.resources[id] = nextResources;
  }
  function sameItems<T>(a: T[] | undefined, b: T[] | undefined) {
    return a === b || !!a && !!b && a.length === b.length && a.every((item,index) => item === b[index]);
  }
  // A background sidebar poll must not supersede the post-receipt read that
  // opens a new branch. Start a fresh read after the write, then share it.
  let branchListRead: {version:number; read:Promise<boolean>} | undefined;
  function refreshSessions(afterBranch = false): Promise<boolean> {
    if (!afterBranch && branchListRead?.version === connectionVersion) return branchListRead.read;
    const read = readSessions();
    if (!afterBranch) return read;
    const entry = branchListRead = {version:connectionVersion, read};
    return read.finally(() => { if (branchListRead === entry) branchListRead = undefined; });
  }
  async function readSessions() {
    const localApi = api, version = connectionVersion, ticket = ++sessionsVersion;
    const versions = new Map(statusVersions);
    let cursor = 0,
      rows: Record<string, any>[] = [],
      character: Record<string, any> = {};
    do {
      const page = await localApi.sessions(cursor);
      if (disposed || version !== connectionVersion || api !== localApi || ticket !== sessionsVersion) return false;
      character = page.character;
      rows.push(...page.sessions);
      cursor = page.next_cursor;
    } while (cursor);
    const next: SessionView[] = [
      {
        id: "character",
        name: character.name,
        speaker: character.name,
        kind: "character",
        status: runStatus(character.status || "idle"),
        runId: character.job_id,
        archived: false,
        model: "",
      },
      ...rows.map((row) => ({
        id: row.agent_id,
        name: row.label,
        speaker: row.label,
        kind: "agent" as const,
        status: runStatus(row.status || "idle"),
        archived: row.archived,
        model: typeof row.model === "string" ? row.model.trim() : "",
        summary: typeof row.summary === "string" ? row.summary.trim() : "",
        runId: row.job_id,
        branch: row.branch,
        projectSummary: row.project_summary,
      })),
    ];
    lastSessionsAt = Date.now();
    const oldById = new Map(state.sessions.map((o) => [o.id, o]));
    const nextSessions = next.map((s) => {
      const old = oldById.get(s.id);
      const newer = old && (statusVersions.get(s.id) !== versions.get(s.id) || s.id === selectedId.value && old.snapshotReady);
      const facts = {...s, model: old?.model || s.model,
        ...(newer ? {status:old.status,runId:old.runId} : {})};
      if (old) {
        if (JSON.stringify(old.branch) === JSON.stringify(facts.branch)) facts.branch = old.branch;
        if (JSON.stringify(old.projectSummary) === JSON.stringify(facts.projectSummary)) facts.projectSummary = old.projectSummary;
        return assignChanged(old, facts);
      }
      return facts;
    });
    if (!sameItems(state.sessions, nextSessions)) state.sessions = nextSessions;
    return true;
  }
  const identity = (s: HostState) => [s.instanceId, s.boundBotId, s.backendUrl, s.profileUserId, s.sessionId, s.characterPackId].join("\0");
  async function validateConnection() {
    if (!connected.value) return connect();
    const version = connectionVersion;
    try {
      const next = await host.load();
      if (disposed || version !== connectionVersion) return;
      if (identity(next) !== identity(context)) await connect();
      else await refreshSessions();
    } catch (e) { if (version === connectionVersion) report(e); }
  }
  function followSessions() {
    clearTimeout(sessionsTimer);
    const version = connectionVersion;
    sessionsTimer = setTimeout(async () => {
      try {
        if (!isPageHidden()) await refreshSessions();
      }
      catch (e) { if (version === connectionVersion) report(e); }
      finally { if (!disposed && version === connectionVersion) followSessions(); }
    }, 2500);
  }
  async function connect() {
    const version = ++connectionVersion;
    releasePreviews();
    cancelViewing();
    clearTimeout(sessionsTimer);
    connecting.value = true;
    connected.value = false;
    error.value = "";
    try {
      const next = await host.load();
      if (disposed || version !== connectionVersion) return;
      if (context && identity(next) !== identity(context)) {
        clearPreviewScope();
        events.clear();
        legacy.clear();
        legacyResources.clear();
        knownTools.clear();
        knownMessages.clear();
        lastModelBySession.clear();
        projections.clear();
        expandedMessages.clear();
        pendingSends.clear();
        pendingContinues.clear();
        snapshotTickets.clear();
        pendingBranches.clear();
        branchBusy.clear();
        statusVersions.clear();
        for (const key of Object.keys(earlier)) delete earlier[key];
        for (const key of Object.keys(observed)) delete observed[key];
        for (const key of Object.keys(historyMore)) delete historyMore[key];
        for (const key of Object.keys(attachmentNames)) delete attachmentNames[key];
        for (const key of Object.keys(selectedSkills)) delete selectedSkills[key];
        for (const key of Object.keys(selectedMemories)) delete selectedMemories[key];
        for (const key of Object.keys(sessionSkills)) delete sessionSkills[key];
        for (const key of Object.keys(skillsLoading)) delete skillsLoading[key];
        for (const key of Object.keys(skillsError)) delete skillsError[key];
        skillsLoaded.clear();
        for (const ctrl of skillControllers.values()) ctrl.abort();
        skillControllers.clear();
        before.clear();
        attachments.clear();
        state.messages = {};
        state.resources = {};
        state.sessions = [];
        selectedId.value = "";
        deskSnapshot = null;
      }
      context = next;
      draftScope.value = JSON.stringify([next.instanceId, next.boundBotId, next.profileUserId, next.sessionId, next.characterPackId]);
      connectionLabel.value = `${next.instanceId} / ${next.boundBotId}`;
      api = createWorkbenchApi(host, context);
      ensureDeskSnapshotBridge();
      if (!deskSnapshot && unlistenDeskSnapshot && host.sendPetCommand) {
        void host.sendPetCommand("requestSnapshot").catch(() => {});
      }
      await refreshSessions();
      if (disposed || version !== connectionVersion) return;
      connected.value = true;
      bindVisibility();
      followSessions();
      if (!state.sessions.some((s) => s.id === selectedId.value))
        selectedId.value = "character";
      else void loadSelection();
    } catch (e) {
      if (version === connectionVersion) report(e);
    } finally {
      if (version === connectionVersion) connecting.value = false;
    }
  }
  async function readSnapshot(id: string, localApi = api, signal?: AbortSignal) {
    const version = connectionVersion, selection = generation;
    const ticket = (snapshotTickets.get(id) ?? 0) + 1;
    snapshotTickets.set(id, ticket);
    const value = await localApi.request('/state', selectedAgent(id), undefined, {}, signal);
    if (disposed || version !== connectionVersion || localApi !== api || selection !== generation ||
        id !== selectedId.value || signal?.aborted || snapshotTickets.get(id) !== ticket) return false;
    const session = state.sessions.find(s => s.id === id);
    if (!session || !applyRunSnapshot(session, value)) return false;
    session.status = runStatus(value.status || 'idle');
    session.usage = value.usage;
    session.project = value.project_context;
    statusVersions.set(id, (statusVersions.get(id) ?? 0) + 1);
    return true;
  }
  async function loadSelection() {
    cancelViewing();
    if (!connected.value || !selectedId.value) return;
    const id = selectedId.value,
      ticket = generation;
    controller = new AbortController();
    const signal = controller.signal;
    const selectedSession = state.sessions.find(s => s.id === id);
    if (selectedSession) selectedSession.snapshotReady = false;
    collaboration.select(api, selectedAgent(id));
    const current = () => !disposed && ticket === generation && !signal.aborted;
    let first = true;
    let snapshotPending = false;
    let snapshotError = "";
    let lastSnapshot = 0;
    const refreshSnapshot = (isActive: boolean) => {
      const interval = isActive ? 1000 : 1200;
      if (snapshotPending || (!first && isPageHidden() && !isActive) || (!first && Date.now() - lastSnapshot < interval)) return;
      snapshotPending = true;
      lastSnapshot = Date.now();
      void readSnapshot(id, api, signal).then(() => {
        if (!current()) return;
        snapshotError = "";
      }).catch(e => { if (current()) { snapshotError = String(e); report(e); } }).finally(() => { snapshotPending = false; });
    };
    const isSessionActive = (session: SessionView | undefined) => {
      const tail = state.messages[id]?.at(-1);
      return Boolean(
        (session && ["running", "queued"].includes(session.status)) ||
        LIVE_PHASES.includes(tail?.phase || "") ||
        tail?.tools?.some(t => t.status === "running"),
      );
    };
    const mergeEvents = (existing: ViewEvent[], incoming: ViewEvent[]) => {
      if (!incoming.length) return existing;
      if (!existing.length) {
        let sorted = true;
        for (let i = 1; i < incoming.length; i++) {
          if (incoming[i].sequence <= incoming[i - 1].sequence) { sorted = false; break; }
        }
        if (sorted) return [...incoming];
      } else {
        const lastSeq = existing[existing.length - 1].sequence;
        let strictlyAfter = incoming[0].sequence > lastSeq;
        if (strictlyAfter) {
          for (let i = 1; i < incoming.length; i++) {
            if (incoming[i].sequence <= incoming[i - 1].sequence) { strictlyAfter = false; break; }
          }
        }
        if (strictlyAfter) return [...existing, ...incoming];
      }
      const unique = new Map(existing.map((e) => [e.sequence, e]));
      for (const event of incoming) unique.set(event.sequence, event);
      return [...unique.values()].sort((a, b) => a.sequence - b.sequence);
    };
    const updateLatestModel = (rows: ViewEvent[], incoming: ViewEvent[], scanAll: boolean) => {
      const source = scanAll ? rows : incoming;
      for (let i = source.length - 1; i >= 0; i--) {
        const e = source[i];
        if ((e.type === "run_start" || e.type === "model_request" || e.type === "model_start") && e.data.model) {
          lastModelBySession.set(id, String(e.data.model));
          return;
        }
      }
    };
    let polling = false;
    const poll = async () => {
      if (polling || !current()) return;
      polling = true;
      try {
        const cached = events.get(id) ?? [];
        const preSession = state.sessions.find((s) => s.id === id);
        // A slow status snapshot must never hold the next text/trace page.
        refreshSnapshot(isSessionActive(preSession));
        const prefix = preSession?.branch?.prefix_history_available === true;
        const [page] = await Promise.all([api.events(
          selectedAgent(id),
          { ...(first && !cached.length ? { latest: true } : { after: cached.at(-1)?.sequence ?? 0 }),
            ...(prefix ? { view:'local' } : {}) },
          signal,
        ), first && prefix && !legacy.has(id) ? history(true) : Promise.resolve()]);
        if (!current()) return;
        const incoming = page.events;
        if (first || incoming.length) {
          const merged = incoming.length ? mergeEvents(events.get(id) ?? [], incoming) : (events.get(id) ?? []);
          if (incoming.length || !events.has(id)) events.set(id, merged);
          updateLatestModel(merged, incoming, first && !lastModelBySession.has(id));
          render(id);
        }
        if (first && !cached.length) earlier[id] = page.has_more;
        // Older desktop dialogue can live entirely before the event boundary.
        // Read the branch's own bounded history, never the parent's live feed.
        if (first && !prefix && preSession?.branch && !page.has_more && !legacy.has(id) &&
            !(state.messages[id] ?? []).some(m => m.role === 'user' || m.role === 'assistant')) {
          await history();
          if (!current()) return;
        }
        observed[id] = true;
        first = false;
        const session = state.sessions.find((s) => s.id === id)!;
        const latestModel = lastModelBySession.get(id);
        if (latestModel && session.model !== latestModel) session.model = latestModel;
        error.value = snapshotError;
        const active = isSessionActive(session);
        const hidden = isPageHidden();
        const delay = page.has_more ? 30 : hidden ? (active ? 1500 : 15000) : active ? 160 : 1200;
        timer = setTimeout(poll, delay);
      } catch (e) {
        if (current()) {
          report(e);
          timer = setTimeout(poll, 3000);
        }
      } finally {
        polling = false;
      }
    };
    wakeViewing = () => {
      if (!current() || polling) return;
      clearTimeout(timer);
      void poll();
    };
    void poll();
  }
  watch(selectedId, clearPreviewScope, {flush:'sync'});
  watch(selectedId, () => {
    windowAnchor.value = "";
    error.value = "";
    void loadSelection();
  });
  async function older() {
    if (windowStart.value > 0) {
      windowAnchor.value = allMessages.value[Math.max(0, windowStart.value - 100)].id;
      return;
    }
    const id = selectedId.value,
      ticket = generation,
      list = events.get(id) ?? [];
    try {
      const page = await api.events(
        selectedAgent(id),
        { before: list[0]?.sequence ?? Number.MAX_SAFE_INTEGER,
          ...(selected.value?.branch?.prefix_history_available ? {view:'local'} : {}) },
        controller!.signal,
      );
      if (ticket !== generation) return;
      const merged = new Map(
        [...(events.get(id) ?? []), ...page.events].map((e) => [e.sequence, e]),
      );
      events.set(
        id,
        [...merged.values()].sort((a, b) => a.sequence - b.sequence),
      );
      earlier[id] = page.has_more;
      render(id);
      windowAnchor.value = allMessages.value[0]?.id ?? "";
    } catch (e) { if (ticket === generation) throw e; }
  }
  async function history(firstPage = false) {
    const id = selectedId.value,
      ticket = generation,
      key = `${connectionVersion}:${ticket}:${id}`;
    const prefix = selected.value?.branch?.prefix_history_available === true;
    if (readingHistory.has(key) || historyMore[id] === false) return;
    readingHistory.add(key);
    try {
      const page = await api.request(
        "/history",
        selectedAgent(id),
        undefined,
        { ...(before.has(id) ? { before: before.get(id)! } : {}), ...(prefix ? {view:'fork_prefix'} : {}) },
      );
      if (ticket !== generation) return;
      const items: ResourceView[] = [];
      const rows: MessageView[] = page.messages.map((m: Record<string, any>) => {
        const attachments = (m.attachments ?? []).filter((a: Record<string, any>) => a.handle);
        for (const a of attachments) items.push({id:a.handle,name:a.title,path:a.handle,kind:"code",description:"历史消息附件",content:""});
        const historySkills = normalizeSkillNames(m.requested_skills ?? m.memory_metadata?.requested_skills);
        const historyMemories = normalizeRequestedMemories(m.requested_memories ?? m.memory_metadata?.requested_memories);
        return {
          id: `${prefix ? 'fork-prefix' : 'history'}:${m.seq_no}`,
          branchable: !prefix && m.role === 'user',
          forkAfterId: !prefix && m.fork_after_available === true && ['user','assistant'].includes(m.role) ? `history:${m.seq_no}` : undefined,
          role: ["assistant", "user"].includes(m.role) ? m.role : "event",
          speaker: m.role === "assistant" ? selected.value!.speaker : m.memory_metadata?.actor_display_name || (m.role === "user" ? "我" : "系统记录"),
          time: new Date(m.timestamp * 1000).toLocaleString(),
          text: m.content,
          ...(historySkills.length ? { requestedSkills: historySkills } : {}),
          ...(historyMemories.length ? { requestedMemories: historyMemories } : {}),
          resources: attachments.map((a:Record<string,any>) => a.handle),
        };
      });
      legacyResources.set(id,[...(legacyResources.get(id) ?? []), ...items]);
      legacy.set(id, [...rows, ...(legacy.get(id) ?? [])]);
      if (page.next_before_seq) before.set(id, page.next_before_seq);
      historyMore[id] = page.has_more;
      render(id);
      if (!firstPage) windowAnchor.value = allMessages.value[0]?.id ?? "";
    } finally {
      readingHistory.delete(key);
    }
  }
  async function loadEarlier() {
    if (loadingEarlier.value || !hasEarlier.value || !connected.value) return;
    const ticket = generation;
    loadingEarlier.value = true;
    historyError.value = "";
    try { if (more.value) await older(); else await history(); }
    catch (e) { if (ticket === generation) historyError.value = e instanceof Error ? e.message : String(e); }
    finally { if (ticket === generation) loadingEarlier.value = false; }
  }
  // Only opening a new form resets an unresolved intent; rendering and retrying do not.
  function beginCreate() { pendingCreate = undefined; }
  async function create(name: string, project: ProjectChoice = {}) {
    const version = connectionVersion;
    const signature = JSON.stringify([name, project.project_id ?? '', project.path ?? '']);
    if (!pendingCreate || pendingCreate.version !== version || pendingCreate.signature !== signature)
      pendingCreate = { version, signature, requestId: crypto.randomUUID() };
    const intent = pendingCreate;
    const result = await api.request("/sessions", "", {
      name,
      ...project,
      request_id: intent.requestId,
    });
    // Keep the key through sidebar failures too: the session may already exist.
    if (version !== connectionVersion || !await refreshSessions()) return;
    if (disposed || version !== connectionVersion || pendingCreate !== intent) return;
    pendingCreate = undefined;
    selectedId.value = result.agent_id;
    archived.value = false;
    query.value = "";
  }
  async function projects(id = selectedId.value, working = false): Promise<ProjectOption[]> {
    const result = await api.request("/projects", selectedAgent(id), undefined, {working});
    return result.workspaces;
  }
  async function selectProject(id: string, choice: ProjectChoice) {
    const version = connectionVersion;
    await api.request("/projects", selectedAgent(id), {
      action: choice.path ? "bind" : choice.project_id ? "select" : "clear", ...choice,
    });
    if (!disposed && version === connectionVersion) await refreshSessions();
    if (!disposed && version === connectionVersion && id === selectedId.value) void loadSelection();
  }
  async function rename(name: string) {
    const id = selectedId.value, version = connectionVersion;
    await api.request(`/sessions/${encodeURIComponent(id)}/action`, id, {
      action: "rename",
      name,
    });
    if (version !== connectionVersion || !await refreshSessions()) return;
    render(id);
  }
  async function archive() {
    const id = selectedId.value, version = connectionVersion,
      selection = generation, session = selected.value!;
    await api.request(`/sessions/${encodeURIComponent(id)}/action`, id, {
      action: session.archived ? "restore" : "archive",
    });
    if (version !== connectionVersion || !await refreshSessions()) return false;
    // Refresh the sidebar, but never navigate a newer selection (including A→B→A).
    if (disposed || version !== connectionVersion || selection !== generation || id !== selectedId.value) return false;
    selectedId.value =
      state.sessions.find((s) => s.archived === archived.value)?.id ?? "";
    return true;
  }
  // A successful return reports whether the original composer text may clear;
  // false still means the request was accepted, but its input/connection changed.
  async function send(text: string) {
    const id = selectedId.value, localApi = api,
      agentId = selectedAgent(id),
      ids = [...(attachments.get(id) ?? [])],
      skills = normalizeSkillNames(selectedSkills[id]),
      memories = normalizeRequestedMemories(selectedMemories[id]),
      memoryPayload = toRequestedMemoryPayload(memories),
      signature = JSON.stringify([text, ids, skills, memoryPayload]);
    const previous = pendingSends.get(id);
    const requestId = previous?.signature === signature ? previous.requestId : crypto.randomUUID();
    pendingSends.set(id, { signature, requestId });
    const roleTurnContext = agentId ? {} : extractRoleTurnContext(deskSnapshot, context);
    await localApi.request("/messages", agentId, {
      message: text,
      request_id: requestId,
      attachment_ids: ids,
      ...(skills.length ? { requested_skills: skills } : {}),
      ...(memoryPayload.length ? { requested_memories: memoryPayload } : {}),
      ...roleTurnContext,
    });
    if (api !== localApi || disposed) return false;
    // Acceptance is not execution state; the next /state owns run and status.
    pendingSends.delete(id);
    const current = attachments.get(id) ?? [];
    const names = attachmentNames[id] ?? [];
    const currentSkills = normalizeSkillNames(selectedSkills[id]);
    const currentMemories = normalizeRequestedMemories(selectedMemories[id]);
    const sameAttachments = current.length === ids.length && current.every((item, index) => item === ids[index]);
    const sameSkills = currentSkills.length === skills.length && currentSkills.every((item, index) => item === skills[index]);
    const sentMemoryKeys = new Set(memories.map(memoryRefKey));
    const sameMemories =
      currentMemories.length === memories.length &&
      currentMemories.every((item, index) => memoryRefKey(item) === memoryRefKey(memories[index]));
    const clearDraft = sameAttachments && sameSkills && sameMemories;
    attachmentNames[id] = names.filter((_, i) => !ids.includes(current[i]));
    attachments.set(id, current.filter((item) => !ids.includes(item)));
    selectedSkills[id] = currentSkills.filter((item) => !skills.includes(item));
    selectedMemories[id] = currentMemories.filter((item) => !sentMemoryKeys.has(memoryRefKey(item)));
    if (id === selectedId.value) void loadSelection();
    // The receipt accepted the submitted text/files, not a newly edited input.
    return clearDraft;
  }
  async function controlRun(action: 'stop' | 'continue') {
    const session = selected.value, localApi = api, selection = generation;
    if (!session || session.controlBusy) return false;
    if (!exactRun(session)) throw Error('请等待当前运行状态读取完成。');
    if (action === 'continue' && !session.recovery?.continuable) throw Error(session.recovery?.continue_block_reason || '当前运行不可继续。');
    if (action === 'stop' && session.recovery?.stage && !session.recovery.stoppable) throw Error('当前运行不可停止。');
    const body = {run_id:session.runId, expected_execution_epoch:session.executionEpoch, expected_revision:session.stateRevision};
    const scope = identity(context);
    const key = JSON.stringify([scope, session.id, body]);
    session.controlBusy = true;
    session.controlError = '';
    const current = () => !disposed && api === localApi && selection === generation && selectedId.value === session.id;
    try {
      let requestId = pendingContinues.get(key);
      if (action === 'continue' && !requestId) { requestId = await continueRequestId(scope, key); pendingContinues.set(key, requestId); }
      if (!current()) return false;
      await localApi.request('/' + action, selectedAgent(session.id), {...body, ...(action === 'continue' ? {request_id:requestId} : {})});
      if (!current()) return false;
      // A receipt only means acceptance. Read back authority, never synthesize running/stopped.
      await readSnapshot(session.id, localApi);
      return current();
    } catch (e) {
      if (current()) {
        session.controlError = String(e);
        // CAS conflicts and ambiguous receipts both require a fresh snapshot; do not resend.
        try { await readSnapshot(session.id, localApi); } catch { /* keep original failure */ }
      }
      return false;
    } finally { session.controlBusy = false; }
  }
  const stop = () => controlRun('stop');
  const continueRun = () => controlRun('continue');
  const branch = (message: MessageView, text: string) => applyBranch(message, {mode:'edit',text});
  const forkAfter = (message: MessageView) => applyBranch(message, {mode:'fork_after'});
  async function applyBranch(message: MessageView, action: {mode:'edit';text:string} | {mode:'fork_after'}) {
    const id = selectedId.value, localApi = api, version = connectionVersion, epoch = selectionEpoch;
    const eventId = action.mode === 'edit' ? message.id : message.forkAfterId;
    if (action.mode === 'edit' && message.role !== 'user' || !eventId || !/^(event|history):\d+$/.test(eventId))
      throw Error(action.mode === 'edit' ? '没有找到这条消息的原始记录。' : '此节点没有可用的分支记录。');
    if (branchBusy.has(id)) throw Error('此会话正在创建分支，请稍候。');
    const body = action.mode === 'edit' ? {text:action.text} : {mode:action.mode};
    const signature = JSON.stringify([id, eventId, body]);
    const intent = pendingBranches.get(signature) ?? {requestId: crypto.randomUUID()};
    const token = Symbol();
    const current = () => !disposed && api === localApi && version === connectionVersion && epoch === selectionEpoch;
    pendingBranches.set(signature, intent); branchBusy.set(id, token);
    try {
      if (!intent.targetId) {
        const result = await localApi.request('/branches', selectedAgent(id), {event_id:eventId, ...body, request_id:intent.requestId});
        if (result.ok !== true || typeof result.agent_id !== 'string' || !result.agent_id.trim() || result.agent_id === id ||
          (action.mode === 'fork_after' && (result.branch?.mode !== 'fork_after' || result.run_id)))
          throw Error('未收到有效的分支回执，请保留当前内容重试。');
        intent.targetId = result.agent_id;
      }
      if (!current()) return false;
      let refreshed = false;
      try { refreshed = await refreshSessions(true); } catch { /* A read failure does not reverse the write. */ }
      if (!current()) return false;
      if (!refreshed || !state.sessions.some(s => s.id === intent.targetId))
        throw Error('已收到分支回执，暂时未能打开新会话。保持内容不变重试，只会重新读取会话列表。');
      pendingBranches.delete(signature);
      selectedId.value = intent.targetId!;
      archived.value = false; query.value = '';
      return true;
    } finally { if (branchBusy.get(id) === token) branchBusy.delete(id); }
  }
  async function choose(input?: { files: File[] } | { paths: string[] }) {
    const id = selectedId.value, version = connectionVersion, localContext = { ...context }, localApi = api;
    if (!connected.value || !localApi || selected.value?.archived) throw Error('请先连接并选择未归档会话。');
    const result = input && 'files' in input ? await localApi.upload(selectedAgent(id), input.files)
      : input && 'paths' in input ? await host.importPaths!(localContext, selectedAgent(id), input.paths)
      : await host.choose(localContext, selectedAgent(id));
    if (disposed || version !== connectionVersion) return;
    const existing = attachments.get(id) ?? [];
    for (const item of result.items)
      if (item.attachment_id && !existing.includes(item.attachment_id)) {
        existing.push(item.attachment_id);
        attachmentNames[id] ??= [];
        attachmentNames[id].push(
          item.origin_name || item.title || item.attachment_handle,
        );
      }
    attachments.set(id, existing);
    if (result.skipped?.length)
      throw Error(`${result.skipped.length} 个附件未导入。`);
  }
  function clearAttachments() {
    attachments.delete(selectedId.value);
    attachmentNames[selectedId.value] = [];
  }
  function removeAttachment(index: number) {
    attachments.get(selectedId.value)?.splice(index, 1);
    attachmentNames[selectedId.value]?.splice(index, 1);
  }
  async function loadSkills(_force = false) {
    const id = selectedId.value, localApi = api, version = connectionVersion;
    if (!id || !localApi || disposed) return;
    const hasCache = skillsLoaded.has(id) && !skillsError[id];
    skillControllers.get(id)?.abort();
    const controller = new AbortController();
    skillControllers.set(id, controller);
    if (!hasCache) {
      skillsLoading[id] = true;
      skillsError[id] = "";
    }
    try {
      const data = await localApi.skills(selectedAgent(id), controller.signal);
      if (disposed || api !== localApi || version !== connectionVersion || skillControllers.get(id) !== controller) return;
      const raw = Array.isArray(data?.skills) ? data.skills : [];
      sessionSkills[id] = raw
        .filter((item: unknown): item is Record<string, unknown> => !!item && typeof item === "object" && typeof (item as Record<string, unknown>).name === "string" && !!(item as Record<string, unknown>).name)
        .map((item: Record<string, unknown>) => ({
          name: String(item.name).trim(),
          description: typeof item.description === "string" ? item.description.trim() : "",
          source: typeof item.source === "string" ? item.source : undefined,
          revision: typeof item.revision === "string" ? item.revision : undefined,
        }));
      skillsLoaded.add(id);
      skillsError[id] = "";
      if (data?.status === "unavailable" && !sessionSkills[id].length) {
        skillsError[id] = "当前会话暂无可预载技能。";
      }
    } catch (e) {
      if (disposed || api !== localApi || version !== connectionVersion || skillControllers.get(id) !== controller) return;
      if ((e as { name?: string })?.name === "AbortError") return;
      if (!hasCache) skillsError[id] = "暂未读取到当前会话的可用技能列表。";
    } finally {
      if (skillControllers.get(id) === controller) {
        skillControllers.delete(id);
        skillsLoading[id] = false;
      }
    }
  }
  const memoryApi = computed(() => {
    const currentApi = api;
    if (!connected.value || !currentApi) return undefined;
    return {
      conversations: (agent = "", signal?: AbortSignal) =>
        currentApi.memoryConversations(agent, signal),
      cards: (agent = "", query: Record<string, string | number | boolean> = {}, signal?: AbortSignal) =>
        currentApi.memoryCards(agent, query, signal),
      card: (agent = "", query: Record<string, string | number | boolean> = {}, signal?: AbortSignal) =>
        currentApi.memoryCard(agent, query, signal),
      sources: (agent = "", query: Record<string, string | number | boolean> = {}, signal?: AbortSignal) =>
        currentApi.memorySources(agent, query, signal),
    };
  });
  const collaborationApi = computed(() => {
    const currentApi = api;
    if (!connected.value || !currentApi) return undefined;
    return {
      participants: (query: { include_archived?: boolean; cursor?: string; limit?: number } = {}, signal?: AbortSignal) =>
        currentApi.collaborationParticipants(query, signal),
      rooms: (query: { include_archived?: boolean; cursor?: string; limit?: number } = {}, signal?: AbortSignal) =>
        currentApi.collaborationRooms(query, signal),
      createRoom: (
        body: { request_id: string; title: string; announcement?: string; participants?: string[] },
        signal?: AbortSignal,
      ) => currentApi.collaborationCreateRoom(body, signal),
      room: (roomId: string, signal?: AbortSignal) =>
        currentApi.collaborationRoom(roomId, signal),
      roomAction: (
        roomId: string,
        body: {
          request_id: string;
          expected_revision: number;
          action: "set_announcement" | "archive" | "dissolve";
          announcement?: string;
        },
        signal?: AbortSignal,
      ) => currentApi.collaborationRoomAction(roomId, body, signal),
      inviteMembers: (
        roomId: string,
        body: { request_id: string; expected_revision: number; participants: string[] },
        signal?: AbortSignal,
      ) => currentApi.collaborationInviteMembers(roomId, body, signal),
      removeMember: (
        roomId: string,
        membershipId: string,
        body: { request_id: string; expected_revision: number },
        signal?: AbortSignal,
      ) => currentApi.collaborationRemoveMember(roomId, membershipId, body, signal),
      messages: (
        roomId: string,
        query: { after_seq?: number; cursor?: string; limit?: number } = {},
        signal?: AbortSignal,
      ) => currentApi.collaborationRoomMessages(roomId, query, signal),
      postMessage: (
        roomId: string,
        body: RoomPostBody,
        signal?: AbortSignal,
      ) => currentApi.collaborationPostMessage(roomId, body, signal),
      wakeMembers: (
        roomId: string,
        body: {
          request_id: string;
          membership_ids: string[];
          order?: "parallel" | "serial";
          body?: string;
        },
        signal?: AbortSignal,
      ) => currentApi.collaborationWakeMembers(roomId, body, signal),
      wakes: (roomId: string, query: { after_seq?: number; limit?: number } = {}, signal?: AbortSignal) =>
        currentApi.collaborationRoomWakes(roomId, query, signal),
      p2pThreads: (query: { cursor?: string; limit?: number } = {}, signal?: AbortSignal) =>
        currentApi.collaborationP2pThreads(query, signal),
      p2pMessages: (
        query: { thread_ref?: string; before_id?: number; after_id?: number; limit?: number } = {},
        signal?: AbortSignal,
      ) => currentApi.collaborationP2pMessages(query, signal),
      p2pMessage: (messageRef: string, signal?: AbortSignal) =>
        currentApi.collaborationP2pMessage(messageRef, signal),
      resourceBlob: (roomId: string, grantRef: string, signal?: AbortSignal) =>
        currentApi.collaborationResourceBlob(roomId, grantRef, signal),
    };
  });
  function addSkill(name: string) {
    const id = selectedId.value;
    const trimmed = name.trim();
    if (!id || !trimmed) return;
    const current = normalizeSkillNames(selectedSkills[id]);
    if (current.includes(trimmed) || current.length >= MAX_SELECTED_SKILLS) return;
    selectedSkills[id] = [...current, trimmed];
  }
  function removeSkill(name: string) {
    const id = selectedId.value;
    if (!id) return;
    const current = selectedSkills[id] ?? [];
    selectedSkills[id] = current.filter((item) => item !== name);
  }
  function clearSkills() {
    const id = selectedId.value;
    if (id) selectedSkills[id] = [];
  }
  function addMemory(ref: RequestedMemoryRef, sessionId?: string) {
    const id = sessionId || selectedId.value;
    const normalized = normalizeRequestedMemories([ref])[0];
    if (!id || !normalized) return;
    const current = normalizeRequestedMemories(selectedMemories[id]);
    const key = memoryRefKey(normalized);
    if (current.some((item) => memoryRefKey(item) === key)) return;
    if (current.length >= MAX_SELECTED_MEMORIES) {
      selectedMemories[id] = [...current.slice(1), normalized];
      return;
    }
    selectedMemories[id] = [...current, normalized];
  }
  function removeMemory(ref: Pick<RequestedMemoryRef, "memory_id" | "conversation">) {
    const id = selectedId.value;
    if (!id) return;
    const key = memoryRefKey(ref);
    selectedMemories[id] = (selectedMemories[id] ?? []).filter((item) => memoryRefKey(item) !== key);
  }
  function clearMemories() {
    const id = selectedId.value;
    if (id) selectedMemories[id] = [];
  }
  async function expandTool(tool: ToolView, moreOutput = false) {
    const id = selectedId.value, localApi = api, version = connectionVersion;
    const key = `${version}:${id}:${tool.id}`;
    const current = () => !disposed && api === localApi && version === connectionVersion && id === selectedId.value;
    if (readingTools.has(key)) return;
    readingTools.add(key);
    try {
      if (tool.inputText === undefined && tool.inputSequence) {
        const data = await localApi.content(selectedAgent(id), tool.inputSequence);
        if (!current()) return;
        tool.inputText = data.text;
      }
      if (tool.resultSequence && (moreOutput || !tool.outputLoaded)) {
        const data = await localApi.content(
          selectedAgent(id),
          tool.resultSequence,
          moreOutput ? (tool.outputOffset ?? 0) : 0,
        );
        if (!current()) return;
        tool.output = (moreOutput ? tool.output : "") + data.text;
        tool.outputLoaded = true;
        tool.outputOffset = data.next_offset;
        tool.outputTotal = data.total;
      }
      tool.error = "";
    } catch (e) {
      if (current()) tool.error = String(e);
    } finally {
      readingTools.delete(key);
    }
  }
  async function processOutput(tool: ToolView) {
    const id = selectedId.value, localApi = api, version = connectionVersion;
    const key = `${version}:${id}:${tool.id}`;
    if (readingProcesses.has(key)) return;
    readingProcesses.add(key);
    try {
      const data = await localApi.request(
        `/activity/${tool.resultSequence}`,
        selectedAgent(id),
        undefined,
        tool.cursor ? { cursor: tool.cursor } : {},
      );
      if (disposed || api !== localApi || version !== connectionVersion || id !== selectedId.value) return;
      tool.processOutput = ((tool.processOutput ?? "") + data.tail).slice(-64000);
      tool.cursor = data.next_cursor;
      tool.processStatus = runStatus(data.status);
      tool.processExitCode =
        typeof data.exit_code === "number" ? data.exit_code : undefined;
      tool.processReason = data.reason || "";
      tool.processProgress = data.progress;
      tool.processError = "";
    } catch (e) {
      if (!disposed && api === localApi && version === connectionVersion && id === selectedId.value) tool.processError = String(e);
    } finally {
      readingProcesses.delete(key);
    }
  }
  async function expandMessage(message: MessageView) {
    if (!message.sequence) return;
    const id = selectedId.value, localApi = api, version = connectionVersion;
    const key = `${version}:${id}:${message.sequence}`;
    if (readingMessages.has(key)) return;
    readingMessages.add(key);
    message.textLoading = true;
    message.textError = '';
    const current = () => !disposed && api === localApi && version === connectionVersion && id === selectedId.value;
    try {
      const data = await localApi.content(
        selectedAgent(id), message.sequence, message.textOffset ?? 0,
      );
      if (!current()) return;
      message.text = (message.textOffset ? message.text : '') + data.text;
      message.textOffset = data.next_offset;
      message.textTotal = data.total;
      expandedMessages.set(`${id}:${message.sequence}`, {text: message.text, textOffset: data.next_offset, textTotal: data.total});
      render(id);
    } catch (error) {
      if (current()) message.textError = String(error);
    } finally {
      message.textLoading = false;
      readingMessages.delete(key);
    }
  }
  async function openResource(id: string) {
    const sessionId = selectedId.value,
      agent = selectedAgent(sessionId);
    const target = state.resources[sessionId]?.find((r) => r.id === id);
    if (!target) return;
    if (previewRead?.sessionId === sessionId && previewRead.target === target) return;
    if (viewerTarget === target && target.loaded) return;
    releasePreviews();
    const version = ++previewVersion;
    if (target.loaded) return;
    const read = { sessionId, target, controller: new AbortController() };
    previewRead = read;
    const signal = read.controller.signal, localApi = api, connection = connectionVersion;
    const current = () => !disposed && !signal.aborted && version === previewVersion &&
      selectedId.value === sessionId && localApi === api && connection === connectionVersion;
    target.error = undefined;
    try {
      if (target.kind === "diff") {
        const data = await localApi.request("/diff", agent, undefined, {}, signal);
        if (!current()) return;
        Object.assign(target, {
          content: data.text,
          diffSections: data.sections,
          description: "工作区当前改动 · 不代表本任务独占",
          loaded: true,
          truncated: data.truncated,
        });
        return;
      }
      const lease = previewCache.acquire(id, {retry:true});
      viewerLease = lease; viewerTarget = target;
      // A recorded image hint may select the loading layout, never authorize bytes.
      if (target.imageCandidate) target.kind = 'image';
      await lease.ready;
      if (!current()) return;
      if (lease.state.status !== 'ready') {
        if (lease.state.error) target.error = lease.state.error;
        return;
      }
      const data = lease.state.metadata!;
      const binary = binaryKind(data.mime_type);
      if (binary) {
        const blob = await localApi.binaryPreview(agent, id, data, signal);
        if (!current()) return;
        if (binary === 'pdf') target.pdfBlob = blob;
        else viewerBinaryUrl = URL.createObjectURL(blob);
      }
      Object.assign(target, {
        ...resourceMetadata(data),
        url: viewerBinaryUrl ?? lease.state.url,
        tableRows: data.table_rows,
        content: data.text ?? "",
        loaded: true,
        truncated: data.truncated,
      });
    } catch (e) {
      if (current()) target.error = String(e);
    } finally { if (previewRead === read) previewRead = undefined; }
  }
  async function diff() {
    const id = selectedId.value;
    state.resources[id] ??= [];
    const existing = state.resources[id].find((r) => r.id === "worktree");
    if (existing) existing.loaded = false;
    else
      state.resources[id].push({
        id: "worktree",
        name: "工作区当前改动",
        kind: "diff",
        path: "当前项目 / 执行工作区",
        description: "当前 Git 差异",
        content: "",
      });
    await openResource("worktree");
  }
  function releasePreviews() {
    previewVersion++;
    previewRead?.controller.abort();
    previewRead = undefined;
    if (viewerBinaryUrl) { URL.revokeObjectURL(viewerBinaryUrl); viewerBinaryUrl = undefined; }
    viewerLease?.release(); viewerLease = undefined;
    if (viewerTarget) { viewerTarget.url = undefined; viewerTarget.pdfBlob = undefined; viewerTarget.loaded = false; }
    viewerTarget = undefined;
  }
  function clearPreviewScope() { releasePreviews(); previewCache.clear(); }
  return {
    state,
    collaboration,
    branch,
    forkAfter,
    selectedId,
    selected,
    sessions,
    messages,
    resources,
    query,
    archived,
    error,
    connecting,
    connected,
    // Only expose the pack from the successfully verified connection; never infer it
    // from a display name or parse the opaque draft scope in a view component.
    characterPackId: computed(() => connected.value ? context.characterPackId : ''),
    // In-window settings read through the same verified connection; the view builds its
    // admin data source from this, so it never guesses an origin or an archive identity.
    settingsContext: computed(() => connected.value ? context : null),
    connectionLabel,
    draftScope,
    hasEarlier,
    loadingEarlier,
    historyError,
    latest() { windowAnchor.value = ""; },
    holdReadingPosition() { if (!windowAnchor.value) windowAnchor.value = messages.value[0]?.id ?? ""; },
    attachmentNames,
    selectedSkills,
    selectedMemories,
    sessionSkills,
    skillsLoading,
    skillsError,
    loadSkills,
    addSkill,
    removeSkill,
    clearSkills,
    addMemory,
    removeMemory,
    clearMemories,
    memoryApi,
    collaborationApi,
    connect,
    validateConnection,
    projects,
    modelApi,
    promptApi,
    selectProject,
    beginCreate,
    create,
    rename,
    archive,
    send,
    stop,
    continueRun,
    choose,
    clearAttachments,
    removeAttachment,
    loadEarlier,
    expandTool,
    processOutput,
    expandMessage,
    openResource,
    acquireThumbnail,
    diff,
    settings: () => host.settings(),
    file: (resource: ResourceView, action: string) =>
      host.file(context, resource.id, resource.name, fileAction(action), selectedAgent(selectedId.value)),
    async revealSaved(path: string) {
      if (!host.revealSaved) throw Error('当前窗口不支持定位已保存文件。');
      await host.revealSaved(path);
    },
    releasePreviews,
    dispose() {
      disposed = true;
      unbindVisibility();
      unlistenDeskSnapshot?.();
      unlistenDeskSnapshot = null;
      deskSnapshot = null;
      cancelViewing();
      typing.reset();
      clearTimeout(sessionsTimer);
      clearPreviewScope();
      for (const ctrl of skillControllers.values()) ctrl.abort();
      skillControllers.clear();
    },
  };
}
