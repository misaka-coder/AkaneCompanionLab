/**
 * The desk's live channel to the pet window.
 *
 * Why this exists: voice on/off, volume, screen vision and window scale are
 * owned by the pet window's runtime. The backend settings catalog deliberately
 * refuses to store them (`managed_in` points at another surface), and the desk
 * keeps no second copy of that state. So the pet window pushes
 * `akane-next-settings-snapshot` into this window and the desk reads the values
 * out of it — the same source of truth the control center used.
 *
 * Reading is all this module does. Writes go through `host.sendPetCommand()`
 * because only the pet window can apply them.
 *
 * Two honesty rules this module encodes:
 *  - A field the snapshot does not carry becomes `null`, never `false`/`0`.
 *    "关着" and "没报" are different facts and must not look the same.
 *  - A command receipt only proves the pet window ran the command. Whether the
 *    runtime took the new value (volume clamps, screen capture can fail) is
 *    decided by `waitForLive`, not by the request itself.
 */

export type LiveTone = "ok" | "warn" | "err" | "neutral";

type UnknownRecord = Record<string, unknown>;

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
const flag = (value: unknown): boolean | null =>
  typeof value === "boolean" ? value : null;
const num = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

export interface LiveVoice {
  /** Speech output switch. `null` when the snapshot does not report it. */
  enabled: boolean | null;
  /** Microphone switch. */
  inputEnabled: boolean | null;
  /** 0-100 as the pet window reports it; the runtime clamps what it accepts. */
  volume: number | null;
  speaking: boolean;
  ttsActive: boolean;
  queueLength: number;
  realtimeActive: boolean;
  /** The desktop health document's own view of the speech service. */
  serviceEnabled: boolean | null;
  serviceEndpoint: string;
  /** Resource health, so a silent failure is distinguishable from a quiet one. */
  resourceHealth: string;
}

export interface LiveDesk {
  available: boolean;
  message: string;
  voice: LiveVoice | null;
  perception: LivePerception | null;
  appearance: LiveAppearance | null;
}

/**
 * What the window is drawing right now.
 *
 * Scale and opacity are the window's own numbers (0.75–1.45 and 0.55–1 as
 * `pet/window.js` clamps them); the page converts to percent for display only.
 * The outfit is a setting, the expression is a fact about the current frame —
 * a transient emotion can change the expression without touching the outfit,
 * so they are read separately instead of inferred from each other.
 */
export interface LiveAppearance {
  /** Drawn size factor, not a percent. `null` when the snapshot omits it. */
  scale: number | null;
  /** Window opacity 0.55–1. `null` when the snapshot omits it. */
  opacity: number | null;
  outfit: string;
  expressionId: string;
  expressionName: string;
}

export interface LivePerception {
  /** Screen-vision switch. `null` when the snapshot does not report it. */
  enabled: boolean | null;
  /** The pet window's own state word: off / starting / watching / waiting / error. */
  status: string;
  /** Non-empty when capture failed; the page must show it instead of "已打开". */
  error: string;
  /** How many frames are buffered right now; `null` when not reported. */
  frameBufferSize: number | null;
  packing: string;
  sampleIntervalSec: number | null;
  windowSec: number | null;
  maxEdge: number | null;
  sheetCount: number | null;
  frameCount: number | null;
  proactiveEnabled: boolean | null;
  proactiveIntervalSec: number | null;
  proactiveRunning: boolean;
  /** Phase word from the pet window: off / waiting / evaluating. */
  proactivePhase: string;
  proactiveWaitingReason: string;
  proactiveLastOutcome: string;
  proactiveError: string;
}

function readAppearance(snapshot: UnknownRecord): LiveAppearance {
  const state = isRecord(snapshot.state) ? snapshot.state : {};
  const expression = isRecord(snapshot.currentExpression) ? snapshot.currentExpression : {};
  return {
    scale: num(state.scale),
    opacity: num(state.opacity),
    outfit: text(state.outfit),
    expressionId: text(expression.id),
    expressionName: text(expression.name) || text(expression.id),
  };
}

/**
 * The pet window stores volume as 0-1 (`setVoiceVolume` clamps to that range)
 * while a slider and a person both think in whole percent. Convert at the edge
 * so neither side has to guess, and keep the stored value untouched otherwise.
 */
export const volumePercent = (stored: number | null): number | null =>
  stored === null ? null : Math.round(stored * 100);

export const volumeFromPercent = (percent: number): number =>
  Math.min(1, Math.max(0, Math.round(percent) / 100));

/**
 * Whether the pet window took the requested volume. The runtime stores a float,
 * so exact equality would report a correct 65% as a failure.
 */
export const sameVolume = (stored: number | null, requested: number): boolean =>
  stored !== null && Math.abs(stored - requested) < 0.005;

function readVoice(snapshot: UnknownRecord): LiveVoice {
  const state = isRecord(snapshot.state) ? snapshot.state : {};
  const active = isRecord(snapshot.active) ? snapshot.active : {};
  const tts = isRecord(snapshot.tts) ? snapshot.tts : {};
  const realtime = isRecord(snapshot.realtimeVoice) ? snapshot.realtimeVoice : {};
  const resource = isRecord(snapshot.resource) ? snapshot.resource : {};
  const speech = isRecord(resource.tts) ? resource.tts : {};
  return {
    enabled: flag(state.voiceEnabled),
    inputEnabled: flag(state.voiceInputEnabled),
    volume: num(state.voiceVolume),
    speaking: active.speaking === true,
    ttsActive: tts.active === true,
    queueLength: num(tts.queueLength) ?? 0,
    realtimeActive: realtime.active === true,
    serviceEnabled: flag(speech.enabled),
    serviceEndpoint: text(speech.endpoint),
    resourceHealth: text(resource.health),
  };
}

/**
 * The screen-vision half of the snapshot.
 *
 * Two different facts live here and must not be merged: the *setting* (what the
 * person asked for) and the *runtime status* (what the pet window is actually
 * doing). A switch can be on while capture failed — that is exactly the case
 * `error` exists for, so a page can say "开着，但抓屏不可用" instead of "已打开".
 */
function readPerception(snapshot: UnknownRecord): LivePerception {
  const state = isRecord(snapshot.state) ? snapshot.state : {};
  const active = isRecord(snapshot.active) ? snapshot.active : {};
  const proactive = isRecord(active.proactiveWakeStatus) ? active.proactiveWakeStatus : {};
  return {
    enabled: flag(state.screenVisionEnabled),
    status: text(active.screenVision),
    error: text(active.screenVisionError),
    frameBufferSize: num(active.screenVisionFrameBufferSize),
    packing: text(state.screenVisionPacking),
    sampleIntervalSec: num(state.screenVisionSampleIntervalSec),
    windowSec: num(state.screenVisionWindowSec),
    maxEdge: num(state.screenVisionMaxEdge),
    sheetCount: num(state.screenVisionSheetCount),
    frameCount: num(state.screenVisionFrameCount),
    proactiveEnabled: flag(state.proactiveWakeEnabled),
    proactiveIntervalSec: num(state.proactiveWakeIntervalSec),
    proactiveRunning: active.proactiveWakeRunning === true,
    proactivePhase: text(proactive.phase),
    proactiveWaitingReason: text(proactive.waitingReason),
    proactiveLastOutcome: text(proactive.lastOutcome),
    proactiveError: text(proactive.error),
  };
}

/**
 * Shape one pushed snapshot into the part the desk can act on.
 *
 * A snapshot without a `state` block cannot answer anything, so it is reported
 * as unavailable rather than rendered as a page of zeros.
 */
export function readLiveDesk(raw: unknown): LiveDesk {
  if (!isRecord(raw)) {
    return {
      available: false,
      message: "还没收到桌宠窗口的实时状态。",
      voice: null,
      perception: null,
      appearance: null,
    };
  }
  if (!isRecord(raw.state)) {
    return {
      available: false,
      message: "桌宠窗口的状态里没有运行数据。",
      voice: null,
      perception: null,
      appearance: null,
    };
  }
  return {
    available: true,
    message: "",
    voice: readVoice(raw),
    perception: readPerception(raw),
    appearance: readAppearance(raw),
  };
}

/** Reason codes the pet window returns, worded for a person reading the page. */
const PET_REASON_COPY: Record<string, string> = {
  pet_command_unreached: "桌宠窗口没回报这条命令。",
  unknown_settings_command: "桌宠窗口不认识这条命令，可能版本不一致。",
  screen_capture_unavailable: "抓屏不可用，开关没有真的打开。",
  backend_binding_rejected: "后端地址没有被接受。",
  invalid_payload: "命令参数不完整。",
  shop_scope_changed: "角色或连接已切换，请刷新后重试。",
  workspace_audio_unavailable: "这条音频现在打不开。",
};

export function describePetFailure(reason: string, status: string): string {
  const code = text(reason);
  if (code && PET_REASON_COPY[code]) return PET_REASON_COPY[code];
  if (code) return code;
  const fallback = text(status);
  return fallback === "unreached"
    ? PET_REASON_COPY.pet_command_unreached
    : fallback || "没有拿到原因";
}

export interface WaitForLiveOptions<T> {
  /** Read the latest pushed value; `null` means nothing has arrived yet. */
  read: () => T | null;
  /** Whether this value is the one that was asked for. */
  accept: (value: T) => boolean;
  /** Clock and sleep are injectable so the wait is testable without real time. */
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  timeoutMs?: number;
  intervalMs?: number;
}

export interface WaitForLiveResult<T> {
  ok: boolean;
  /** Last value seen, so a failure can quote what actually happened. */
  value: T | null;
}

export interface LiveCommandResult {
  ok: boolean;
  status: string;
  reason: string;
}

/**
 * What a settings page needs from the live channel.
 *
 * Deliberately structural: the transport layer's receipt type satisfies this
 * without either side importing the other, and a page can be tested with a
 * plain object instead of a Tauri window.
 */
export interface DeskLivePort {
  subscribe(callback: (snapshot: Record<string, unknown>) => void): Promise<() => void>;
  command(
    command: string,
    value?: unknown,
    options?: { timeoutMs?: number },
  ): Promise<LiveCommandResult>;
}

const defaultSleep = (ms: number) =>
  new Promise<void>((resolve) => {
    setTimeout(resolve, ms);
  });

/**
 * Wait until a pushed snapshot actually reflects what was asked for.
 *
 * The pet window saves and re-broadcasts after it applies a change, so the first
 * snapshot after a command can still carry the old value. Reading once would
 * report a working switch as failed — the same race the character-pack switch
 * hit. Waiting for the value, and quoting it when the deadline passes, keeps
 * "已生效" a fact instead of a hope.
 */
export async function waitForLive<T>(
  options: WaitForLiveOptions<T>,
): Promise<WaitForLiveResult<T>> {
  const now = options.now ?? (() => Date.now());
  const sleep = options.sleep ?? defaultSleep;
  const interval = Math.max(1, options.intervalMs ?? 120);
  const deadline = now() + Math.max(0, options.timeoutMs ?? 2500);
  for (;;) {
    const value = options.read();
    if (value !== null && options.accept(value)) return { ok: true, value };
    if (now() >= deadline) return { ok: false, value };
    await sleep(interval);
  }
}
