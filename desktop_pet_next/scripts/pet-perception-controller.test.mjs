import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { loadPetRuntime, createEnvironment, mockBackend, deferred, tick } from './pet-runtime-harness.mjs';

const runtime = await loadPetRuntime();
after(() => runtime.close());

async function fixture(t, { first = 'silent', pending } = {}) {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout', 'setInterval'], now: 100_000 });
  let requests = 0;
  const backend = mockBackend({ override: async (url, init) => {
    const json = value => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });
    if (url.pathname.endsWith('/capabilities/tool-exposure')) return json({ ok: true });
    if (url.pathname.endsWith('/think/presence')) return json({ ok: true, shared: false, busy: false });
    if (url.pathname.endsWith('/resource-manifest')) return json({ characters: { outfits: [{ id: 'default', emotions: [{ id: 'normal', path: 'http://127.0.0.1:9999/synthetic.png' }] }] } });
    if (!url.pathname.endsWith('/think')) return;
    const payload = JSON.parse(init.body);
    assert.equal(payload.turn_kind, 'desktop_pet_proactive');
    requests++;
    if (requests === 1 && pending) await pending.promise;
    if (requests === 1 && first === 'failed') return new Response(JSON.stringify({ detail: 'synthetic failure' }), { status: 503 });
    const text = first === 'spoken' ? '画面有了新变化。' : '';
    const events = [
      { type: 'stream_start' }, { type: 'turn_start' },
      { type: 'final', payload: { speech: text, utterances: text ? [{ text, emotion: 'normal' }] : [], _deliberate_silence: !text } },
      { type: 'stream_end' },
    ];
    return new Response(events.map(event => JSON.stringify(event)).join('\n') + '\n', { headers: { 'Content-Type': 'application/x-ndjson' } });
  } });
  const env = createEnvironment({ ...backend, tauri: true, persistedState: {
    proactiveWakeEnabled: true, proactiveWakeIntervalSec: 15, screenVisionEnabled: false,
  } });
  const app = runtime.createPetApplication({ ...env, bundledCharacterAssets: { '/synthetic/normal.png': 'synthetic.png' } });
  t.after(() => app.dispose());
  assert.equal(await app.start(), true);
  const advance = async ms => { t.mock.timers.tick(ms); await tick(); };
  await advance(0);
  return { app, advance, requests: () => requests, elements: env.elements };
}

for (const first of ['silent', 'spoken', 'failed']) {
  test(`a ${first} observation releases the shared busy state and allows the next evaluation`, async t => {
    const f = await fixture(t, { first });
    await f.advance(16_000);
    assert.equal(f.requests(), 1);
    assert.equal(f.app.controllers.perception.proactiveWakeRunning, false);
    assert.equal(f.app.controllers.chat.sending, false, 'observations must not retain a voice-owned busy flag');
    assert.equal(f.app.controllers.perception.proactiveWakeStatus.lastOutcome, { silent: 'quiet', spoken: 'replied', failed: 'failed' }[first]);
    assert.ok(f.app.controllers.perception.proactiveWakeStatus.nextAt > Date.now());
    await f.advance(16_000);
    assert.equal(f.requests(), 2, 'automatic evaluation continues after completion, silence, or failure');
    assert.equal(f.app.controllers.chat.sending, false);
  });
}

test('observation cleanup does not clear an independently owned voice request', async t => {
  const pending = deferred();
  const f = await fixture(t, { pending });
  await f.advance(16_000);
  assert.equal(f.app.controllers.perception.proactiveWakeRunning, true);
  f.app.controllers.chat.setVoiceSending(true);
  pending.resolve();
  await tick();
  assert.equal(f.app.controllers.perception.proactiveWakeRunning, false);
  assert.equal(f.app.controllers.chat.sending, true);
  f.app.controllers.chat.setVoiceSending(false);
  assert.equal(f.app.controllers.chat.sending, false);
});

test('an interrupted observation records interruption and allows the next evaluation', async t => {
  const pending = deferred();
  const f = await fixture(t, { pending });
  await f.advance(16_000);
  f.app.controllers.chat.interruptReply({ announce: false });
  pending.resolve();
  await tick();
  assert.equal(f.app.controllers.perception.proactiveWakeStatus.lastOutcome, 'interrupted');
  assert.equal(f.app.controllers.chat.sending, false);
  await f.advance(16_000);
  assert.equal(f.requests(), 2);
});

test('observation results do not appear in another conversation', async t => {
  const f = await fixture(t);
  await f.advance(16_000);
  assert.equal(f.app.controllers.perception.proactiveWakeStatus.lastOutcome, 'quiet');
  f.app.state.sessionId = 'another-conversation';
  assert.equal(f.app.controllers.perception.proactiveWakeStatus.lastFinishedAt, 0);
  assert.equal(f.app.controllers.perception.proactiveWakeStatus.lastOutcome, '');
});
