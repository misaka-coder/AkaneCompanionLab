/**
 * 看屏幕这一页的取值规则。
 *
 * 这些值住在桌宠窗口的运行时里（它推送的 snapshot.state），所以这一页只做两件事：
 * 把当前值显示出来，以及把要改的值整理成桌宠窗口会接受的形式。
 *
 * 取值范围与「哪种组合不合法」都直接来自桌宠自己的 screen-observation 模块：
 * 复制一份必然会漂移，而漂移的后果是书桌请求一个值、桌宠悄悄夹成另一个值，
 * 页面再报「没生效」，看起来像故障其实是我自己写错。
 */
import {
  SCREEN_OBSERVATION_COMMANDS,
  normalizeScreenObservationSettings,
  observationConfigurationIssue,
} from "../../screen-observation.js";
import {
  PROACTIVE_WAKE_MAX_SEC,
  PROACTIVE_WAKE_MIN_SEC,
} from "../../pet/constants.js";
import type { LivePerception } from "./live";

export type PerceptionFieldKey =
  | "screenVisionSampleIntervalSec"
  | "screenVisionWindowSec"
  | "screenVisionMaxEdge"
  | "screenVisionSheetCount"
  | "screenVisionFrameCount"
  | "screenVisionPacking";

type CommandTable = Record<string, { command: string; field?: string }>;

/** Command names come from the pet window's own table, never a second copy. */
const commandOf = (action: string): string =>
  (SCREEN_OBSERVATION_COMMANDS as CommandTable)[action]?.command ?? "";

export interface PerceptionFieldSpec {
  key: PerceptionFieldKey;
  label: string;
  /** The settings command the pet window dispatches for this field. */
  command: string;
  kind: "number" | "choice";
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  hint: string;
  choices?: { value: string; label: string }[];
}

export const PERCEPTION_FIELDS: PerceptionFieldSpec[] = [
  {
    key: "screenVisionSampleIntervalSec",
    label: "采样间隔",
    command: commandOf("perception.screenVision.setSampleIntervalSec"),
    kind: "number",
    min: 0.5,
    max: 30,
    step: 0.5,
    unit: "秒",
    hint: "多久抓一张画面。抓得越勤，越不容易错过事情，也越费。",
  },
  {
    key: "screenVisionWindowSec",
    label: "回看窗口",
    command: commandOf("perception.screenVision.setWindowSec"),
    kind: "number",
    min: 5,
    max: 300,
    step: 5,
    unit: "秒",
    hint: "一次可以回头看的时长。窗口越长，她看到的前后经过越完整。",
  },
  {
    key: "screenVisionPacking",
    label: "画面怎么送",
    command: commandOf("perception.screenVision.setPacking"),
    kind: "choice",
    hint: "拼图省 token，逐帧看得更清。这只改呈现方式，不改模型或提示词。",
    choices: [
      { value: "contact_sheet", label: "拼成一张联系表" },
      { value: "frames", label: "逐帧单独发送" },
    ],
  },
  {
    key: "screenVisionFrameCount",
    label: "每轮帧数",
    command: commandOf("perception.screenVision.setFrameCount"),
    kind: "number",
    min: 1,
    max: 5,
    step: 1,
    unit: "张",
    hint: "一轮里放几张画面。仍然走原有的五图上限，没有额外放宽。",
  },
  {
    key: "screenVisionSheetCount",
    label: "拼图张数",
    command: commandOf("perception.screenVision.setSheetCount"),
    kind: "number",
    min: 1,
    max: 4,
    step: 1,
    unit: "张",
    hint: "只在她看拼图时有效。多于一张时，采样间隔不能大于回看窗口。",
  },
  {
    key: "screenVisionMaxEdge",
    label: "长边像素",
    command: commandOf("perception.screenVision.setMaxEdge"),
    kind: "number",
    min: 640,
    max: 1920,
    step: 160,
    unit: "px",
    hint: "画面缩放后的长边。调小更省钱，调大能看清小字。",
  },
];

export const PERCEPTION_SWITCH_COMMANDS = {
  screenVision: commandOf("perception.screenVision.setEnabled"),
  proactiveWake: commandOf("perception.proactiveWake.setEnabled"),
  proactiveInterval: commandOf("perception.proactiveWake.setIntervalSec"),
  clear: commandOf("perception.screenVision.clear"),
} as const;

export const PROACTIVE_INTERVAL_RANGE = {
  min: PROACTIVE_WAKE_MIN_SEC,
  max: PROACTIVE_WAKE_MAX_SEC,
} as const;

/** The six fields, in the shape the pet window's normalizer expects. */
export type PerceptionValues = Record<PerceptionFieldKey, number | string>;

/**
 * Current values as the pet window would normalize them.
 *
 * A field the snapshot did not report becomes the pet window's default here —
 * that is not a claim about the real setting. The page keeps rendering the real
 * report (and says "没报这项" when it is missing); this copy exists only so the
 * invalid-combination check has numbers to compare.
 */
export function perceptionValues(source: Partial<Record<string, unknown>>): PerceptionValues {
  const normalized = normalizeScreenObservationSettings(source);
  return {
    screenVisionSampleIntervalSec: normalized.screenVisionSampleIntervalSec,
    screenVisionWindowSec: normalized.screenVisionWindowSec,
    screenVisionMaxEdge: normalized.screenVisionMaxEdge,
    screenVisionSheetCount: normalized.screenVisionSheetCount,
    screenVisionFrameCount: normalized.screenVisionFrameCount,
    screenVisionPacking: normalized.screenVisionPacking,
  };
}

export interface PerceptionChange {
  /** Value to send, already clamped the way the pet window will clamp it. */
  value: number | string;
  /** Non-empty when the pet window would reject this combination. Do not send. */
  issue: string;
  /** Whether the request asks for something the pet window had to change. */
  clamped: boolean;
}

/**
 * Work out what to send for one edited field.
 *
 * Clamping on this side is not politeness: the pet window clamps too, so sending
 * the raw number would make "已设置 60 秒" show up as "落成了 30 秒" and read
 * like a failure. Clamping first, then waiting for that exact value, keeps the
 * two reports pointing at the same number.
 */
export function planPerceptionChange(
  current: Partial<Record<string, unknown>>,
  key: PerceptionFieldKey,
  raw: unknown,
): PerceptionChange {
  const merged = normalizeScreenObservationSettings({ ...current, [key]: raw });
  const value = merged[key];
  return {
    value,
    issue: observationConfigurationIssue(merged),
    clamped: typeof value === "string" ? value !== String(raw ?? "") : value !== Number(raw),
  };
}

/** Whether a reported value is the one that was asked for. */
export function samePerceptionValue(reported: unknown, requested: number | string): boolean {
  if (typeof requested === "string") return String(reported ?? "") === requested;
  return typeof reported === "number" && Number.isFinite(reported) && reported === requested;
}

const SCREEN_STATUS_COPY: Record<string, string> = {
  off: "没在看",
  starting: "正在申请屏幕访问",
  watching: "正在看屏幕",
  waiting: "在等下一帧",
  error: "抓屏出错了",
  unsupported: "这个窗口不支持抓屏",
};

const PROACTIVE_PHASE_COPY: Record<string, string> = {
  off: "关着",
  waiting: "在等下一次评估",
  evaluating: "正在评估要不要开口",
};

export interface PerceptionSummary {
  tone: "ok" | "warn" | "err" | "neutral";
  head: string;
  detail: string;
}

/**
 * One honest sentence about whether she can see the screen right now.
 *
 * The switch and the runtime are separate facts: "开着" plus a capture error is
 * a real state, and the page must say that instead of reporting success.
 */
export function describeScreenVision(perception: LivePerception | null): PerceptionSummary {
  if (!perception) {
    return { tone: "neutral", head: "还没收到桌宠窗口的实时状态。", detail: "" };
  }
  if (perception.enabled === null) {
    return {
      tone: "neutral",
      head: "桌宠窗口没有回报看屏幕开关。",
      detail: "这一版不显示开关，也不猜它是开是关。",
    };
  }
  if (!perception.enabled) {
    return { tone: "neutral", head: "关着，她看不到屏幕。", detail: "" };
  }
  if (perception.error) {
    return { tone: "err", head: "开关是开的，但抓屏没有成功。", detail: perception.error };
  }
  const status = SCREEN_STATUS_COPY[perception.status] || perception.status || "";
  const frames =
    perception.frameBufferSize === null
      ? ""
      : perception.frameBufferSize > 0
        ? `手上攒着 ${perception.frameBufferSize} 张画面。`
        : "手上还没有画面。";
  return {
    tone: perception.status === "watching" ? "ok" : "warn",
    head: status ? `开着，${status}。` : "开着。",
    detail: frames,
  };
}

export function describeProactiveWake(perception: LivePerception | null): PerceptionSummary {
  if (!perception || perception.proactiveEnabled === null) {
    return { tone: "neutral", head: "桌宠窗口没有回报适度主动。", detail: "" };
  }
  if (!perception.proactiveEnabled) {
    return { tone: "neutral", head: "关着，她不会自己找话说。", detail: "" };
  }
  const phase = PROACTIVE_PHASE_COPY[perception.proactivePhase] || perception.proactivePhase;
  if (perception.proactiveError) {
    return { tone: "err", head: "开着，但上一次评估出错了。", detail: perception.proactiveError };
  }
  return {
    tone: perception.proactiveRunning ? "ok" : "warn",
    head: phase ? `开着，${phase}。` : "开着。",
    detail: "她只是评估要不要开口，并不强制说话。",
  };
}
