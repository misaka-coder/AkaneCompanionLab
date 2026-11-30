export const DEFAULT_BUBBLE_STYLE = "soft";

export const BUBBLE_STYLE_LABELS = Object.freeze({
  soft: "轻语",
  paper: "信笺",
  clear: "通透",
  dark: "墨色",
  sakura: "樱花",
  moonlight: "月夜",
});

export function normalizeBubbleStyle(value) {
  const style = String(value || "").trim().toLowerCase();
  return Object.hasOwn(BUBBLE_STYLE_LABELS, style) ? style : DEFAULT_BUBBLE_STYLE;
}
