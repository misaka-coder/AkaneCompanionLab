import { containedPortraitRect } from "./portrait-hit-regions.js";

export const REACTION_DURATION_MS = Object.freeze({
  joy: 620,
  surprise: 460,
  shy: 640,
  down: 680,
  puff: 480
});

const EMOTION_REACTION_RULES = [
  ["surprise", /surpris|shock|startl|astonish|panic|fluster|wow|惊讶|震惊|吃惊/i],
  ["puff", /angry|annoy|pout|displeas|mad|grump|huff|jealous|生气|鼓脸|发火|恼火/i],
  ["shy", /shy|blush|embarrass|bashful|love|affection|fond|sweet|害羞|脸红|心动|喜欢/i],
  ["down", /sad|cry|tear|upset|depress|sorry|apolog|sigh|tired|sleepy|lonely|aggriev|hurt|worr|难过|委屈|伤心|哭|叹气|失落|困/i],
  ["joy", /happy|smile|cheer|excit|joy|laugh|giggl|delight|proud|grin|wink|expectant|开心|高兴|微笑|笑|喜悦|得意/i]
];

const HEADPAT_TEXT_HINT = /摸|头|乖|暖|舒服|开心|喜欢|嘿嘿|唔|嗯哼|轻一点/i;

/** Map an arbitrary character emotion id to a subtle body reaction impulse. */
export function classifyEmotionReaction(emotion) {
  const key = String(emotion || "").trim();
  if (!key) return "";
  for (const [reaction, pattern] of EMOTION_REACTION_RULES) {
    if (pattern.test(key)) return reaction;
  }
  return "";
}

/** Detect whether a portrait click landed on the upper head area or lower body area. */
export function detectPortraitTouchZone(event, image) {
  const clientX = Number(event?.clientX);
  const clientY = Number(event?.clientY);
  if (!Number.isFinite(clientX) || !Number.isFinite(clientY) || !image?.getBoundingClientRect) {
    return "body";
  }
  const box = image.getBoundingClientRect();
  if (!box || box.width <= 0 || box.height <= 0) return "body";
  const naturalWidth = Number(image.naturalWidth || 0);
  const naturalHeight = Number(image.naturalHeight || 0);
  const rect = naturalWidth > 0 && naturalHeight > 0
    ? containedPortraitRect(box, naturalWidth, naturalHeight)
    : { x: box.left, y: box.top, width: box.width, height: box.height };
  if (!rect.height || rect.height <= 0) return "body";
  const ry = (clientY - rect.y) / rect.height;
  return ry >= -0.05 && ry <= 0.32 ? "head" : "body";
}

/** Pick a character-authored local click line that fits the touched zone without inventing lines. */
export function pickZoneInteraction(lines, { zone = "body", lastIndex = -1, random = Math.random } = {}) {
  const list = Array.isArray(lines) ? lines : [];
  if (!list.length) {
    return { item: null, index: -1, zone, motion: zone === "head" ? "headpat" : "click" };
  }
  let candidateIndices = list.map((_, idx) => idx);
  if (zone === "head") {
    const gentle = candidateIndices.filter((idx) => {
      const entry = list[idx];
      const reaction = classifyEmotionReaction(entry?.emotion);
      return reaction === "shy" || reaction === "joy" || HEADPAT_TEXT_HINT.test(String(entry?.text || ""));
    });
    if (gentle.length) candidateIndices = gentle;
  }
  const nonRepeating = candidateIndices.length > 1
    ? candidateIndices.filter((idx) => idx !== lastIndex)
    : candidateIndices;
  const pool = nonRepeating.length ? nonRepeating : candidateIndices;
  const pickPos = Math.min(pool.length - 1, Math.max(0, Math.floor(Number(random()) * pool.length)));
  const index = pool[pickPos];
  return {
    item: list[index],
    index,
    zone,
    motion: zone === "head" ? "headpat" : "click"
  };
}
