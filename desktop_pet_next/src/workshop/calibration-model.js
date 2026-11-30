import { clampNumber } from "./shared.js";
export { normalizeBubbleStyle } from "../bubble-themes.js";

export function readSliderUnit(input, fallback) {
  const raw = Number(input?.value);
  const percent = Number.isFinite(raw) ? raw : fallback * 100;
  return clampNumber(percent / 100, 0, 1);
}

export function readUnitValue(value, fallback) {
  const next = Number(value);
  if (!Number.isFinite(next)) return fallback;
  return clampNumber(next, 0, 1);
}
