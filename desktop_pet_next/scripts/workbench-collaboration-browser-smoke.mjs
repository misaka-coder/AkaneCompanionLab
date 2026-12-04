// Real AgentRoomsView SFC browser smoke test with isolated in-memory CollaborationApi.
// Covers room creation, member invite/remove, @mention autocomplete + send, reply quote,
// serial wake popover, archive/dissolve confirmation, P2P overview + detail refresh,
// jump-to-session event, 480px responsive width, and legacy 405 graceful degradation.
// Set AKANE_COLLABORATION_PREVIEW_DIR to save one default-theme full-shell PNG.
import assert from "node:assert/strict";
import { mkdir, rm } from "node:fs/promises";
import { resolve } from "node:path";
import { createServer } from "vite";

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || "playwright");
const fixtureModuleId = "/__collaboration_smoke_entry.js";
const fixtureHtml = `<!doctype html><html lang="zh-CN" data-theme="light" data-palette="sage"><head><meta charset="utf-8"><title>协作群聊面板烟测</title></head>
<body><div id="app"></div><script type="module" src="${fixtureModuleId}"></script>
<style>
html, body, #app { height: 100%; margin: 0; background: var(--bg); }
.fixture { height: 100vh; display: flex; }
</style>
</body></html>`;

const fixtureApi = `
const participants = [
  { participant_ref: 'parent_model', kind: 'parent_model', display_name: '塞西莉亚', status: 'idle', model: 'deepseek-flash', archived: false },
  { participant_ref: 'subagent_back', kind: 'subagent', display_name: '后端助手', status: 'running', model: 'gpt-6.2-sol', archived: false },
  { participant_ref: 'subagent_qa', kind: 'subagent', display_name: '只读审查员', status: 'idle', model: 'gpt-6.2-sol', archived: false },
];

let seqCounter = 0;
let legacy405 = false;
const rooms = new Map();
const membersByRoom = new Map();
const eventsByRoom = new Map();
const wakesByRoom = new Map();
const openedSessions = [];
const calls = [];
window.__collabCalls = calls;
window.__openedSessions = openedSessions;
window.__setLegacy405 = (v) => { legacy405 = Boolean(v); };

function nowMs() { return Date.now(); }

function seedInitialRoom() {
  const room = {
    room_id: 'room_seed',
    owner_ref: 'human',
    title: '架构讨论群',
    announcement: '公共结论放群里，细节排查走私聊',
    status: 'active',
    revision: 1,
    last_seq: 2,
    close_seq: null,
    member_count: 2,
    created_at: nowMs() - 60000,
    updated_at: nowMs() - 10000,
    my_membership_id: 'rm_human_1',
    permissions: ['read', 'post', 'set_announcement', 'invite', 'remove', 'archive', 'dissolve', 'wake'],
  };
  rooms.set(room.room_id, room);
  membersByRoom.set(room.room_id, [
    { participant_ref: 'human', kind: 'human', display_name: '我', status: 'idle', model: '', archived: false, membership_id: 'rm_human_1', role: 'owner', joined_seq: 1, left_seq: null },
    { ...participants[0], membership_id: 'rm_char_1', role: 'member', joined_seq: 2, left_seq: null },
  ]);
  eventsByRoom.set(room.room_id, [
    { seq: 1, event_id: 'ev_1', kind: 'room_created', created_at: nowMs() - 60000, sender_ref: 'human', sender_label: '我', subject_membership_id: 'rm_human_1', body: '', mentions: [], reply_to_seq: null, data: { title: '架构讨论群' } },
    { seq: 2, event_id: 'ev_2', kind: 'message', created_at: nowMs() - 10000, sender_ref: 'parent_model', sender_label: '塞西莉亚', subject_membership_id: null, body: '我已经在群里就位啦！', mentions: [], reply_to_seq: null, data: {} },
  ]);
  wakesByRoom.set(room.room_id, []);
}
seedInitialRoom();

function throw405() {
  throw Object.assign(Error('Method Not Allowed'), { status: 405, code: 'Method Not Allowed' });
}

const api = {
  async participants() {
    calls.push({ op: 'participants' });
    if (legacy405) throw405();
    return { ok: true, participants, next_cursor: null };
  },
  async rooms(query = {}) {
    calls.push({ op: 'rooms', query });
    if (legacy405) throw405();
    const list = Array.from(rooms.values()).filter(r => query.include_archived || r.status === 'active');
    return { ok: true, rooms: list, next_cursor: null };
  },
  async createRoom(body) {
    calls.push({ op: 'createRoom', body });
    if (legacy405) throw405();
    const rid = 'room_new_' + (++seqCounter);
    const ms = [
      { participant_ref: 'human', kind: 'human', display_name: '我', status: 'idle', model: '', archived: false, membership_id: 'rm_h_' + rid, role: 'owner', joined_seq: 1, left_seq: null },
    ];
    let seq = 1;
    const evs = [
      { seq: 1, event_id: 'ev_' + rid + '_1', kind: 'room_created', created_at: nowMs(), sender_ref: 'human', sender_label: '我', subject_membership_id: 'rm_h_' + rid, body: '', mentions: [], reply_to_seq: null, data: { title: body.title } },
    ];
    for (const pref of body.participants || []) {
      const p = participants.find(x => x.participant_ref === pref);
      if (!p) continue;
      seq += 1;
      const mid = 'rm_' + pref + '_' + rid;
      ms.push({ ...p, membership_id: mid, role: 'member', joined_seq: seq, left_seq: null });
      evs.push({ seq, event_id: 'ev_' + rid + '_' + seq, kind: 'member_joined', created_at: nowMs(), sender_ref: 'human', sender_label: '我', subject_membership_id: mid, body: '', mentions: [], reply_to_seq: null, data: { participant_ref: pref, display_name: p.display_name } });
    }
    const room = {
      room_id: rid, owner_ref: 'human', title: body.title, announcement: body.announcement || '',
      status: 'active', revision: 1, last_seq: seq, close_seq: null, member_count: ms.length,
      created_at: nowMs(), updated_at: nowMs(), my_membership_id: 'rm_h_' + rid,
      permissions: ['read', 'post', 'set_announcement', 'invite', 'remove', 'archive', 'dissolve', 'wake'],
    };
    rooms.set(rid, room);
    membersByRoom.set(rid, ms);
    eventsByRoom.set(rid, evs);
    wakesByRoom.set(rid, []);
    return { ok: true, status: 'committed', room_id: rid, event_id: evs[evs.length - 1].event_id, seq, revision: 1, duplicate: false, wakes: [] };
  },
  async room(roomId) {
    if (legacy405) throw405();
    return { ok: true, room: { ...rooms.get(roomId) }, members: [...(membersByRoom.get(roomId) || [])] };
  },
  async roomAction(roomId, body) {
    calls.push({ op: 'roomAction', roomId, body });
    const room = rooms.get(roomId);
    const evs = eventsByRoom.get(roomId);
    const nextSeq = room.last_seq + 1;
    room.last_seq = nextSeq;
    room.revision += 1;
    room.updated_at = nowMs();
    if (body.action === 'set_announcement') {
      room.announcement = body.announcement || '';
      evs.push({ seq: nextSeq, event_id: 'ev_' + roomId + '_' + nextSeq, kind: 'announcement_changed', created_at: nowMs(), sender_ref: 'human', sender_label: '我', subject_membership_id: null, body: room.announcement, mentions: [], reply_to_seq: null, data: {} });
    } else if (body.action === 'archive' || body.action === 'dissolve') {
      room.status = body.action === 'archive' ? 'archived' : 'dissolved';
      room.close_seq = nextSeq;
      evs.push({ seq: nextSeq, event_id: 'ev_' + roomId + '_' + nextSeq, kind: room.status, created_at: nowMs(), sender_ref: 'human', sender_label: '我', subject_membership_id: null, body: '', mentions: [], reply_to_seq: null, data: {} });
    }
    return { ok: true, status: 'committed', room_id: roomId, event_id: evs[evs.length - 1].event_id, seq: nextSeq, revision: room.revision, duplicate: false, wakes: [] };
  },
  async inviteMembers(roomId, body) {
    calls.push({ op: 'inviteMembers', roomId, body });
    const room = rooms.get(roomId);
    const ms = membersByRoom.get(roomId);
    const evs = eventsByRoom.get(roomId);
    for (const pref of body.participants) {
      const p = participants.find(x => x.participant_ref === pref);
      room.last_seq += 1;
      const mid = 'rm_inv_' + room.last_seq;
      ms.push({ ...p, membership_id: mid, role: 'member', joined_seq: room.last_seq, left_seq: null });
      evs.push({ seq: room.last_seq, event_id: 'ev_' + roomId + '_' + room.last_seq, kind: 'member_joined', created_at: nowMs(), sender_ref: 'human', sender_label: '我', subject_membership_id: mid, body: '', mentions: [], reply_to_seq: null, data: { participant_ref: pref, display_name: p.display_name } });
    }
    room.revision += 1;
    room.member_count = ms.filter(m => m.left_seq === null).length;
    return { ok: true, status: 'committed', room_id: roomId, event_id: evs[evs.length - 1].event_id, seq: room.last_seq, revision: room.revision, duplicate: false, wakes: [] };
  },
  async removeMember(roomId, membershipId, body) {
    calls.push({ op: 'removeMember', roomId, membershipId, body });
    const room = rooms.get(roomId);
    const ms = membersByRoom.get(roomId);
    const evs = eventsByRoom.get(roomId);
    const target = ms.find(m => m.membership_id === membershipId);
    room.last_seq += 1;
    room.revision += 1;
    target.left_seq = room.last_seq;
    room.member_count = ms.filter(m => m.left_seq === null).length;
    evs.push({ seq: room.last_seq, event_id: 'ev_' + roomId + '_' + room.last_seq, kind: 'member_left', created_at: nowMs(), sender_ref: 'human', sender_label: '我', subject_membership_id: membershipId, body: '', mentions: [], reply_to_seq: null, data: { participant_ref: target.participant_ref, display_name: target.display_name } });
    return { ok: true, status: 'committed', room_id: roomId, event_id: evs[evs.length - 1].event_id, seq: room.last_seq, revision: room.revision, duplicate: false, wakes: [] };
  },
  async messages(roomId, query = {}) {
    if (legacy405) throw405();
    const after = Number(query.after_seq || 0);
    const all = eventsByRoom.get(roomId) || [];
    const evs = all.filter(e => e.seq > after).slice(0, Number(query.limit || 100));
    const hi = all.length ? all[all.length - 1].seq : 0;
    const next = evs.at(-1)?.seq ?? after;
    return { ok: true, room_id: roomId, events: evs, next_after_seq: next, high_water_seq: hi, has_more: next < hi, next_cursor: null };
  },
  async postMessage(roomId, body) {
    calls.push({ op: 'postMessage', roomId, body });
    if (window.__holdNextPost) {
      window.__holdNextPost = false;
      await new Promise(resolve => { window.__releasePost = resolve; });
    }
    if (window.__failNextPost) {
      window.__failNextPost = false;
      throw Error('未收到确认');
    }
    const room = rooms.get(roomId);
    const evs = eventsByRoom.get(roomId);
    room.last_seq += 1;
    room.updated_at = nowMs();
    const ev = {
      seq: room.last_seq, event_id: 'ev_' + roomId + '_' + room.last_seq, kind: 'message', created_at: nowMs(),
      sender_ref: 'human', sender_label: '我', subject_membership_id: null,
      body: body.body, mentions: body.mentions || [], reply_to_seq: body.reply_to_seq ?? null, data: {},
    };
    evs.push(ev);
    return { ok: true, status: 'committed', room_id: roomId, event_id: ev.event_id, seq: ev.seq, revision: room.revision, duplicate: false, wakes: [] };
  },
  async wakeMembers(roomId, body) {
    calls.push({ op: 'wakeMembers', roomId, body });
    const room = rooms.get(roomId);
    const evs = eventsByRoom.get(roomId);
    room.last_seq += 1;
    const ev = {
      seq: room.last_seq, event_id: 'ev_' + roomId + '_' + room.last_seq, kind: 'speak_requested', created_at: nowMs(),
      sender_ref: 'human', sender_label: '我', subject_membership_id: null, body: body.body || '', mentions: body.membership_ids, reply_to_seq: null,
      data: { order: body.order || 'serial' },
    };
    evs.push(ev);
    wakesByRoom.set(roomId, body.membership_ids.map((mid, i) => ({
      wake_id: 'wake_' + i, event_seq: ev.seq, membership_id: mid, state: i === 0 ? 'admitted' : 'pending',
    })));
    return { ok: true, status: 'committed', room_id: roomId, event_id: ev.event_id, seq: ev.seq, revision: room.revision, duplicate: false, wakes: [] };
  },
  async wakes(roomId) {
    return { ok: true, room_id: roomId, wakes: wakesByRoom.get(roomId) || [] };
  },
  async p2pThreads() {
    calls.push({ op: 'p2pThreads' });
    return {
      ok: true,
      threads: [{ thread_ref: 'p2p_1', lo_party: 'parent_model', hi_party: 'subagent_back', last_id: 10, message_count: 1, snippet: '切片 1 已交付' }],
      next_cursor: null,
    };
  },
  async p2pMessages() {
    calls.push({ op: 'p2pMessages' });
    return {
      ok: true,
      messages: [{
        id: 10, message_ref: 'msg_p2p_10', thread_ref: 'p2p_1',
        sender_key: 'subagent_back', recipient_key: 'parent_model',
        sender_label_at_send: '后端助手', recipient_label_at_send: '塞西莉亚',
        body: '切片 1 已交付，27/27 全绿', disposition: 'dialogue', reply_to: null,
        accepted_at: Math.floor(nowMs() / 1000), queue_status_at_admission: 'queued',
        state: 'accepted', state_revision: 1, state_source: 'indexed', job_status: null, in_history: false,
      }],
      has_more: false, next_before_id: 10, next_after_id: 10,
    };
  },
  async p2pMessage(refId) {
    calls.push({ op: 'p2pMessage', refId });
    return {
      ok: true,
      message: {
        id: 10, message_ref: refId, thread_ref: 'p2p_1',
        sender_key: 'subagent_back', recipient_key: 'parent_model',
        sender_label_at_send: '后端助手', recipient_label_at_send: '塞西莉亚',
        body: '切片 1 已交付，27/27 全绿', disposition: 'dialogue', reply_to: null,
        accepted_at: Math.floor(nowMs() / 1000), queue_status_at_admission: 'queued',
        state: 'succeeded', state_revision: 2, state_source: 'job', job_status: 'succeeded', in_history: true,
      },
    };
  },
  async resourceBlob(rid, g) {
    calls.push({ op: 'resourceBlob', rid, g });
    return new Blob(['room artifact ok'], { type: 'text/plain' });
  },
};
`;

const fixtureScript = `
import { createApp, h, ref } from 'vue';
import AgentRoomsView from '/src/workbench/rooms/AgentRoomsView.vue';
import '/src/workbench/ui/workbench.css';
${fixtureApi}

const Root = {
  setup() {
    const scope = ref('scope-1');
    window.__resetScope = (s) => { scope.value = s; };
    return () => h('div', { class: 'fixture' }, [
      h(AgentRoomsView, {
        api,
        connected: true,
        scopeKey: scope.value,
        onOpenSession: (refId) => openedSessions.push(refId),
      }),
    ]);
  },
};
createApp(Root).mount('#app');
`;

// Real workbench.html/App.vue, including the titlebar, rail, production styles and
// collaboration transport. Only its dev host boundary is replaced. No live accounts.
const shellHost = `(() => {
  ${fixtureApi}
  const rid = 'room_seed';
  window.expectedSeq = body => eventsByRoom.get(rid).find(e => e.body === body)?.seq;
  window.appendPeer = (body, fromHuman = false) => {
    const room = rooms.get(rid), seq = ++room.last_seq;
    eventsByRoom.get(rid).push({ ...eventsByRoom.get(rid)[1], seq, event_id: 'history_' + seq, body,
      ...(fromHuman ? {sender_ref:'human',sender_label:'我'} : {}) });
  };
  for (let i = 0; i < 60; i++) window.appendPeer('协作记录 ' + (i + 1));
  window.appendPeer('群聊这边准备好了吗？', true);
  window.appendPeer('准备好了。我把今天的讨论整理在这里，方便大家接着看。');
  window.appendPeer('好，那就先从昨天的方案开始。', true);
  window.appendPeer('我会把达成一致的部分写进群公告。');
  window.appendPeer('可以，我们开始吧。', true);
  window.appendPeer('收到');
  window.__WORKBENCH_TEST_HOST__ = {
    load: async () => ({backendUrl:'http://fixture.invalid', instanceId:'test', boundBotId:'one', profileUserId:'owner', sessionId:'desktop', characterPackId:'cecilia'}),
    fetch: async (input, init) => {
      const url = new URL(input), path = url.pathname.split('/workbench/')[1];
      const query = Object.fromEntries(url.searchParams);
      if (init?.method === 'POST' && path === 'collaboration/rooms/' + rid + '/messages') {
        return Response.json(await api.postMessage(rid, JSON.parse(init.body)));
      }
      const reads = {
        sessions: () => ({character:{name:'塞西莉亚'}, sessions:[]}),
        state: () => ({status:'idle', recovery:{}}), events: () => ({events:[], cursor:0}),
        history: () => ({messages:[], has_more:false}), goal: () => ({goal:null}), questions: () => ({questions:[]}),
        'collaboration/rooms': () => api.rooms(), 'collaboration/participants': () => api.participants(),
        ['collaboration/rooms/' + rid]: () => api.room(rid),
        ['collaboration/rooms/' + rid + '/messages']: () => api.messages(rid,query),
        ['collaboration/rooms/' + rid + '/wakes']: () => api.wakes(rid),
      };
      if (!reads[path]) throw Error('Unhandled fixture endpoint: ' + path);
      return Response.json({ok:true, ...await reads[path]()});
    },
  };
})();`;

async function measure(page) {
  return page.evaluate(() => {
    const get = s => document.querySelector(s), rect = s => get(s).getBoundingClientRect();
    const stream = get('.message-stream'), last = stream.lastElementChild.getBoundingClientRect();
    const inWindow = el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight + 1 &&
        r.left >= 0 && r.right <= innerWidth + 1 && el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    };
    return {
      titleTop: rect('.desk-titlebar').top, pageY: scrollY, shellY: get('.workbench').scrollTop,
      documentOverflow: document.scrollingElement.scrollHeight - innerHeight,
      top: stream.scrollTop, gap: stream.scrollHeight - stream.clientHeight - stream.scrollTop,
      streamHeight: stream.clientHeight, range: stream.scrollHeight - stream.clientHeight,
      lastVisible: last.top >= rect('.message-stream').top - 1 && last.bottom <= Math.min(innerHeight,rect('.message-stream').bottom) + 1,
      bubbleRatio: last.width / stream.clientWidth,
      controlsInWindow: [...document.querySelectorAll('.room-composer textarea, .composer-toolbar button')].every(inWindow),
    };
  });
}

async function verifyShellLayout(page) {
  const stream = page.locator('.message-stream');
  const lastBody = stream.locator('.msg-body').last();
  await lastBody.filter({hasText:'收到'}).waitFor({state:'attached'}).catch(async err => {
    console.error('Full-shell fixture did not load:', (await page.locator('body').innerText()).slice(-1000));
    throw err;
  });
  const initial = await measure(page);
  if (process.env.AKANE_COLLABORATION_PREVIEW_DIR) {
    const dir = resolve(process.env.AKANE_COLLABORATION_PREVIEW_DIR);
    await mkdir(dir, {recursive:true});
    await page.screenshot({path:resolve(dir, 'collaboration-workbench.png'), animations:'disabled'});
  }

  // Read older messages with a real wheel gesture. If the stream is broken, still
  // exercise Reply on a physically visible bubble to capture the original focus jump.
  const box = await stream.boundingBox();
  await page.mouse.move(box.x + box.width / 2, Math.min(box.y + 80, page.viewportSize().height - 10));
  await page.mouse.wheel(0, -680);
  if (initial.top > 100) await page.waitForFunction(top => document.querySelector('.message-stream').scrollTop < top - 100, initial.top);
  const visibleReply = await page.evaluate(() => {
    for (const btn of document.querySelectorAll('.msg-reply-btn')) {
      const r = btn.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      if (btn.contains(document.elementFromPoint(x,y))) {
        const body = btn.closest('.msg-bubble').querySelector('.msg-body').textContent.trim();
        return {x,y,seq:window.expectedSeq(body)};
      }
    }
    throw Error('No reply button is physically clickable in the viewport');
  });
  const before = await measure(page);
  await page.mouse.click(visibleReply.x,visibleReply.y); // locator.click() would itself scroll ancestors
  await page.locator('.composer-chips .chip').waitFor({state:'attached'});
  const after = await measure(page);
  console.log('Full-shell Reply geometry (initial / reading / focused):', { initial, before, after });
  assert.ok((await page.locator('.composer-chips .chip').innerText()).includes('回复 #' + visibleReply.seq + ' '), 'incorrect reply reference');
  assert.ok(await page.locator('.room-composer textarea').evaluate(el => el === document.activeElement));
  for (const m of [initial,before,after]) {
    assert.ok(Math.abs(m.titleTop) <= 1 && m.pageY === 0 && m.shellY === 0 && m.documentOverflow <= 1, 'Reply displaced the workbench shell');
    assert.ok(m.controlsInWindow, 'composer input or toolbar off-screen/occluded');
  }
  assert.ok(initial.range > initial.streamHeight && initial.gap <= 2 && initial.lastVisible, 'long history must open at its tail inside the stream');
  assert.ok(initial.bubbleRatio < 0.8, 'a short peer bubble must not stretch across the middle column');
  assert.ok(before.gap > 100 && Math.abs(after.top - before.top) <= 2, 'Reply moved the reading position');

  await page.evaluate(() => window.appendPeer('翻阅期间新消息'));
  await lastBody.filter({hasText:'翻阅期间新消息'}).waitFor({state:'attached'}); // real polling, no locator auto-scroll
  assert.ok(Math.abs((await measure(page)).top - after.top) <= 2, 'incoming message stole the reading position');
  await page.mouse.move(box.x + box.width / 2, box.y + 80);
  await page.mouse.wheel(0, 20000);
  await page.waitForFunction(() => {const s=document.querySelector('.message-stream');return s.scrollHeight-s.clientHeight-s.scrollTop<=2;});
  // More than one backend page arrives between polls. A consumer that mistakes
  // high_water_seq for next_after_seq would never render the remaining messages.
  const count = await stream.locator('.msg-bubble').count();
  await page.evaluate(() => {
    for (let i = 0; i < 103; i++) window.appendPeer('分页增量 ' + i);
    window.appendPeer('底部跟随的新消息');
  });
  await lastBody.filter({hasText:'底部跟随的新消息'}).waitFor({state:'attached'});
  assert.equal(await stream.locator('.msg-bubble').count(), count + 104, 'missing or duplicate page of messages');
  const end = await measure(page);
  assert.ok(end.lastVisible && end.gap <= 2 && end.controlsInWindow && Math.abs(end.titleTop) <= 1, 'new tail not visible within anchored shell');
}

const cacheDir = resolve('tmp', `workbench-collaboration-smoke-${process.pid}`, 'vite-cache');
const server = await createServer({
  cacheDir,
  server: { host: "127.0.0.1", port: 0 },
  plugins: [
    {
      name: "collaboration-smoke-virtual-entry",
      configureServer(viteServer) {
        viteServer.middlewares.use((req, res, next) => {
          if (req.url === "/__collaboration_smoke") {
            res.statusCode = 200;
            res.setHeader("Content-Type", "text/html; charset=utf-8");
            res.end(fixtureHtml);
            return;
          }
          next();
        });
      },
      resolveId(id) {
        return id === fixtureModuleId ? id : null;
      },
      load(id) {
        return id === fixtureModuleId ? fixtureScript : null;
      },
    },
  ],
});

let browser;
try {
  await server.listen();
  browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (e) => {
    errors.push(e.message);
    console.error(e.message);
  });

  const baseUrl = server.resolvedUrls.local[0];
  await page.addInitScript({content: `if (location.search.includes('test=1')) { ${shellHost} }`});
  await page.goto(`${baseUrl}workbench.html?test=1&rooms=1`, { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.locator('.workbench.is-rooms-mode .desk-navigation-rail').waitFor();
  await verifyShellLayout(page);
  // Real live-state and HTTP JSON projection, including the quoted message.
  await page.locator('.wake-policy').focus();
  await page.keyboard.press('Space');
  await page.locator('.room-composer textarea').fill('只记下这条结论');
  await page.locator('.send-btn').click();
  await page.locator('.msg-body').filter({hasText:'只记下这条结论'}).waitFor();
  const lastPost = () => page.evaluate(() => window.__collabCalls.filter(c => c.op === 'postMessage').at(-1));
  const wire = (await lastPost()).body;
  assert.equal(wire.wake_policy, 'sync');
  assert.equal(wire.user_id, 'desktop');
  assert.ok(wire.reply_to_seq > 0 && !('mentions' in wire));
  await page.goto(`${baseUrl}__collaboration_smoke`, { waitUntil: "domcontentloaded", timeout: 60000 });

  // 1. Seeded room loads with announcement and message.
  await page.getByRole("heading", { name: "架构讨论群" }).waitFor();
  assert.ok(await page.getByText("我已经在群里就位啦！").isVisible());

  // 2. Create a brand new room (e.g. 狼人杀大厅) with 2 members.
  await page.getByRole("button", { name: "新建群聊" }).click();
  await page.getByPlaceholder(/例如：架构讨论群/).fill("6人狼人杀大厅");
  await page.getByPlaceholder(/例如：公共进度发这里/).fill("天黑请闭眼，私聊走 P2P");
  await page.locator(".member-option").filter({ hasText: "塞西莉亚" }).click();
  await page.locator(".member-option").filter({ hasText: "后端助手" }).click();
  await page.getByRole("button", { name: "创建群聊" }).click();
  await page.getByRole("heading", { name: "6人狼人杀大厅" }).waitFor();

  // 3. Invite a 3rd member from right drawer.
  await page.getByRole("button", { name: "+ 拉入会话" }).click();
  await page.locator(".invite-option").filter({ hasText: "只读审查员" }).click();
  await page.getByRole("button", { name: /拉入（1）/ }).click();
  await page.getByText(/邀请了 只读审查员 加入群聊/).waitFor();

  // 4. Reply quote + @mention autocomplete + send message.
  const textarea = page.locator(".room-composer textarea");
  const policy = page.locator('.wake-policy');
  assert.equal(await policy.innerText(), '唤醒全员');
  await policy.click();
  assert.equal(await policy.getAttribute('aria-pressed'), 'true');
  await textarea.fill('先记录');
  const selectRoom = async title => {
    await page.locator('.room-row').filter({hasText:title}).click();
    await page.getByRole('heading', {name:title}).waitFor();
  };
  await selectRoom('架构讨论群');
  assert.equal(await policy.innerText(), '唤醒全员');
  assert.equal(await textarea.inputValue(), '');
  await textarea.fill('大家来讨论');
  await textarea.press('Enter');
  await page.locator('.msg-body').filter({hasText:'大家来讨论'}).waitFor();
  const broadcast = (await lastPost()).body;
  assert.equal(broadcast.wake_policy, 'all');
  assert.ok(!('mentions' in broadcast));
  await selectRoom('6人狼人杀大厅');
  assert.equal(await textarea.inputValue(), '先记录');
  assert.equal(await policy.innerText(), '只同步');
  await page.evaluate(() => { window.__failNextPost = true; });
  await textarea.press('Enter');
  await page.getByRole('alert').filter({hasText:'草稿已保留'}).waitFor();
  const failed = await lastPost();
  assert.equal(failed.body.wake_policy, 'sync');
  assert.equal(await textarea.inputValue(), '先记录');
  assert.equal(await policy.innerText(), '只同步');
  // Let the retry finish after we've begun a new draft in another room.
  await page.evaluate(() => { window.__holdNextPost = true; });
  await textarea.press('Enter');
  await page.waitForFunction(() => typeof window.__releasePost === 'function');
  assert.ok(await policy.isDisabled());
  assert.deepEqual(await lastPost(), failed);
  await selectRoom('架构讨论群');
  await textarea.fill('另一个群的草稿');
  await policy.click();
  await page.evaluate(() => window.__releasePost());
  assert.equal(await textarea.inputValue(), '另一个群的草稿');
  assert.equal(await policy.innerText(), '只同步');
  await selectRoom('6人狼人杀大厅');
  await page.locator('.msg-body').filter({hasText:'先记录'}).waitFor();
  assert.equal(await textarea.inputValue(), '');
  assert.equal(await policy.innerText(), '唤醒全员');
  await policy.click();
  await textarea.fill("白天开始 @塞西");
  await page.locator(".mention-option").filter({ hasText: "@塞西莉亚" }).waitFor();
  await textarea.press("Enter");
  assert.ok(await policy.isDisabled());
  assert.equal(await policy.innerText(), '仅唤醒 @');
  await textarea.press("Enter");
  await page.locator(".msg-bubble").filter({ hasText: "白天开始 @塞西莉亚" }).waitFor();
  const named = await lastPost();
  assert.deepEqual(named.body.mentions, ['rm_parent_model_' + named.roomId]);
  assert.ok(!('wake_policy' in named.body));
  assert.equal(await policy.innerText(), '唤醒全员');

  // A 480px room composer (not merely the P2P pane) keeps the switch and send action usable.
  await page.getByRole('button', {name:'收起成员', exact:true}).click();
  await page.setViewportSize({width:480,height:860});
  assert.ok(await policy.evaluate(el => {
    const r = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)) && document.documentElement.scrollWidth <= innerWidth + 1;
  }));
  await policy.click();
  assert.equal(await policy.innerText(), '只同步');
  await page.setViewportSize({width:1280,height:860});
  await page.getByRole('button', {name:'成员与公告'}).click();

  // 5. Trigger serial turn-taking wake popover -> shows live wake indicator.
  await page.getByRole("button", { name: "轮流发言" }).click();
  await page.getByRole("button", { name: "开始轮流发言" }).click();
  await page.locator(".wake-status-bar").waitFor();
  assert.ok((await page.locator(".wake-status-bar").innerText()).includes("正在准备发言"));

  // 6. Remove a member via inline 2-step confirmation.
  const qaRow = page.locator(".member-item").filter({ hasText: "只读审查员" });
  await qaRow.getByRole("button", { name: "移出群聊" }).click();
  await qaRow.getByRole("button", { name: "确认移出" }).click();
  await page.getByText(/将 只读审查员 移出了群聊/).waitFor();

  // 7. Archive room via 2-step confirmation -> becomes read-only.
  await page.getByRole("button", { name: "归档为只读" }).click();
  await page.getByRole("button", { name: "确认归档" }).click();
  await page.getByText(/当前为只读模式/).waitFor();
  assert.equal(await policy.count(), 0);

  // 8. Switch to P2P overview, expand message detail (verifies real-time job refresh) and click jump.
  await page.getByRole("button", { name: /私聊往来总览/ }).click();
  await page.getByText("切片 1 已交付，27/27 全绿").waitFor();
  await page.getByRole("button", { name: "详情" }).click();
  await page.getByText("已写入对方历史").waitFor();
  await page.locator(".party-link").filter({ hasText: "后端助手" }).click();
  const opened = await page.evaluate(() => window.__openedSessions);
  assert.deepEqual(opened, ["subagent_back"]);

  // 9. Responsive 480px viewport has zero horizontal overflow.
  await page.setViewportSize({ width: 480, height: 860 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflow <= 2, `narrow viewport overflowed by ${overflow}px`);
  await page.setViewportSize({ width: 1280, height: 860 });

  // 10. Legacy backend 405 graceful degradation.
  await page.evaluate(() => window.__resetScope('scope-2'));
  await selectRoom('架构讨论群');
  assert.equal(await textarea.inputValue(), '');
  assert.equal(await policy.innerText(), '唤醒全员');
  await page.evaluate(() => {
    window.__setLegacy405(true);
    window.__resetScope("scope-legacy");
  });
  await page.getByText("后端尚未启用协作房间").waitFor();

  assert.deepEqual(errors, []);
  console.log("workbench-collaboration-browser-smoke: ok");
} finally {
  if (browser) await browser.close();
  await server.close();
  await rm(resolve(cacheDir, '..'), { recursive: true, force: true }).catch(() => {});
}
