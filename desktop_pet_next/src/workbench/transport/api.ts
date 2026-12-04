import { readArtifactBlob } from "../../artifact-blob.js";
import { binaryKind, binaryLimits } from '../resources/preview-policy';
import type { RoomPostBody } from "../rooms/types";
import type { QqProfileInput } from "../settings/qq-profile";

const MAX_IMAGE_PREVIEW_BYTES = 24 * 1024 * 1024;

export interface ViewEvent {
  sequence: number;
  run_id: string;
  type: string;
  at: number;
  content_length: number;
  data: Record<string, any>;
}
export interface EventPage {
  events: ViewEvent[];
  cursor: number;
  has_more: boolean;
  previous_cursor: number | null;
}
export interface HostState {
  backendUrl: string;
  instanceId: string;
  boundBotId: string;
  profileUserId: string;
  sessionId: string;
  characterPackId: string;
}
export interface AdminResponse {
  ok: boolean;
  status: string;
  reason: string;
  httpStatus: number;
  contentType: string;
  body: string;
}
/** Receipt for one command executed by the pet window, scoped by operation id. */
export interface PetCommandReceipt {
  command: string;
  ok: boolean;
  status: string;
  reason: string;
}
export interface PetDockState {
  docked: boolean;
  mainVisible: boolean;
  reason?: string;
}
export interface PetCommandOptions {
  /** How long to wait for the pet window's reply; a silent run is not a success. */
  timeoutMs?: number;
}
export interface DeviceControlPort {
  /** Local computer-use / personal-browser Tauri commands; absent keeps the desk honest. */
  invoke(command: string, args?: Record<string, unknown>): Promise<Record<string, unknown>>;
}
export interface VoiceBindingPort {
  listPacks(): Promise<unknown>;
  assign(request: {
    packId: string;
    provider: string;
    profileId: string;
    notes?: string;
  }): Promise<unknown>;
  clear(packId: string): Promise<unknown>;
}
export interface CapabilitiesPort {
  openSkillsFolder(): Promise<unknown>;
  pickPluginPath(kind: "source" | "wheel"): Promise<Record<string, unknown>>;
}
export interface WorkbenchHost {
  importPaths?(state: HostState, agentId: string, paths: string[]): Promise<{ items: Record<string, any>[]; skipped?: Record<string, any>[] }>;
  listenDrops?(callback: (event: { type: string; paths?: string[] }) => void): Promise<() => void>;
  load(): Promise<HostState>;
  fetch(input: string, init?: RequestInit): Promise<Response>;
  settings(): Promise<unknown>;
  /** Listen for external requests asking this window to switch into a settings page. */
  listenOpenSettings?(callback: (page?: string) => void): Promise<() => void>;
  /** Scoped admin read/write used by the in-window settings views; absent hosts must degrade honestly. */
  admin?(request: { url: string; method?: string; body?: string }): Promise<AdminResponse>;
  /**
   * Native character-pack control. The pet window owns the switch (it reloads
   * its own art, expressions and assets), so the desk drives it through the
   * same `akane-next-settings-command` bridge the control center uses. Hosts
   * without these keep the 角色 page read-only instead of pretending.
   */
  characterPacks?(): Promise<unknown>;
  /**
   * Returns the pack id the pet window actually persisted, not the one asked
   * for. The host waits for that persisted value, because the pet window only
   * saves after it re-scans its registry — reading once right after the command
   * reports the previous pack and makes a successful switch look failed.
   */
  setCharacterPack?(packId: string): Promise<string>;
  /**
   * Live desk channel. Voice, perception and window scale live in the pet
   * window's runtime, and the backend settings catalog refuses to store them
   * (they are managed elsewhere), so the pet window pushes its snapshot here.
   * Hosts without it keep those pages read-only instead of showing zeros.
   */
  listenDeskSnapshot?(callback: (snapshot: Record<string, unknown>) => void): Promise<() => void>;
  /**
   * Lightweight playback progress pulses emitted separately from full snapshots
   * so lyric/cover payloads are not retransmitted every tick.
   */
  listenMusicProgress?(callback: (pulse: Record<string, unknown>) => void): Promise<() => void>;
  /**
   * Native desktop-pet dock control: hide `main` while docked inside Her Desk
   * or restore it back onto the desktop. Absent hosts stay honest and disabled.
   */
  getPetDockState?(): Promise<PetDockState>;
  setPetDocked?(docked: boolean): Promise<PetDockState>;
  listenPetDockState?(callback: (state: PetDockState) => void): Promise<() => void>;
  /**
   * Run one settings command in the pet window and resolve with its receipt.
   * The pet window is the only process that can apply these, so a command with
   * no reply is reported as unreached rather than assumed to have worked.
   */
  sendPetCommand?(command: string, value?: unknown, options?: PetCommandOptions): Promise<PetCommandReceipt>;
  /**
   * Native QQ onboarding for the local NapCat: detect the installation, pick a
   * folder, start it, or hand its private login URL to the OS browser. Only this
   * process can do that, and it never returns the URL or token to the page.
   * Hosts without the port keep the 消息 page report-only.
   */
  qqSetup?(
    action: string,
    binding: { backendUrl: string; botId: string },
    input?: QqProfileInput,
  ): Promise<Record<string, unknown>>;
  backendRestart?(
    action: "detect" | "restart",
    binding: { backendUrl: string; botId: string },
  ): Promise<Record<string, unknown>>;
  openWorkshop?(): Promise<unknown>;
  deviceControl?: DeviceControlPort;
  voiceBinding?: VoiceBindingPort;
  capabilities?: CapabilitiesPort;
  choose(
    state: HostState,
    agentId: string,
  ): Promise<{ items: Record<string, any>[]; skipped?: Record<string, any>[] }>;
  file(
    state: HostState,
    handle: string,
    name: string,
    action: import('./file-actions').FileAction,
    agentId: string,
  ): Promise<import('./file-actions').FileResult>;
  revealSaved?(path: string): Promise<void>;
}

export function createWorkbenchApi(host: WorkbenchHost, state: HostState) {
  const base = `${state.backendUrl.replace(/\/+$/, "")}/api/bots/${encodeURIComponent(state.boundBotId)}`;
  const identity = {
    real_user_id: state.profileUserId,
    user_id: state.sessionId,
    character_pack_id: state.characterPackId,
  };
  const collaborationIdentity = {
    user_id: state.sessionId,
    character_pack_id: state.characterPackId,
    ...(state.profileUserId ? { real_user_id: state.profileUserId } : {}),
  };
  function collaborationUrl(
    path: string,
    query: Record<string, string | number | boolean | undefined | null> = {},
    includeIdentity = true,
  ) {
    const target = new URL(base + "/workbench/collaboration" + path);
    const params = includeIdentity ? { ...collaborationIdentity, ...query } : query;
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === "") continue;
      target.searchParams.set(key, String(value));
    }
    return target.href;
  }
  async function collaborationRequest<T = any>(
    path: string,
    body?: Record<string, unknown>,
    query: Record<string, string | number | boolean | undefined | null> = {},
    signal?: AbortSignal,
  ): Promise<T> {
    const targetUrl = body
      ? collaborationUrl(path, query, false)
      : collaborationUrl(path, query, true);
    const response = await host.fetch(targetUrl, {
      signal,
      ...(body
        ? {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...collaborationIdentity, ...body }),
          }
        : {}),
    });
    let data: Record<string, any> = {};
    try {
      data = await response.json();
    } catch {
      data = {};
    }
    if (!response.ok || data.ok === false) {
      const code = String(data.detail || data.reason || `HTTP ${response.status}`);
      throw Object.assign(Error(code), {
        code,
        status: response.status,
        outcome: response.status < 500 ? "rejected" : "unknown",
      });
    }
    return data as T;
  }
  function url(
    path: string,
    agent = "",
    query: Record<string, string | number | boolean> = {},
  ) {
    const target = new URL(base + "/workbench" + path);
    for (const [key, value] of Object.entries({
      ...identity,
      agent_id: agent,
      ...query,
    }))
      target.searchParams.set(key, String(value));
    return target.href;
  }
  async function request(
    path: string,
    agent = "",
    body?: Record<string, unknown>,
    query = {},
    signal?: AbortSignal,
  ) {
    const read = async (requestSignal = signal) => {
      const response = await host.fetch(url(path, agent, query), {
        signal: requestSignal,
        ...(body
          ? {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ ...identity, agent_id: agent, ...body }),
            }
          : {}),
      });
      const data = await response.json();
      if (!response.ok || data.ok === false) {
        const code = String(data.detail || data.reason || `HTTP ${response.status}`);
        throw Object.assign(Error(code), { code,
          outcome: response.status < 500 ? 'rejected' : 'unknown' });
      }
      return data;
    };
    // Only repeatable live reads get a deadline; writes retain their original
    // receipt/unknown-outcome handling. Cover response.json(), not just headers.
    if (body || !["/events", "/state"].includes(path)) return read();
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let onAbort = () => {};
    const interrupted = new Promise<never>((_, reject) => {
      onAbort = () => {
        reject(new DOMException("Aborted", "AbortError"));
        controller.abort();
      };
      if (signal?.aborted) { onAbort(); return; }
      signal?.addEventListener("abort", onAbort, { once: true });
      timer = setTimeout(() => {
        reject(Error("工作台读取超时，正在重试刷新；这不代表已提交的操作失败。"));
        controller.abort();
      }, 10_000);
    });
    try {
      if (signal?.aborted) return await interrupted;
      return await Promise.race([read(controller.signal), interrupted]);
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    }
  }
  return {
    request,
    url,
    async upload(agent: string, files: File[]) {
      if (files.length > 24) throw Error('一次最多上传 24 个附件。');
      if (files.some(f => f.size > 300 * 1024 * 1024) || files.reduce((n, f) => n + f.size, 0) > 600 * 1024 * 1024)
        throw Error('附件超过大小限制（单文件 300 MiB，合计 600 MiB）。');
      const form = new FormData();
      for (const [key, value] of Object.entries({ ...identity, session_id: state.sessionId, agent_id: agent })) form.append(key, value);
      for (const file of files) form.append('files', file, file.name || 'clipboard.png');
      const response = await host.fetch(url('/attachments', agent), { method: 'POST', body: form });
      const data = await response.json();
      if (!response.ok || (data.ok === false && !data.items?.length)) throw Error(String(data.reason || data.detail || data.skipped?.[0]?.reason || `HTTP ${response.status}`));
      return data as { items: Record<string, any>[]; skipped?: Record<string, any>[] };
    },
    sessions: (cursor = 0) => request("/sessions", "", undefined, { cursor }),
    skills: (agent: string, signal?: AbortSignal) =>
      request("/skills", agent, undefined, {}, signal),
    memoryConversations: (agent: string, signal?: AbortSignal) =>
      request("/memory/conversations", agent, undefined, {}, signal),
    memoryCards: (
      agent: string,
      query: Record<string, string | number | boolean>,
      signal?: AbortSignal,
    ) => request("/memory/cards", agent, undefined, query, signal),
    memoryCard: (
      agent: string,
      query: Record<string, string | number | boolean>,
      signal?: AbortSignal,
    ) => request("/memory/card", agent, undefined, query, signal),
    memorySources: (
      agent: string,
      query: Record<string, string | number | boolean>,
      signal?: AbortSignal,
    ) => request("/memory/sources", agent, undefined, query, signal),
    collaborationParticipants: (
      query: { include_archived?: boolean; cursor?: string; limit?: number } = {},
      signal?: AbortSignal,
    ) => collaborationRequest("/participants", undefined, query, signal),
    collaborationRooms: (
      query: { include_archived?: boolean; cursor?: string; limit?: number } = {},
      signal?: AbortSignal,
    ) => collaborationRequest("/rooms", undefined, query, signal),
    collaborationCreateRoom: (
      body: { request_id: string; title: string; announcement?: string; participants?: string[] },
      signal?: AbortSignal,
    ) => collaborationRequest("/rooms", body, {}, signal),
    collaborationRoom: (roomId: string, signal?: AbortSignal) =>
      collaborationRequest(`/rooms/${encodeURIComponent(roomId)}`, undefined, {}, signal),
    collaborationRoomAction: (
      roomId: string,
      body: {
        request_id: string;
        expected_revision: number;
        action: "set_announcement" | "archive" | "dissolve";
        announcement?: string;
      },
      signal?: AbortSignal,
    ) => collaborationRequest(`/rooms/${encodeURIComponent(roomId)}/action`, body, {}, signal),
    collaborationInviteMembers: (
      roomId: string,
      body: { request_id: string; expected_revision: number; participants: string[] },
      signal?: AbortSignal,
    ) => collaborationRequest(`/rooms/${encodeURIComponent(roomId)}/members`, body, {}, signal),
    collaborationRemoveMember: (
      roomId: string,
      membershipId: string,
      body: { request_id: string; expected_revision: number },
      signal?: AbortSignal,
    ) =>
      collaborationRequest(
        `/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(membershipId)}/remove`,
        body,
        {},
        signal,
      ),
    collaborationRoomMessages: (
      roomId: string,
      query: { after_seq?: number; cursor?: string; limit?: number } = {},
      signal?: AbortSignal,
    ) => collaborationRequest(`/rooms/${encodeURIComponent(roomId)}/messages`, undefined, query, signal),
    collaborationPostMessage: (
      roomId: string,
      body: RoomPostBody,
      signal?: AbortSignal,
    ) => collaborationRequest(`/rooms/${encodeURIComponent(roomId)}/messages`, body, {}, signal),
    collaborationWakeMembers: (
      roomId: string,
      body: {
        request_id: string;
        membership_ids: string[];
        order?: "parallel" | "serial";
        body?: string;
      },
      signal?: AbortSignal,
    ) => collaborationRequest(`/rooms/${encodeURIComponent(roomId)}/wake`, body, {}, signal),
    collaborationRoomWakes: (
      roomId: string,
      query: { after_seq?: number; limit?: number } = {},
      signal?: AbortSignal,
    ) => collaborationRequest(`/rooms/${encodeURIComponent(roomId)}/wakes`, undefined, query, signal),
    collaborationP2pThreads: (
      query: { cursor?: string; limit?: number } = {},
      signal?: AbortSignal,
    ) => collaborationRequest("/p2p/threads", undefined, query, signal),
    collaborationP2pMessages: (
      query: { thread_ref?: string; before_id?: number; after_id?: number; limit?: number } = {},
      signal?: AbortSignal,
    ) => collaborationRequest("/p2p/messages", undefined, query, signal),
    collaborationP2pMessage: (messageRef: string, signal?: AbortSignal) =>
      collaborationRequest(`/p2p/messages/${encodeURIComponent(messageRef)}`, undefined, {}, signal),
    async collaborationResourceBlob(roomId: string, grantRef: string, signal?: AbortSignal): Promise<Blob> {
      const targetUrl = collaborationUrl(
        `/rooms/${encodeURIComponent(roomId)}/resources/${encodeURIComponent(grantRef)}/content`,
        {},
        true,
      );
      const response = await host.fetch(targetUrl, { signal });
      if (!response.ok) {
        let code = `HTTP ${response.status}`;
        try {
          const data = await response.json();
          code = String(data?.detail || data?.reason || code);
        } catch {
          // ignore non-JSON error body
        }
        throw Object.assign(Error(code), { code, status: response.status });
      }
      return response.blob();
    },
    events: (
      agent: string,
      query: Record<string, string | number | boolean>,
      signal: AbortSignal,
    ): Promise<EventPage> =>
      request("/events", agent, undefined, query, signal),
    content: (agent: string, sequence: number, offset = 0) =>
      request(`/content/${sequence}`, agent, undefined, {
        offset,
        limit: 16000,
      }),
    async binaryPreview(agent: string, handle: string, metadata: {size: number; mime_type: string}, signal: AbortSignal) {
      const kind = binaryKind(metadata.mime_type);
      if (!kind) throw Error('此格式不支持内嵌预览。');
      const maxBytes = binaryLimits[kind];
      if (!Number.isSafeInteger(metadata.size) || metadata.size <= 0) throw Error('文件为空或大小无效。');
      if (metadata.size > maxBytes) throw Error(`超过 ${maxBytes / (1024 * 1024)} MiB 预览上限，请打开原文件。`);
      const blob = await readArtifactBlob({fetchImpl: (input, init) => host.fetch(input, init),
        url: url(`/resources/${encodeURIComponent(handle)}/content`, agent), instanceId: state.instanceId,
        maxBytes, acceptsMime: mime => binaryKind(mime) === kind, expectedSize: metadata.size, expectedMime: metadata.mime_type, signal});
      if (kind === 'pdf' && (await blob.slice(0,5).text()) !== '%PDF-') throw Error('未找到有效 PDF 文件头。');
      signal.throwIfAborted();
      return blob;
    },
    async image(agent: string, handle: string, metadata: { size: number; mime_type: string }, signal?: AbortSignal) {
      if (!Number.isSafeInteger(metadata.size) || metadata.size <= 0) throw Error("preview_size_mismatch");
      if (metadata.size > MAX_IMAGE_PREVIEW_BYTES) throw Error("图片超过预览上限，请打开或保存原文件。");
      const blob = await readArtifactBlob({
        fetchImpl: (input, init) => host.fetch(input, init),
        url: url(`/resources/${encodeURIComponent(handle)}/content`, agent),
        instanceId: state.instanceId,
        maxBytes: MAX_IMAGE_PREVIEW_BYTES,
        acceptsMime: mime => mime.startsWith("image/"),
        expectedSize: metadata.size,
        expectedMime: metadata.mime_type,
        signal,
      });
      return URL.createObjectURL(blob);
    },
  };
}
export type WorkbenchApi = ReturnType<typeof createWorkbenchApi>;
