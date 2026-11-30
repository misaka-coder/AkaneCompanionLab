/**
 * 外观页的取值规则：大小、透明度、服装、表情试听。
 *
 * 四个值分别住在两个地方，页面不去猜哪个更权威，而是各问各的：
 *  - 大小和透明度是桌宠窗口的窗口状态（`pet/window.js` 自己夹范围），
 *    书桌只经实时快照读、经设置命令写。
 *  - 服装和表情属于角色资源，列表来自 `/resource-manifest`（与角色页同一次读），
 *    当前值来自实时快照里的 `state.outfit` 与 `currentExpression`。
 *
 * 范围与预设都从桌宠自己的 constants 取，不在书桌抄一份：抄一份迟早会漂移，
 * 漂移的后果是书桌请求一个值、桌宠悄悄夹成另一个值，页面再报「没生效」。
 */
import {
  SCALE_MIN,
  SCALE_MAX,
  SCALE_PRESETS,
  OPACITY_MIN,
  OPACITY_MAX,
  OPACITY_PRESETS,
} from "../../pet/constants.js";

export type AppearanceTone = "ok" | "warn" | "err" | "neutral";

/** Settings commands the pet window dispatches for this page. */
export const APPEARANCE_COMMANDS = {
  scale: "setScale",
  opacity: "setOpacity",
  outfit: "setOutfit",
  expression: "previewEmotion",
} as const;

export const APPEARANCE_RANGES = {
  scaleMin: SCALE_MIN,
  scaleMax: SCALE_MAX,
  opacityMin: OPACITY_MIN,
  opacityMax: OPACITY_MAX,
} as const;

export const SCALE_CHOICES: readonly number[] = SCALE_PRESETS;
export const OPACITY_CHOICES: readonly number[] = OPACITY_PRESETS;

export const percentOf = (value: number | null): number | null =>
  value === null || !Number.isFinite(value) ? null : Math.round(value * 100);

const clamp = (value: number, min: number, max: number) =>
  Math.min(max, Math.max(min, value));

/**
 * A scale the window will actually keep.
 *
 * The window clamps silently, so sending 3.0 and then reporting "not applied"
 * would blame the wrong side. Clamp here first and say what was sent.
 */
export function scaleFromPercent(percent: number): { value: number; clamped: boolean } {
  const raw = Number.isFinite(percent) ? percent / 100 : SCALE_MIN;
  const value = clamp(raw, SCALE_MIN, SCALE_MAX);
  return { value, clamped: Math.abs(value - raw) > 0.0001 };
}

export function opacityFromPercent(percent: number): { value: number; clamped: boolean } {
  const raw = Number.isFinite(percent) ? percent / 100 : OPACITY_MAX;
  const value = clamp(raw, OPACITY_MIN, OPACITY_MAX);
  return { value, clamped: Math.abs(value - raw) > 0.0001 };
}

/**
 * The window stores floats, so exact equality would report a correct 115% as a
 * failure. A tenth of a percent is finer than either slider can express.
 */
const sameNumber = (stored: number | null, requested: number) =>
  stored !== null && Math.abs(stored - requested) < 0.001;

export const sameScale = sameNumber;
export const sameOpacity = sameNumber;

export interface AppearanceChoice {
  id: string;
  name: string;
}

/**
 * An outfit row from the manifest: its id, the name the pack gives it, and how
 * many expressions it carries. Names come from the pack, ids are what the
 * command takes — a page that sends the display name would quietly do nothing.
 */
export function outfitChoices(
  outfits: { id: string; emotions: string[] }[] | null | undefined,
  nameOf: (id: string) => string = (id) => id,
): AppearanceChoice[] {
  if (!Array.isArray(outfits)) return [];
  return outfits
    .filter((outfit) => outfit && typeof outfit.id === "string" && outfit.id)
    .map((outfit) => ({ id: outfit.id, name: nameOf(outfit.id) || outfit.id }));
}

/**
 * Expressions of the outfit being shown, so 试听 offers what is actually on the
 * character instead of every id from every outfit.
 */
export function expressionChoices(
  outfits: { id: string; emotions: string[] }[] | null | undefined,
  outfitId: string,
): string[] {
  if (!Array.isArray(outfits) || !outfitId) return [];
  const match = outfits.find((outfit) => outfit && outfit.id === outfitId);
  return match && Array.isArray(match.emotions) ? [...match.emotions] : [];
}

/**
 * `previewEmotion` fails for two different reasons and they must not read the
 * same: the window is busy with a reply, or no expression was named at all.
 */
export function describePreviewFailure(reason: string, status: string): string {
  if (reason === "reply_in_progress") return "她正在回话，等这条回复说完再试听。";
  if (reason === "emotion_required") return "没选表情，这条命令没有可试听的内容。";
  if (status === "busy") return "桌宠窗口现在正忙，等它空闲再试听。";
  return "";
}
