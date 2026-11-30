import assert from "node:assert/strict";

import {
  botScopedPath,
  buildBotBackendBaseUrl,
  normalizeBotId
} from "../src/bot-routing.js";

assert.equal(normalizeBotId("finance"), "finance");
assert.equal(normalizeBotId("../finance"), "");
assert.equal(botScopedPath("personal", "/think"), "/api/bots/personal/think");
assert.equal(botScopedPath("finance", "/desktop-pet/vision/clip"), "/api/bots/finance/desktop-pet/vision/clip");
assert.equal(botScopedPath("finance", "/api/qq/self-check"), "/api/bots/finance/qq/self-check");
assert.equal(
  botScopedPath("finance", "/api/bots/finance/tts"),
  "/api/bots/finance/tts"
);
assert.equal(
  buildBotBackendBaseUrl("http://127.0.0.1:9999", "finance"),
  "http://127.0.0.1:9999/api/bots/finance"
);

console.log("bot routing smoke: ok");
