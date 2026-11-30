import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { createLifecycle } from '../src/pet/lifecycle.js';
import { deferred, loadPetRuntime, tick } from './pet-runtime-harness.mjs';

const runtime = await loadPetRuntime();
const { selectCharacterPack } = await runtime.load('/src/character-profile.js');
const { createWindowController } = await runtime.load('/src/pet/window.js');
const { createMusicEmotionController } = await runtime.load('/src/pet/music/emotion.js');
after(() => runtime.close());

function fixture(t) {
  selectCharacterPack('cecilia', { persist: false });
  t.mock.timers.enable({ apis: ['Date', 'setTimeout', 'setInterval'], now: 10_000 });
  const window = {
    setTimeout: (...args) => setTimeout(...args), clearTimeout: id => clearTimeout(id),
    setInterval: (...args) => setInterval(...args), clearInterval: id => clearInterval(id),
    requestAnimationFrame: callback => setTimeout(callback, 16), cancelAnimationFrame: id => clearTimeout(id),
  };
  const lifecycle = createLifecycle(window);
  t.after(() => lifecycle.dispose());
  const state = { instanceId: 'test', characterPackId: 'cecilia', currentEmotion: 'normal' };
  const captured = new Set();
  const els = {
    hitbox: {
      setPointerCapture: id => captured.add(id), hasPointerCapture: id => captured.has(id),
      releasePointerCapture: id => captured.delete(id),
    },
    chatForm: { hidden: true }, menu: { hidden: true, style: {} },
    bubble: { classList: { contains: () => false } },
  };
  const chat = { sending: false, interruptReply() {} }, tts = { ttsActive: false, ttsQueue: [] };
  const voice = { voiceInputState: 'idle', cancelVoiceRecording: () => waitForNative('cancelVoice') };
  const interaction = { cancelLocalClick() {} };
  const motions = [], nativeCalls = [];
  const bubble = {
    replyDisplayActive: false, hideBubble() {}, showBubbleText() {},
    setPetMotion: motion => motions.push(motion),
  };
  const character = {
    clearTransientEmotionRestore() {},
    resolveEmotionEntry: id => ({ id, url: `/${id}.png` }),
    setPetEmotion(emotion) { state.currentEmotion = emotion; return emotion; },
  };
  const geometry = { x: 200, y: 500, width: 300, height: 400 };
  const native = { geometry };
  const monitor = { workArea: { position: { x: 0, y: 0 }, size: { width: 1200, height: 1000 } } };
  async function waitForNative(key) {
    const pending = native[key];
    native[key] = null;
    if (pending) { pending.entered = true; await pending.promise; }
  }
  const platform = {
    isTauriRuntime: true, window, document: {},
    currentMonitor: async () => { await waitForNative('monitor'); return monitor; },
    primaryMonitor: async () => monitor,
    async tauriCall(command, payload) {
      nativeCalls.push(command);
      if (command === 'close_pet_app') {
        await waitForNative('close');
        return null;
      }
      if (command === 'move_window_by') {
        await waitForNative('move');
        geometry.x += payload.dx; geometry.y += payload.dy;
      }
      assert.ok(['get_window_geometry', 'move_window_by'].includes(command), command);
      return { ...geometry };
    },
  };
  const windowPort = {}, music = {};
  Object.defineProperties(windowPort, Object.getOwnPropertyDescriptors(createWindowController({
    state, resourceState: {}, els, platform, lifecycle, character, chat, tts, voice, interaction, bubble, music,
    input: { hideChatInput() {} }, visualRenderer: { syncIdleAnimation() {} },
    persistence: {
      scheduleSave() {}, saveNow: () => waitForNative('save'),
      normalizeNullableInteger: Math.round, normalizePositiveInteger: Math.round,
    },
  })));
  Object.defineProperties(music, Object.getOwnPropertyDescriptors(createMusicEmotionController({
    state, els, lifecycle, character, chat, tts, voice, interaction, bubble, window: windowPort,
    systemMedia: { isMusicEmotionSourceActive: () => false }, care: { isCareRuntimeActive: () => false },
  })));
  const event = (pointerId = 1) => ({ pointerId, clientX: 0, clientY: 0, screenX: 100, screenY: 100, currentTarget: els.hitbox, preventDefault() {} });
  const advance = async duration => {
    for (let elapsed = 0; elapsed < duration; elapsed += 20) { t.mock.timers.tick(20); await tick(); }
  };
  const drag = async ({ pointerId = 1, release = true, dx = 10 } = {}) => {
    windowPort.beginManualDrag(event(pointerId));
    t.mock.timers.tick(16);
    await windowPort.continueManualDrag({ ...event(pointerId), clientX: dx, screenX: 100 + dx });
    if (release) windowPort.handlePetPointerUp(event(pointerId));
  };
  return { controller: windowPort, state, chat, tts, voice, motions, nativeCalls, native, event, drag, advance };
}

test('closing hides the native window while voice cleanup and saving are pending', async t => {
  const f = fixture(t);
  const voiceCleanup = f.native.cancelVoice = deferred();
  const save = f.native.save = deferred();
  const hide = f.native.close = deferred();
  const closing = f.controller.closePetWindow();

  assert.equal(voiceCleanup.entered, true);
  assert.equal(hide.entered, true, 'native hide must start even if voice cleanup has not resolved');
  await f.controller.closePetWindow();
  assert.deepEqual(f.nativeCalls, ['close_pet_app']);
  hide.resolve();
  await closing;
  assert.equal(save.entered, true, 'state still saves after the window hides');
  save.resolve();
  voiceCleanup.resolve();

  await f.controller.closePetWindow();
  assert.deepEqual(f.nativeCalls, ['close_pet_app', 'close_pet_app'], 'a reopened window can be closed again');
});

test('a light throw restores the resting expression when its real physics settles', async t => {
  const f = fixture(t);
  await f.drag();
  assert.equal(f.state.currentEmotion, 'confused');
  await f.advance(3000);
  assert.equal(f.controller.physicsTimer, 0);
  assert.equal(f.controller.playState.heldEmotion, '');
  assert.equal(f.state.currentEmotion, 'normal');
});

for (const [label, owner, key, value] of [
  ['reply', 'chat', 'sending', true], ['speech', 'tts', 'ttsActive', true],
  ['recording', 'voice', 'voiceInputState', 'recording'],
]) {
  test(`finishing a throw during ${label} releases ownership and restores after it ends`, async t => {
    const f = fixture(t);
    await f.drag();
    f[owner][key] = value;
    f.state.currentEmotion = 'happy';
    f.controller.stopPetPhysics();
    assert.equal(f.controller.playState.heldEmotion, '', 'completed motion must not keep blocking restoration');
    await f.advance(1000);
    assert.equal(f.state.currentEmotion, 'happy', 'an active reply or voice expression keeps priority');
    f[owner][key] = owner === 'voice' ? 'idle' : false;
    await f.advance(3000);
    assert.equal(f.state.currentEmotion, 'normal');
  });
}

test('a reply starting just after a throw stops cannot lose the pending restoration', async t => {
  const f = fixture(t);
  await f.drag();
  f.controller.stopPetPhysics();
  f.chat.sending = true;
  await f.advance(1000);
  f.chat.sending = false;
  await f.advance(3000);
  assert.equal(f.state.currentEmotion, 'normal');
  assert.equal(f.controller.playState.heldEmotion, '');
});

test('canceling a second moved drag releases the expression inherited from the first throw', async t => {
  const f = fixture(t);
  await f.drag();
  await f.drag({ release: false });
  f.controller.endManualDrag(f.event());
  await f.advance(1000);
  assert.equal(f.controller.dragState, null);
  assert.equal(f.controller.physicsTimer, 0, 'cancellation does not launch another throw');
  assert.equal(f.controller.playState.heldEmotion, '');
  assert.equal(f.state.currentEmotion, 'normal');
  assert.equal(f.motions.at(-1), 'idle');
});

test('a stale pointer release cannot end a newer drag', async t => {
  const f = fixture(t);
  await f.drag({ pointerId: 2, release: false });
  f.controller.handlePetPointerUp(f.event(1));
  f.controller.endManualDrag(f.event(1));
  assert.equal(f.controller.dragState?.pointerId, 2);
  assert.equal(f.controller.physicsTimer, 0);
  f.controller.endManualDrag(f.event(2));
});

test('an older resting timer cannot clear a new throw with the same expression', async t => {
  const f = fixture(t);
  await f.drag();
  f.controller.stopPetPhysics();
  await f.drag();
  await f.advance(200);
  assert.equal(f.controller.playState.heldEmotion, 'confused');
  assert.equal(f.state.currentEmotion, 'confused');
  f.controller.stopPetPhysics();
  await f.advance(1000);
  assert.equal(f.state.currentEmotion, 'normal');
});

for (const boundary of ['monitor', 'move']) {
  test(`a late native ${boundary} result cannot revive a canceled physics expression`, async t => {
    const f = fixture(t);
    f.native.geometry.x = 880;
    await f.drag({ dx: 30 });
    const pending = deferred();
    f.native[boundary] = pending;
    await f.advance(20);
    assert.equal(pending.entered, true, 'the old physics frame is waiting at the native boundary');
    f.controller.stopPetPhysics();
    await f.advance(20);
    assert.equal(f.state.currentEmotion, 'normal');
    pending.resolve();
    await tick();
    assert.equal(f.controller.physicsTimer, 0);
    assert.equal(f.controller.playState.heldEmotion, '');
    assert.equal(f.controller.playState.vx, 0);
    assert.equal(f.state.currentEmotion, 'normal', 'late wall collision must not hold confused again');
    assert.equal(f.motions.at(-1), 'idle');
  });
}
