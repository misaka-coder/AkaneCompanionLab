import assert from 'node:assert/strict';
import test from 'node:test';
import { createPlatform } from '../src/pet/platform.js';

const base = 'http://127.0.0.1:9999';

test('pet platform uses actual conversation transport for bootstrap, not an admin post or bare fetch', async () => {
  const calls = [];
  const platform = createPlatform({ window: { __TAURI_INTERNALS__: {}, navigator: {} }, document: {},
    getCurrentWindow: () => ({}), invoke: async (command, args) => {
      calls.push([command, args]);
      return { ok: true, body: JSON.stringify({ ok: true, token: 'pet-token', expiresAt: Date.now() + 600_000 }) };
    }, tauriFetch: async (_url, init) => {
      assert.equal(init.headers.get('X-Akane-Desktop-Chat-Token'), 'pet-token');
      return new Response('{}');
    } });
  await platform.backendFetch(base + '/api/bots/one/workbench/bootstrap', { method: 'POST', body: '{}' });
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'backend_admin_request');
  assert.ok(calls[0][1].request.url.endsWith('/control-center/desktop-chat-session'));
});
