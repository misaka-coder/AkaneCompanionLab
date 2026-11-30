import assert from "node:assert/strict";
import { test, after } from "node:test";
import { loadPetRuntime, createEnvironment, deferred, tick } from "./pet-runtime-harness.mjs";

const runtime = await loadPetRuntime();
after(() => runtime.close());
const json = body => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
function make(fetch) {
  const env = createEnvironment({ fetch });
  const app = runtime.createPetApplication({ ...env, bundledCharacterAssets: {} });
  env.elements.chatInput.blur = () => {};
  app.state.boundBotId = "goal-bot";
  app.state.sessionId = "desktop-goal";
  app.state.characterPackId = "cecilia";
  app.resourceState.health = "online";
  return { app, ...env };
}

test("stop state uses one scoped request without polling goal or questions", async () => {
  const requests = [];
  const { app } = make(async (input, init) => {
    requests.push({ url: new URL(input), init });
    return json({ok:true,status:'running',run_id:'role-item',execution_epoch:1,state_revision:'opaque',recovery:{}});
  });
  try {
    await app.controllers.goal.refresh();
    assert.equal(app.controllers.goal.canStop(), true);
    assert.equal(requests.length, 1);
    const {url,init} = requests[0];
    assert.equal(url.pathname, '/api/bots/goal-bot/workbench/state');
    assert.equal(url.searchParams.get('user_id'), 'desktop-goal');
    assert.equal(url.searchParams.get('character_pack_id'), 'cecilia');
    assert.equal(url.searchParams.get('real_user_id'), app.controllers.persistence.getProfileUserId());
    assert.equal(init.method, 'GET'); assert.equal(init.cache, 'no-store');
  } finally { app.dispose(); }
});

test("failed, empty and offline snapshots never enable stop", async () => {
  let snapshot = {ok:true,status:'running',run_id:'role-item',execution_epoch:1,state_revision:'opaque',recovery:{}};
  const {app} = make(async () => snapshot ? json(snapshot) : new Response('unavailable',{status:503}));
  try {
    await app.controllers.goal.refresh();assert.equal(app.controllers.goal.canStop(),true);
    snapshot=null;
    await app.controllers.goal.refresh();assert.equal(app.controllers.goal.canStop(),false);
    snapshot={ok:true,status:'idle'};
    await app.controllers.goal.refresh();assert.equal(app.controllers.goal.canStop(),false);
    app.resourceState.health='offline';
    await app.controllers.goal.refresh();assert.equal(app.controllers.goal.canStop(),false);
  } finally { app.dispose(); }
});

test("switching identity clears immediately, aborts reads and rejects a late old run", async () => {
  const delayed=deferred();let oldSignal;
  const {app} = make(async (input,init) => {
    if(new URL(input).searchParams.get('character_pack_id')==='cecilia') {
      oldSignal=init.signal;return delayed.promise;
    }
    return json({ok:true,status:'idle'});
  });
  try {
    const old=app.controllers.goal.refresh();
    app.state.characterPackId='new-character';
    assert.equal(oldSignal.aborted,true);
    assert.equal(app.controllers.goal.canStop(),false);
    await app.controllers.goal.refresh();
    delayed.resolve(json({ok:true,status:'running',run_id:'old-run',execution_epoch:1,state_revision:1}));
    await old;
    assert.equal(app.controllers.goal.canStop(),false);
  } finally { app.dispose(); }
});

test("dispose aborts reads and ignores late completion", async () => {
  const delayed=deferred();let signal;
  const {app}=make(async (_input,init)=>{signal=init.signal;return delayed.promise;});
  const pending=app.controllers.goal.refresh();app.dispose();
  assert.equal(signal.aborted,true);delayed.reject(Error('late_failure'));await pending;
  assert.equal(app.controllers.goal.canStop(),false);
});

test("running empty draft stops; running draft sends steer; menu stop preserves draft", async () => {
  const requests = [];
  const { app, elements } = make(async (input, init) => {
    requests.push({ path: new URL(input).pathname, body: JSON.parse(init.body || "{}") });
    if (new URL(input).pathname.endsWith('/state')) return json({ok:true,status:'running',run_id:'role-item',execution_epoch:1,state_revision:'opaque',recovery:{}});
    return json({ ok: true });
  });
  try {
    app.controllers.ui.bindUi();
    app.controllers.chat.beginTurn("user");
    app.controllers.status.updateActivityControls();
    assert.equal(elements.chatSubmit.dataset.mode, "stop");
    app.controllers.input.submitChatInput();
    await tick();
    assert.equal(requests.filter(row => row.path.endsWith("/workbench/stop")).length, 1);
    elements.chatInput.value = "新的约束";
    app.controllers.status.updateActivityControls();
    assert.equal(elements.chatSubmit.dataset.mode, "send");
    assert.equal(elements.chatSubmit.title, "发送插话");
    app.controllers.input.submitChatInput();
    await tick();
    assert.equal(requests.filter(row => row.path.endsWith("/think/steer") && row.body.message === "新的约束").length, 1);
    elements.chatInput.value = "保留这份草稿";
    elements.stopReply.dispatchEvent(new Event("click"));
    await tick();
    assert.equal(elements.chatInput.value, "保留这份草稿");
    assert.equal(requests.filter(row => row.path.endsWith("/workbench/stop")).length, 2);
    assert.equal(requests.filter(row => row.path.endsWith("/think/steer")).length, 1);
    app.controllers.chat.endTurn(app.controllers.chat.activeTurnToken);
    app.controllers.goal.reset();
    elements.chatInput.value = "";
    app.controllers.status.updateActivityControls();
    assert.equal(elements.chatSubmit.disabled, true);
  } finally { app.dispose(); }
});

test("repeat run-state refresh coalesces while pending", async () => {
  const delayed=deferred();let requests=0;
  const {app}=make(async()=>{requests++;await delayed.promise;return json({ok:true,status:'idle'});});
  try {
    const first=app.controllers.goal.refresh(),duplicate=app.controllers.goal.refresh();
    assert.equal(requests,1);delayed.resolve();await Promise.all([first,duplicate]);
    assert.equal(app.controllers.goal.canStop(),false);
  } finally {app.dispose();}
});

test("attachment-only draft sends steer; importing never consumes draft and menu stop stays available", async () => {
  const requests = [];
  const { app, elements } = make(async (input, init) => {
    requests.push({path: new URL(input).pathname, body: JSON.parse(init.body || "{}")});
    return json({ok: true});
  });
  try {
    app.controllers.chat.beginTurn("user");
    const attachments = app.controllers.attachments.pendingAttachments;
    attachments.add([{attachment_id: "file-a", title: "附件"}]);
    assert.equal(elements.chatSubmit.dataset.mode, "send");
    const endImport = attachments.beginImport();
    assert.equal(elements.chatSubmit.disabled, true);
    assert.equal(elements.stopReply.disabled, false);
    app.controllers.input.submitChatInput();
    assert.equal(attachments.list().length, 1);
    assert.equal(requests.length, 0);
    endImport();
    app.controllers.input.submitChatInput();
    await tick();
    const steer = requests.find(row => row.path.endsWith("/think/steer"));
    assert.deepEqual(steer.body.current_attachment_ids, ["file-a"]);
    assert.equal(steer.body.message, "请查看这些附件。");
    assert.equal(attachments.list().length, 0);
  } finally { app.dispose(); }
});

test('queued recovery can be stopped but maintenance alone is not an active run', async()=>{
  const snapshot={ok:true,status:'queued',run_id:'queue-item',execution_epoch:0,state_revision:'opaque',
    recovery:{stage:'queued',stoppable:true},maintenance:{state:'needs_attention',committed:false}};
  const {app}=make(async()=>json(snapshot));
  try {
    await app.controllers.goal.refresh();assert.equal(app.controllers.goal.canStop(),true);
    snapshot.status='completed';snapshot.recovery={};
    await app.controllers.goal.refresh();assert.equal(app.controllers.goal.canStop(),false);
  } finally {app.dispose();}
});

test('exact stop echoes opaque CAS once and refreshes after conflict without identity fallback', async () => {
  const delayed=deferred();const requests=[];
  const snapshot={ok:true,status:'queued',run_id:'queue-original',execution_epoch:0,state_revision:'queue-revision',recovery:{stage:'queued',stoppable:true}};
  const {app}=make(async(input,init)=>{
    const path=new URL(input).pathname;requests.push({path,body:JSON.parse(init?.body || '{}')});
    if(path.endsWith('/state'))return json(snapshot);
    if(path.endsWith('/stop')){await delayed.promise;return new Response(JSON.stringify({detail:'revision_conflict'}),{status:409});}
    return json({ok:true,goal:null,questions:[]});
  });
  try{
    await app.controllers.goal.refresh();const stopping=app.controllers.goal.stop();
    assert.equal(await app.controllers.goal.stop(),false);
    snapshot.state_revision='new-revision';delayed.resolve();
    await assert.rejects(stopping,/revision_conflict/);
    const writes=requests.filter(r=>r.path.endsWith('/stop'));
    assert.equal(writes.length,1);assert.match(writes[0].path,/workbench\/stop$/);
    assert.equal(writes[0].body.run_id,'queue-original');assert.equal(writes[0].body.expected_execution_epoch,0);
    assert.equal(writes[0].body.expected_revision,'queue-revision');
    assert.equal(requests.filter(r=>r.path.endsWith('/state')).length,2);
    assert.equal(requests.some(r=>r.path.endsWith('/think/stop')),false);
  }finally{app.dispose();}
});

test('unavailable run snapshot never sends an identity-only stop', async()=>{
  const writes=[];const {app}=make(async(input,init)=>{
    if(init?.method==='POST')writes.push(input);
    return new URL(input).pathname.endsWith('/state')?new Response('unavailable',{status:503}):json({ok:true,goal:null,questions:[]});
  });
  try{await assert.rejects(app.controllers.goal.stop(),/没有已确认可停止/);assert.deepEqual(writes,[]);}
  finally{app.dispose();}
});
