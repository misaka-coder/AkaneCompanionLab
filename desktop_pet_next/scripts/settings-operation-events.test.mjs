import assert from "node:assert/strict";
import test, { after } from "node:test";
import { loadPetRuntime, createEnvironment, deferred } from "./pet-runtime-harness.mjs";
import { SETTINGS_RESULT_EVENT } from "../src/shared/settings-events.js";

const runtime = await loadPetRuntime();
after(() => runtime.close());
function fixture(t) {
  const env = createEnvironment({ tauri: true });
  const app = runtime.createPetApplication({ ...env, bundledCharacterAssets: {} });
  const events = [], byOperation = new Map();
  env.platform.emit = async (name, payload) => {
    if (name === SETTINGS_RESULT_EVENT) {
      events.push(payload);
      const id = payload?.settingsCommandResult?.operationId;
      if (id) byOperation.set(id, payload);
    }
  };
  t.after(() => { app.dispose(); });
  return { app, events, byOperation, platform: env.platform };
}

test("only an explicit boolean grants screen observation", async t => {
  const { app, byOperation } = fixture(t);
  const normalize = value => app.controllers.persistence.normalizeState({ screenVisionEnabled: value }).screenVisionEnabled;
  for (const value of [undefined, false, "false", "true", 1]) assert.equal(normalize(value), false);
  assert.equal(normalize(true), true);
  const result = await app.controllers.settings.handleSettingsCommand({ command: "setScreenVisionEnabled", operationId: "invalid", value: "false" });
  assert.equal(result.ok, false);
  assert.match(byOperation.get("invalid").settingsCommandResult.reason, /screen_vision_boolean_required/);
  assert.equal(app.state.screenVisionEnabled, false);
});

test("real main-window commands each emit their own result before a coalesced snapshot", async t => {
  const { app, events, byOperation } = fixture(t);
  const requests = [
    ["voice.setTtsEnabled", "setVoiceEnabled", "a"],
    ["voice.setAsrEnabled", "setVoiceInputEnabled", "b"]
  ];
  const results = await Promise.all(requests.map(([, command, operationId]) => app.controllers.settings.handleSettingsCommand({ command, operationId, value: true })));
  assert.ok(results.every(result => result.ok));
  assert.deepEqual(events.map(event => event.settingsCommandResult.operationId), ["a", "b"]);
  assert.equal(Object.hasOwn(app.controllers.settings.buildSettingsSnapshot(), "settingsCommandResult"), false);
  for (const [, , operationId] of requests) {
    const confirmed = byOperation.get(operationId);
    assert.equal(confirmed.settingsCommandResult.operationId, operationId);
  }
});

test("same-command completion in reverse order delivers both receipts including original failure", async t => {
  const { app, events, byOperation } = fixture(t), slow = deferred();
  let count = 0;
  app.controllers.character.reloadCharacterResources = () => ++count === 1 ? slow.promise : Promise.resolve(true);
  const first = app.controllers.settings.handleSettingsCommand({ command: "reloadResources", operationId: "slow" });
  await app.controllers.settings.handleSettingsCommand({ command: "reloadResources", operationId: "fast" });
  slow.reject(Error("fixture_reload_failed")); await first;
  assert.deepEqual(events.map(event => event.settingsCommandResult.operationId), ["fast", "slow"]);
  const failed = byOperation.get("slow");
  const passed = byOperation.get("fast");
  assert.equal(failed.settingsCommandResult.ok, false);
  assert.match(failed.settingsCommandResult.reason, /fixture_reload_failed/);
  assert.equal(passed.settingsCommandResult.ok, true);
});

test("result transport failure does not turn a successful execution into a failed command", async t => {
  const { app, platform, events } = fixture(t);
  platform.emit = async () => { throw Error("fixture_delivery_lost"); };
  const result = await app.controllers.settings.handleSettingsCommand({ command: "setVoiceVolume", operationId: "lost", value: 0.4 });
  assert.equal(result.ok, true);
  assert.equal(app.state.voiceVolume, 0.4);
  assert.equal(events.length, 0);
});
