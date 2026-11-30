// Replay actual SDK/TCP generation captures through the production chat/bubble
// controllers. Only DOM/timers and TTS output ports are isolated; reconciliation,
// segmentation and protocol replay are the actual desktop implementations.
import { readFileSync } from "node:fs";
import { loadPetRuntime, createEnvironment } from "../desktop_pet_next/scripts/pet-runtime-harness.mjs";

const rows = JSON.parse(readFileSync(0, "utf8"));
const runtime = await loadPetRuntime();
try {
  const { createChatController } = await runtime.load("/src/pet/chat.js");
  const { createBubbleController } = await runtime.load("/src/pet/bubble.js");
  const { createLifecycle } = await runtime.load("/src/pet/lifecycle.js");
  const results = [];
  for (const row of rows) {
    const { platform, elements } = createEnvironment();
    const lifecycle = createLifecycle(platform.window);
    const audio = [], unitAudio = [], legacyAudio = [], unitTexts = [], legacyTexts = [];
    const state = { sessionId: "isolated-partial", voiceEnabled: false };
    const status = { setRuntimeStatus() {}, updateActivityControls() {} };
    const character = { getCurrentCharacterPackId: () => "test", setPetEmotion() {} };
    const tts = {
      beginSpeechUnits() {}, finishSpeechUnits() {}, flushSpeechUnitAudio() {},
      flushStreamingTtsPending() {}, finishSpeechUnitAudio() {},
      hasLocalTtsPlayback: () => false,
      queueSpeechUnitAudio(event) { unitAudio.push(event.text); audio.push(event.text); },
      queueStreamedTtsSegment(text) { legacyAudio.push(text); audio.push(text); },
      queueLiveTtsPayloadItems() { throw new Error("unexpected fallback full-payload audio"); }
    };
    let chat;
    const chatPort = { isTurnActive: token => chat.isTurnActive(token),
      get activeTurnToken() { return chat.activeTurnToken; }, get sending() { return chat.sending; } };
    const bubble = createBubbleController({ state, resourceState: {}, els: elements, lifecycle,
      visualRenderer: { setMotion() {} }, character, status, tts, chat: chatPort,
      care: { applyAuthoritativeCareSnapshot() {} }, interaction: { clearLocalInteraction() {} },
      attachments: { applyPayloadFileDeliveries() {}, applyPayloadBrowserEvents() {} },
      window: { scheduleNativeHitTestSync() {} }, music: { scheduleMusicEmotionRestore() {} },
      voice: { hasRealtimeVoiceCallPlayback: () => false }
    });
    // Observe real accepted queue calls, without substituting their deduplication.
    for (const [name, records] of [["queueSpeechUnitText", unitTexts], ["queueStreamedReplySegment", legacyTexts]]) {
      const original = bubble[name];
      bubble[name] = (...args) => {
        const accepted = original(...args);
        if (accepted) records.push(args[0]);
        return accepted;
      };
    }
    chat = createChatController({ state, resourceState: {}, els: elements, platform, lifecycle,
      scope: { capture: () => 1, isCurrent: () => true }, character, bubble, tts, status,
      persistence: { getProfileUserId: () => "test" }
    });
    try {
      const token = chat.beginTurn("user");
      async function* stream() { yield* row.events; }
      const rendered = await chat.processThinkStream(stream(), token);
      results.push({ name: row.name, rendered, visible: [...bubble.streamedReplyTexts],
        audio, unitAudio, legacyAudio, unitTexts, legacyTexts });
    } finally {
      lifecycle.dispose();
    }
  }
  console.log(JSON.stringify(results));
} finally {
  await runtime.close();
}
