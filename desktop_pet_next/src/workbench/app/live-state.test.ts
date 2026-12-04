import { effectScope, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createLiveState } from "./live-state";
import { conversationGroups } from "../conversation/run-disclosure";
import type { HostState, ViewEvent, WorkbenchHost } from "../transport/api";
import type { ResourceView } from "./models";

const identity: HostState = {backendUrl:"http://fixture",instanceId:"test",boundBotId:"one",profileUserId:"owner",sessionId:"desktop",characterPackId:"cecilia"};
const e = (sequence:number,type:string,data={}): ViewEvent => ({sequence,type,data,run_id:"run",at:1,content_length:0});
const flush = async () => { for(let i=0;i<35;i++) await Promise.resolve(); await nextTick(); };
const cleanups: (()=>void)[] = [];
afterEach(() => { for(const cleanup of cleanups.splice(0)) cleanup(); vi.useRealTimers(); });

function fixture() {
  vi.useFakeTimers();
  const requests: {path:string;body:any;agent:string}[] = [];
  const observations: Record<string,ViewEvent[]> = {"":[],a:[]};
  let failedSend = false, bodyReads=0;
  const host: WorkbenchHost = {
    load: async () => ({...identity}), settings: async()=>{}, choose:async()=>({items:[]}),file:async()=>{ throw Error('unexpected file action'); },
    fetch: async (url,init) => {
      const parsed = new URL(url),path=parsed.pathname.split("/workbench")[1], agent=parsed.searchParams.get("agent_id") || "";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      requests.push({path,body,agent});
      const response = (data:unknown,status=200) => new Response(JSON.stringify(data),{status,headers:{"Content-Type":"application/json"}});
      if (path==="/sessions") return response({ok:true,character:{name:"塞西莉亚"},sessions:[{agent_id:"a",label:"开发伙伴",archived:false,status:"idle"}],next_cursor:0});
      if (path==="/events") {
        let rows=observations[agent] ?? [];
        const before=parsed.searchParams.get("before"), after=Number(parsed.searchParams.get("after")||0);
        if(before) rows=rows.filter(row=>row.sequence<Number(before));
        else rows=rows.filter(row=>row.sequence>after);
        return response({events:rows,has_more:false,cursor:rows.at(-1)?.sequence||0,previous_cursor:rows[0]?.sequence||null});
      }
      if (path==="/state") return response({status:"running",job_id:"original-job",execution_epoch:2,state_revision:4,recovery:{}});
      if (path==="/messages" && failedSend) {failedSend=false; throw Error("connection_lost_after_acceptance");}
      if (path.startsWith("/content/")) {bodyReads++;return response({ok:true,text:"完整正文".repeat(500),total:2000,next_offset:null});}
      if (path.startsWith("/activity/")) return response({ok:true,status:"completed",exit_code:0,tail:"新输出",next_cursor:"c2"});
      if (path==="/history") return response({messages:[],has_more:false,next_before_seq:null});
      return response({ok:true,run_id:"accepted"});
    }
  };
  const scope=effectScope();
  const c=scope.run(()=>createLiveState(host))!;
  cleanups.push(()=>{c.dispose();scope.stop();});
  return {c,host,requests,observations,failSend:()=>{failedSend=true;},bodyReads:()=>bodyReads};
}

const imageBytes = new Uint8Array([1, 2, 3, 4]);
describe('expanded message feedback', () => {
  it('shows pending, deduplicates clicks, retains failure and retries without losing the preview', async () => {
    const {c, host, observations} = fixture();
    observations[''] = [{...e(1, 'final', {text:'preview'}),content_length:100}];
    await c.connect(); await flush();
    const message = c.messages.value.at(-1)!;
    const original = host.fetch; let finish!: (r:Response)=>void; let reads=0;
    host.fetch = (url,init) => url.includes('/content/') ? (reads++,new Promise(resolve=>{finish=resolve;})) : original(url,init);
    const pending = c.expandMessage(message);
    expect(message.textLoading).toBe(true); await c.expandMessage(message); expect(reads).toBe(1);
    finish(new Response(JSON.stringify({detail:'read_failed'}),{status:500})); await pending;
    expect(message.textLoading).toBe(false); expect(message.textError).toBeTruthy(); expect(message.text).toBe('preview');
    const retry=c.expandMessage(message); expect(message.textError).toBe('');
    finish(new Response(JSON.stringify({text:'complete diff',total:13,next_offset:null}))); await retry;
    expect(message.text).toBe('complete diff'); expect(message.textOffset).toBeNull(); expect(message.textLoading).toBe(false);
  });
  it('ignores an old content response after changing the selected session', async () => {
    const {c, host, observations} = fixture();
    observations[''] = [{...e(1,'final',{text:'preview'}),content_length:100}];
    await c.connect(); await flush(); const message=c.messages.value.at(-1)!;
    const original=host.fetch; let finish!:(r:Response)=>void;
    host.fetch=(url,init)=>url.includes('/content/') ? new Promise(resolve=>{finish=resolve;}) : original(url,init);
    const pending=c.expandMessage(message); c.selectedId.value='a'; await flush();
    finish(new Response(JSON.stringify({text:'late',total:4,next_offset:null}))); await pending;
    expect(message.text).toBe('preview'); expect(message.textLoading).toBe(false);
  });
  it('does not reread a successfully loaded empty tool parameter record', async () => {
    const {c, host, observations}=fixture(); observations['']=[e(1,'tool_start',{tool_type:'manage_goal',call_ref:'t'})];
    await c.connect(); await flush(); const tool=c.messages.value[0].tools![0];
    const original=host.fetch; let reads=0;
    host.fetch=(url,init)=>url.includes('/content/') ? (reads++,Promise.resolve(new Response(JSON.stringify({text:'',total:0,next_offset:null})))) : original(url,init);
    await c.expandTool(tool); await c.expandTool(tool); expect(reads).toBe(1); expect(tool.inputText).toBe('');
  });
});
describe('custom prompt transport', () => {
  it('uses the selected role or agent identity, never reactivates a stale writer on A-B-A', async () => {
    const {c,requests}=fixture(); await c.connect(); await flush();
    const role = c.promptApi.value!; await role.read(); c.selectedId.value='a'; await flush();
    const agent = c.promptApi.value!; await agent.write({action:'end',id:'p',expected_revision:3});
    c.selectedId.value='character'; await flush(); await expect(role.read()).rejects.toMatchObject({outcome:'rejected'});
    await expect(agent.read()).rejects.toMatchObject({outcome:'rejected'});
    const calls=requests.filter(r=>r.path==='/custom-prompts'); expect(calls.map(r=>r.agent)).toEqual(['','a']);
    expect(calls[1].body).toMatchObject({action:'end',id:'p',expected_revision:3,agent_id:'a',real_user_id:'owner',user_id:'desktop',character_pack_id:'cecilia'});
  });
});
describe('working session model transport', () => {
  it('binds identity and selection, stays stable through polling, rejects retired adapters', async () => {
    const {c, host, requests} = fixture();
    const original = host.fetch;
    host.fetch = async (url, init) => {
      const path = new URL(url).pathname;
      if (path.endsWith('/model') || path.endsWith('/model/options')) {
        await original(url, init);
        return new Response(JSON.stringify({ok:true,agent_id:'a',revision:1,override_model:'chosen',
          default_model:'default',effective_model:'chosen',route_mode:'inherit',applies_to:'new_runs',
          models:['chosen'],candidate_ref:'ticket'}));
      }
      return original(url, init);
    };
    await c.connect(); await flush();
    expect(c.modelApi.value).toBeUndefined();
    c.selectedId.value = 'a'; await flush();
    expect(c.selected.value!.model).toBe('');
    const adapter = c.modelApi.value!;
    expect((await adapter.snapshot()).effective_model).toBe('chosen');
    await adapter.options();
    await adapter.select({model:'chosen',expected_revision:0,candidate_ref:'ticket'});
    const writes = requests.filter(r => r.path.startsWith('/model'));
    expect(writes.map(r => r.agent)).toEqual(['a','a','a']);
    expect(writes[2].body).toMatchObject({real_user_id:'owner',user_id:'desktop',character_pack_id:'cecilia',
      agent_id:'a',model:'chosen',expected_revision:0,candidate_ref:'ticket'});
    c.state.sessions.find(s => s.id === 'a')!.model = 'actual-later';
    expect(c.modelApi.value).toBe(adapter);
    c.selectedId.value = 'character'; await flush();
    await expect(adapter.select({model:'',expected_revision:1})).rejects.toMatchObject({outcome:'rejected'});
    expect(requests.filter(r => r.path.startsWith('/model'))).toHaveLength(3);
  });
  it('distinguishes rejected model writes from server/transport unknown outcomes', async () => {
    const {c, host} = fixture(); await c.connect(); c.selectedId.value='a'; await flush();
    let status = 400;
    host.fetch = async () => new Response(JSON.stringify({detail:'model_error'}),{status});
    await expect(c.modelApi.value!.select({model:'x',expected_revision:0})).rejects.toMatchObject({outcome:'rejected',code:'model_error'});
    status = 500;
    await expect(c.modelApi.value!.select({model:'x',expected_revision:0})).rejects.toMatchObject({outcome:'unknown'});
  });
});
describe('sidebar project metadata', () => {
  it('projects each list page independently and keeps missing metadata unknown', async () => {
    const {c, host} = fixture();
    const original = host.fetch;
    host.fetch = async (url, init) => {
      const target = new URL(url);
      if (!target.pathname.endsWith('/sessions')) return original(url, init);
      const later = target.searchParams.get('cursor') === '7';
      return new Response(JSON.stringify({ok:true, character:{name:'角色'},
        sessions: later ? [{agent_id:'b', label:'未知', status:'idle', archived:false}]
          : [{agent_id:'a', label:'已绑定', status:'idle', archived:false, project_summary:{available:true, bound:true, project_id:'p'}}],
        next_cursor:later ? null : 7}));
    };
    await c.connect(); await flush();
    expect(c.state.sessions.map(s => s.id)).toEqual(['character', 'a', 'b']);
    expect(c.state.sessions[1].projectSummary?.project_id).toBe('p');
    expect(c.state.sessions[2].projectSummary).toBeUndefined();
  });
  it('maps unvisited sessions and refreshes bindings without loading background histories', async () => {
    const {c, host, requests} = fixture();
    const original = host.fetch;
    let project = 'p1';
    host.fetch = async (url, init) => {
      const path = new URL(url).pathname;
      if (path.endsWith('/sessions')) return new Response(JSON.stringify({ok:true, character:{name:'角色'},
        sessions:[{agent_id:'a', label:'开发伙伴', status:'idle', archived:false,
          project_summary:{available:true, bound:true, project_id:project, name:'项目'}}], next_cursor:0}));
      if (path.endsWith('/projects') && init?.method === 'POST') { project = 'p2'; return new Response('{"ok":true}'); }
      return original(url, init);
    };
    await c.connect(); await flush();
    expect(c.state.sessions.find(s => s.id === 'a')?.projectSummary?.project_id).toBe('p1');
    expect(requests.filter(r => r.agent === 'a' && ['/state','/events','/history'].includes(r.path))).toHaveLength(0);
    await c.selectProject('a', {project_id:'p2'}); await flush();
    expect(c.state.sessions.find(s => s.id === 'a')?.projectSummary?.project_id).toBe('p2');
    expect(requests.filter(r => r.agent === 'a' && ['/state','/events','/history'].includes(r.path))).toHaveLength(0);
  });
});
describe('create session intent', () => {
  function creationFixture(host: WorkbenchHost) {
    const original = host.fetch, bodies: any[] = [], registered = new Map<string, string>();
    let fail = true;
    host.fetch = async (url, init) => {
      if (new URL(url).pathname.endsWith('/sessions') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)); bodies.push(body);
        if (!registered.has(body.request_id)) registered.set(body.request_id, 'created-' + registered.size);
        if (fail) { fail = false; throw Error('connection_lost_after_acceptance'); }
        return new Response(JSON.stringify({ok:true,agent_id:registered.get(body.request_id)}));
      }
      return original(url, init);
    };
    return {bodies, registered};
  }
  it('reuses the accepted key after response loss, then makes a fresh successful intent', async () => {
    const {c, host} = fixture(); await c.connect(); await flush();
    const {bodies, registered} = creationFixture(host);
    c.beginCreate();
    await expect(c.create('same', {project_id:'p'})).rejects.toThrow('connection_lost');
    await c.create('same', {project_id:'p'});
    expect(bodies[0].request_id).toBe(bodies[1].request_id); expect(registered.size).toBe(1);
    await c.create('same', {project_id:'p'});
    expect(bodies[2].request_id).not.toBe(bodies[1].request_id); expect(registered.size).toBe(2);
  });
  it.each(['name', 'project', 'reopen', 'scope'] as const)('starts a new intent on %s', async change => {
    const {c, host} = fixture(); await c.connect(); await flush();
    const {bodies} = creationFixture(host);
    await expect(c.create('same', {project_id:'p'})).rejects.toThrow('connection_lost');
    if (change === 'reopen') c.beginCreate();
    if (change === 'scope') { host.load = async () => ({...identity,characterPackId:'new'}); await c.validateConnection(); await flush(); }
    await c.create(change === 'name' ? 'different' : 'same', {project_id:change === 'project' ? 'q' : 'p'});
    expect(bodies[0].request_id).not.toBe(bodies[1].request_id);
  });
  it('retains the key if accepted creation is followed by a failed sidebar read', async () => {
    const {c, host} = fixture(); await c.connect(); await flush();
    const original = host.fetch, keys: string[] = [];
    let failRead = true;
    host.fetch = async (url, init) => {
      if (new URL(url).pathname.endsWith('/sessions')) {
        if (init?.method === 'POST') {
          keys.push(JSON.parse(String(init.body)).request_id);
          return new Response('{"ok":true,"agent_id":"created"}');
        }
        if (failRead) { failRead = false; throw Error('sidebar unavailable'); }
      }
      return original(url, init);
    };
    await expect(c.create('same')).rejects.toThrow('sidebar unavailable');
    await c.create('same'); expect(keys[0]).toBe(keys[1]);
  });
});
describe('archive selection ownership', () => {
  it.each(['stay', 'switch', 'return', 'identity'] as const)('only navigates the original selection: %s', async mode => {
    const {c, host} = fixture(); await c.connect(); await flush();
    c.selectedId.value = 'a'; await flush();
    const original = host.fetch;
    let finish!: () => void;
    host.fetch = (url, init) => new URL(url).pathname.endsWith('/sessions/a/action')
      ? new Promise(resolve => { finish = () => resolve(new Response('{"ok":true}')); })
      : original(url, init);
    const pending = c.archive(); await flush();
    if (mode === 'switch' || mode === 'return') { c.selectedId.value = 'character'; await flush(); }
    if (mode === 'return') { c.selectedId.value = 'a'; await flush(); }
    if (mode === 'identity') { host.load = async () => ({...identity,characterPackId:'new'}); await c.validateConnection(); await flush(); }
    const before = c.selectedId.value;
    finish(); expect(await pending).toBe(mode === 'stay');
    expect(c.selectedId.value).toBe(mode === 'stay' ? 'character' : before);
  });
});
describe("stalled live event recovery", () => {
  it("retries from the existing cursor and ignores a timed-out late response", async () => {
    const { c, host, observations, requests } = fixture();
    await c.connect(); await flush();
    observations[""] = [e(1, "model_delta", {request_id: "same-request", kind: "text", text: "already received"})];
    await vi.advanceTimersByTimeAsync(160); await flush();
    const original = host.fetch;
    let finish!: (response: Response) => void;
    let originalSignal: AbortSignal | null | undefined;
    let stalled = false;
    host.fetch = (url, init) => {
      if (!stalled && new URL(url).pathname.endsWith("/events")) {
        stalled = true; originalSignal = init?.signal;
        return new Promise(resolve => { finish = resolve; });
      }
      return original(url, init);
    };
    await vi.advanceTimersByTimeAsync(160); await flush();
    expect(stalled).toBe(true);
    observations[""] = [...observations[""], e(2, "model_delta", {request_id: "same-request", kind: "text", text: "new after reconnect"})];
    await vi.advanceTimersByTimeAsync(10_000); await flush();
    expect(originalSignal?.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(3000); await flush();
    const text = c.state.messages.character.map(m => m.text).join("");
    expect(text).toContain("new after reconnect");
    const before = requests.filter(r => r.path === "/events").length;
    finish(new Response(JSON.stringify({events:[e(100, "model_delta", {request_id:"same-request",kind:"text",text:"stale response"})],has_more:false})));
    await flush();
    expect(c.state.messages.character.map(m => m.text).join("")).not.toContain("stale response");
    expect(requests.filter(r => r.path === "/events").length).toBe(before);
  });
});
describe('submission attachment snapshots', () => {
  it('keeps dropped paths with the original agent and ignores results after identity changes', async () => {
    const { c, host } = fixture(); await c.connect(); await flush();
    let finish!: (value: {items:Record<string,any>[]}) => void;
    host.importPaths = vi.fn(() => new Promise<{items:Record<string,any>[]}>(resolve => {finish=resolve;}));
    c.selectedId.value='a'; await flush();
    const pending = c.choose({paths:['C:/example.png']});
    c.selectedId.value='character'; await flush();
    finish({items:[{attachment_id:'drop1',title:'example.png'}]}); await pending;
    expect(c.attachmentNames.a).toEqual(['example.png']); expect(c.attachmentNames.character).toBeUndefined();
    expect(host.importPaths).toHaveBeenCalledWith(expect.objectContaining({characterPackId:'cecilia'}),'a',['C:/example.png']);
    const old = c.choose({paths:['C:/old.png']});
    host.load=async()=>({...identity,characterPackId:'new'}); await c.validateConnection(); await flush();
    finish({items:[{attachment_id:'old',title:'old.png'}]}); await old;
    expect(c.attachmentNames.character).toBeUndefined();
  });
  it('accepts into the original session but preserves newly selected attachments and its draft', async () => {
    const { c, host, requests } = fixture(); await c.connect(); await flush();
    let nextFile = 'original';
    host.choose = async () => ({ items: [{ attachment_id: nextFile, title: nextFile }] });
    await c.choose();
    const original = host.fetch; let finish!: (response: Response) => void;
    host.fetch = (url, init) => url.includes('/messages?') ? new Promise(resolve => { finish = resolve; }) : original(url, init);
    const pending = c.send('text with files'); await flush();
    nextFile = 'new'; await c.choose();
    c.selectedId.value = 'a'; await flush();
    finish(new Response(JSON.stringify({ ok: true, run_id: 'accepted' })));
    expect(await pending).toBe(false);
    expect(c.attachmentNames.character).toEqual(['new']);
    expect(c.selectedId.value).toBe('a');
    host.fetch = original; c.selectedId.value = 'character'; await flush();
    expect(await c.send('next text')).toBe(true);
    expect(requests.filter(r => r.path === '/messages').at(-1)?.body.attachment_ids).toEqual(['new']);
  });

  it('never clears the new connection draft from an old accepted request', async () => {
    const { c, host } = fixture(); await c.connect(); await flush();
    const original = host.fetch; let finish!: (response: Response) => void;
    host.fetch = (url, init) => url.includes('/messages?') ? new Promise(resolve => { finish = resolve; }) : original(url, init);
    const pending = c.send('old identity'); await flush();
    host.load = async () => ({ ...identity, characterPackId: 'other' });
    await c.connect(); await flush();
    finish(new Response(JSON.stringify({ ok: true, run_id: 'accepted' })));
    expect(await pending).toBe(false);
  });
});
describe('context snapshot branches', () => {
  it('opens a history-only fork at its own cut without a first message or a parent-history read', async () => {
    const {c, host, requests} = fixture();
    const original = host.fetch, reads:string[] = [];
    host.fetch = async (url, init) => {
      const u = new URL(url), id = u.searchParams.get('agent_id') || '';
      if (u.pathname.endsWith('/sessions')) return Response.json({character:{name:'角色'},sessions:[
        {agent_id:'a',label:'gemini',archived:false,status:'idle',branch:{mode:'fork_after',source_agent_id:'parent'}}],next_cursor:0});
      if (u.pathname.endsWith('/history')) {
        reads.push(id); return Response.json({messages:[{seq_no:1,role:'user',content:id==='a'?'切点之前的提问':'切点之后'},
          {seq_no:2,role:'assistant',content:'选中的回复'}],has_more:false});
      }
      return original(url, init);
    };
    await c.connect(); await flush(); c.selectedId.value='a'; await flush();
    expect(c.messages.value.map(m=>m.text)).toEqual(['切点之前的提问','选中的回复']);
    c.selectedId.value='character'; await flush(); c.selectedId.value='a'; await flush();
    expect(reads).toEqual(['a']); expect(requests.some(r => r.path==='/messages')).toBe(false);
  });

  it('a background list refresh cannot invalidate the confirming branch read', async () => {
    const {c, host} = fixture(); await c.connect(); await flush();
    const original=host.fetch; let release!:()=>void, lists=0;
    host.fetch = async (url,init) => {
      if (url.includes('/branches?')) return Response.json({ok:true,agent_id:'a',branch:{mode:'fork_after'}});
      if (url.includes('/sessions?')) { lists++; await new Promise<void>(r=>{release=r;}); }
      return original(url,init);
    };
    const fork=c.forkAfter({id:'event:7',forkAfterId:'event:7',role:'user',speaker:'我',time:'',text:'原文'});
    await flush(); const polling=c.validateConnection(); await flush(); expect(lists).toBe(1);
    release(); await polling; expect(await fork).toBe(true); expect(c.selectedId.value).toBe('a');
  });

  it('keeps immutable prefix pages separate from local events when a fork already has a reply', async () => {
    const {c, host} = fixture(); const original=host.fetch;
    const views:string[]=[];
    host.fetch=async(url,init)=>{
      const u=new URL(url), q=u.searchParams;
      if(u.pathname.endsWith('/sessions')) return Response.json({character:{name:'角色'},next_cursor:0,sessions:[
        {agent_id:'a',label:'分支',status:'idle',branch:{mode:'fork_after',prefix_history_available:true}}]});
      if(q.get('agent_id')==='a' && u.pathname.endsWith('/events')){
        views.push(q.get('view')||'missing'); return Response.json({events:[{type:'input',sequence:2,at:3,run_id:'r',content_length:0,data:{text:'子会话继续'}}],has_more:false,cursor:2});
      }
      if(q.get('agent_id')==='a' && u.pathname.endsWith('/history')){
        views.push(q.get('view')||'missing'); const earlier=q.has('before');
        return Response.json({messages:[{seq_no:earlier?1:2,role:earlier?'user':'assistant',content:earlier?'起点':'切点'}],has_more:!earlier,next_before_seq:earlier?null:2});
      }
      return original(url,init);
    };
    await c.connect(); await flush(); c.selectedId.value='a'; await flush();
    expect(c.messages.value.map(m=>m.text)).toEqual(['切点','子会话继续']);
    await c.loadEarlier(); expect(c.messages.value.map(m=>m.text)).toEqual(['起点','切点','子会话继续']);
    expect(c.messages.value[0]).toMatchObject({id:'fork-prefix:1',branchable:false});
    expect(views.sort()).toEqual(['fork_prefix','fork_prefix','local']);
  });
  it('uses only attested checkpoints; forks without text using the final event, not the merged stage id', async () => {
    const {c,host,observations} = fixture();
    observations['']=[e(1,'input',{text:'old input'}),e(2,'model_start'),e(3,'final',{text:'done',fork_after_available:true})];
    await c.connect(); await flush();
    const [input,final]=c.messages.value;
    expect(input.forkAfterId).toBeUndefined(); expect(final.forkAfterId).toBe('event:3'); expect(final.id).not.toBe(final.forkAfterId);
    const original=host.fetch, bodies:any[]=[];
    host.fetch = (url,init) => {
      if (!url.includes('/branches?')) return original(url,init);
      bodies.push(JSON.parse(String(init?.body)));
      return Promise.resolve(Response.json(bodies.length === 1 ? {ok:true,agent_id:'a',run_id:'wrong'} : {ok:true,agent_id:'a',branch:{mode:'fork_after'}}));
    };
    await expect(c.forkAfter(input)).rejects.toThrow('没有可用的分支记录'); expect(bodies).toHaveLength(0);
    await expect(c.forkAfter(final)).rejects.toThrow('有效的分支回执'); expect(c.selectedId.value).toBe('character');
    await c.forkAfter(final); expect(bodies).toHaveLength(2); expect(bodies[1].request_id).toBe(bodies[0].request_id);
    expect(bodies[1]).toMatchObject({mode:'fork_after',event_id:'event:3'}); expect(bodies[1]).not.toHaveProperty('text');
    expect(c.selectedId.value).toBe('a');
  });
  it('reuses the request identity after unknown outcomes and never mutates original input', async () => {
    const {c,host} = fixture(); await c.connect(); await flush();
    const original = host.fetch, bodies: any[] = []; let failed = false;
    host.fetch = async (url,init) => {
      if (url.includes('/branches?')) { bodies.push(JSON.parse(String(init?.body))); if(!failed){failed=true;throw Error('branch_network_unknown');} return new Response(JSON.stringify({ok:true,agent_id:'a'})); }
      return original(url,init);
    };
    const input = {id:'event:7',role:'user' as const,speaker:'我',time:'',text:'原输入'};
    await expect(c.branch(input,'编辑输入')).rejects.toThrow('branch_network_unknown');
    await c.branch(input,'编辑输入'); await flush();
    expect(bodies[0].request_id).toBe(bodies[1].request_id); expect(bodies[1].event_id).toBe('event:7');
    expect(input.text).toBe('原输入'); expect(c.selectedId.value).toBe('a');
  });
  it('does not navigate to a late-created branch after the user switched sessions', async () => {
    const {c,host} = fixture(); await c.connect(); await flush();
    const original = host.fetch; let finish!: (value:Response) => void;
    host.fetch = (url,init) => url.includes('/branches?') ? new Promise(resolve=>{finish=resolve;}) : original(url,init);
    const pending=c.branch({id:'event:7',role:'user',speaker:'我',time:'',text:'原输入'},'新输入');
    c.selectedId.value='a'; await flush(); finish(new Response(JSON.stringify({ok:true,agent_id:'unexpected'}))); await pending;
    expect(c.selectedId.value).toBe('a');
  });
  it('locks pending writes, rejects incomplete receipts, and retries only the list after confirmation', async () => {
    const {c,host} = fixture(); await c.connect(); await flush();
    const input = {id:'event:7',role:'user' as const,speaker:'我',time:'',text:'原文'};
    const original = host.fetch, bodies: any[] = []; let finish!: (value:Response)=>void, failList = true;
    host.fetch = (url,init) => {
      if (url.includes('/branches?')) {
        bodies.push(JSON.parse(String(init?.body)));
        return new Promise(resolve => {finish=resolve;});
      }
      if (url.includes('/sessions?') && failList) { failList=false; return Promise.reject(Error('list_unavailable')); }
      return original(url,init);
    };
    const pending = c.branch(input,'修改');
    await expect(c.branch(input,'修改')).rejects.toThrow('正在创建分支');
    expect(bodies).toHaveLength(1);
    finish(Response.json({ok:true})); await expect(pending).rejects.toThrow('有效的分支回执');
    expect(c.selectedId.value).toBe('character');
    const retry = c.branch(input,'修改'); finish(Response.json({ok:true,agent_id:'a'}));
    await expect(retry).rejects.toThrow('只会重新读取');
    expect(c.selectedId.value).toBe('character');
    expect(await c.branch(input,'修改')).toBe(true);
    expect(bodies).toHaveLength(2); expect(bodies[0].request_id).toBe(bodies[1].request_id);
    expect(c.selectedId.value).toBe('a');
  });
  it('does not steal focus after an immediate A → B → A switch', async () => {
    const {c,host} = fixture(); await c.connect(); await flush();
    const original = host.fetch; let finish!: (value:Response)=>void;
    host.fetch = (url,init) => url.includes('/branches?') ? new Promise(resolve=>{finish=resolve;}) : original(url,init);
    const pending=c.branch({id:'event:7',role:'user',speaker:'我',time:'',text:'原文'},'改文');
    c.selectedId.value='a'; c.selectedId.value='character';
    finish(Response.json({ok:true,agent_id:'a'})); expect(await pending).toBe(false);
    expect(c.selectedId.value).toBe('character');
  });
});
const imageMetadata = { ok: true, name: "preview.png", size: imageBytes.length, mime_type: "image/png", item_type: "attachment" };
const resource = (id: string): ResourceView => ({ id, name: id, kind: "image", content: "", description: "", path: id });
async function imageResponse() {
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", imageBytes))].map(x => x.toString(16).padStart(2, "0")).join("");
  return new Response(imageBytes, { headers: { "Content-Type": "image/png", "X-Akane-Artifact-Instance": identity.instanceId,
    "X-Akane-Artifact-Size": String(imageBytes.length), "X-Akane-Artifact-Mime": "image/png", "X-Akane-Artifact-Sha256": hash } });
}
async function resourceFixture() {
  const f = fixture(); await f.c.connect(); await flush();
  f.c.state.resources.character = [resource("img_a"), resource("img_b")];
  let serial = 0;
  const create = vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:verified-${++serial}`);
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  cleanups.unshift(() => { create.mockRestore(); revoke.mockRestore(); });
  const original = f.host.fetch;
  f.host.fetch = async (url, init) => new URL(url).pathname.includes("/resources/")
    ? url.includes("/content?") ? imageResponse() : new Response(JSON.stringify(imageMetadata)) : original(url, init);
  return { ...f, create, revoke, a: f.c.resources.value[0], b: f.c.resources.value[1] };
}

describe("workbench verified preview lifecycle", () => {
  it('shares verified bytes across visible thumbnail and modal, and clears all leases on scope switch', async () => {
    const {c,create,revoke,a} = await resourceFixture();
    const thumb=c.acquireThumbnail('img_a'); await thumb.ready;
    await c.openResource('img_a'); expect(create).toHaveBeenCalledOnce(); expect(a.url).toBe(thumb.state.url);
    c.releasePreviews(); expect(thumb.state.status).toBe('ready'); expect(revoke).not.toHaveBeenCalled();
    await c.openResource('img_a'); expect(create).toHaveBeenCalledOnce();
    c.selectedId.value='a'; expect(thumb.state.status).toBe('released'); expect(revoke).toHaveBeenCalledOnce();
  });
  it('resolves opaque code-kind handles proactively and exposes the name before opening', async () => {
    const {c,host,a} = await resourceFixture(); a.kind='code';
    const spy=vi.spyOn(host,'fetch'); const thumb=c.acquireThumbnail(a.id); await thumb.ready;
    expect(thumb.state.status).toBe('ready'); expect(a.name).toBe('preview.png'); expect(a.kind).toBe('image');
    expect(a.loaded).not.toBe(true); expect(a.url).toBeUndefined();
    await c.openResource(a.id); expect(a.url).toBe(thumb.state.url); expect(spy).toHaveBeenCalledTimes(2); spy.mockRestore();
  });
  it('hydrates ordinary file metadata without image bytes and reuses its real text on open', async () => {
    const {c,host,a,create}=await resourceFixture(); a.kind='code';
    host.fetch=vi.fn(async()=>new Response(JSON.stringify({name:'notes.md',mime_type:'text/markdown',size:12,text:'# Real notes',item_type:'generated'})));
    const thumb=c.acquireThumbnail(a.id); await thumb.ready;
    expect(a).toMatchObject({name:'notes.md',kind:'markdown'}); expect(a.loaded).not.toBe(true); expect(a.content).toBe('');
    expect(create).not.toHaveBeenCalled(); await c.openResource(a.id);
    expect(a).toMatchObject({loaded:true,content:'# Real notes'}); expect(host.fetch).toHaveBeenCalledOnce();
  });
  it('does not fetch diff or missing resources through the attachment metadata path', async () => {
    const {c,host,a}=await resourceFixture(); a.kind='diff'; const spy=vi.spyOn(host,'fetch');
    expect(c.acquireThumbnail(a.id).state.error).toBe('preview_resource_unavailable');
    expect(c.acquireThumbnail('missing').state.error).toBe('preview_resource_unavailable'); expect(spy).not.toHaveBeenCalled(); spy.mockRestore();
  });
  it('does not apply stale metadata to the same opaque handle after switching away and back', async () => {
    const {c,host,a}=await resourceFixture(); a.kind='code'; const original=host.fetch;
    let finish!: (value:Response)=>void;
    host.fetch=(url,init)=>url.includes('/resources/img_a?') ? new Promise(resolve=>{finish=resolve;}) : original(url,init);
    const old=c.acquireThumbnail(a.id); await flush();
    c.selectedId.value='a'; await flush(); c.selectedId.value='character'; await flush();
    const next={...resource('img_a'),kind:'code' as const}; c.state.resources.character=[next];
    finish(new Response(JSON.stringify({...imageMetadata,name:'stale.png'}))); await old.ready; await flush();
    expect(c.resources.value[0].name).toBe('img_a'); expect(c.resources.value[0].kind).toBe('code');
    expect(old.state.status).toBe('released');
  });
  it('preserves same-identity thumbnail leases on reconnect but revokes them for a new host identity', async () => {
    const {c,host,create,revoke} = await resourceFixture();
    const thumb=c.acquireThumbnail('img_a'); await thumb.ready;
    await c.connect(); await flush(); expect(thumb.state.status).toBe('ready'); expect(revoke).not.toHaveBeenCalled();
    host.load=async()=>({...identity,instanceId:'replacement'});
    await c.connect(); await flush(); expect(thumb.state.status).toBe('released'); expect(revoke).toHaveBeenCalledOnce(); expect(create).toHaveBeenCalledOnce();
  });
  it('verifies hashes for thumbnail reads and retries explicitly without publishing an invalid URL', async () => {
    const {c,host,create} = await resourceFixture(); const original=host.fetch;
    host.fetch=async(url,init)=>{ const response=await original(url,init); if(url.includes('/content?')) response.headers.set('X-Akane-Artifact-Sha256','0'.repeat(64)); return response; };
    const thumb=c.acquireThumbnail('img_a'); await thumb.ready;
    expect(thumb.state.error).toBe('preview_integrity_mismatch'); expect(create).not.toHaveBeenCalled();
    host.fetch=original; const again=c.acquireThumbnail('img_a'); await again.ready;
    expect(again.state.error).toBe('preview_integrity_mismatch'); expect(create).not.toHaveBeenCalled();
    const retry=c.acquireThumbnail('img_a',true); await retry.ready;
    expect(thumb.state.status).toBe('ready'); expect(create).toHaveBeenCalledOnce();
  });
  it('disposal aborts thumbnail streaming and never publishes a late URL', async () => {
    const {c,host,create} = await resourceFixture(); const original=host.fetch;
    const valid=await imageResponse(); let cancelled=0;
    host.fetch=async(url,init)=>url.includes('/content?') ? new Response(new ReadableStream({cancel(){cancelled++;}}),{headers:valid.headers}) : original(url,init);
    const thumb=c.acquireThumbnail('img_a'); await flush(); c.dispose(); await thumb.ready; await flush();
    expect(cancelled).toBe(1); expect(create).not.toHaveBeenCalled(); expect(thumb.state.status).toBe('released');
  });
  it("shares duplicate pending reads and revokes verified URLs on close and re-entry", async () => {
    const { c, host, create, revoke, a } = await resourceFixture(); const original = host.fetch;
    let finish: (response: Response) => void = () => {}, calls = 0;
    host.fetch = (url, init) => url.includes("/resources/img_a?") ? (++calls, new Promise(resolve => { finish = resolve; })) : original(url, init);
    const first = c.openResource("img_a"); await c.openResource("img_a");
    expect(calls).toBe(1);
    finish(new Response(JSON.stringify(imageMetadata))); await first;
    expect(a).toMatchObject({ loaded: true, url: "blob:verified-1" });
    c.releasePreviews(); expect(revoke).toHaveBeenCalledWith("blob:verified-1");
    expect(a.url).toBeUndefined(); expect(a.loaded).toBe(false);
    host.fetch = original; await c.openResource("img_a");
    expect(create).toHaveBeenCalledTimes(2); expect(a).toMatchObject({ loaded: true, url: "blob:verified-2" });
  });

  it("keeps real integrity failures visible and can retry without a stale error", async () => {
    const { c, host, create, a } = await resourceFixture(); const original = host.fetch;
    host.fetch = async (url, init) => {
      const response = await original(url, init);
      if (url.includes("/content?")) response.headers.set("X-Akane-Artifact-Instance", "foreign");
      return response;
    };
    await c.openResource("img_a"); expect(a.error).toContain("preview_instance_mismatch");
    expect(create).not.toHaveBeenCalled(); expect(a.url).toBeUndefined();
    host.fetch = original; await c.openResource("img_a");
    expect(a.loaded).toBe(true); expect(a.error).toBeUndefined(); expect(create).toHaveBeenCalledOnce();
  });

  it("resource switching aborts old metadata reads and cannot launch their content request", async () => {
    const { c, host, create, a, b } = await resourceFixture(); const original = host.fetch;
    let finish: (response: Response) => void = () => {}, signal: AbortSignal | undefined;
    const content: string[] = [];
    host.fetch = (url, init) => {
      if (url.includes("/resources/img_a?")) { signal = init?.signal ?? undefined; return new Promise(resolve => { finish = resolve; }); }
      if (url.includes("/content?")) content.push(url);
      return original(url, init);
    };
    const stale = c.openResource("img_a"); await c.openResource("img_b");
    expect(signal?.aborted).toBe(true);
    finish(new Response(JSON.stringify(imageMetadata))); await stale;
    expect(create).toHaveBeenCalledOnce(); expect(b.loaded).toBe(true);
    expect(a.loaded).not.toBe(true); expect(a.error).toBeUndefined();
    expect(content).toHaveLength(1); expect(content[0]).toContain("img_b/content");
  });

  it("a late rejected read cannot overwrite a successful reopen of the same object", async () => {
    const { c, host, a, create } = await resourceFixture(); const original = host.fetch;
    let fail: (reason: Error) => void = () => {};
    host.fetch = (url, init) => url.includes("/resources/img_a?") ? new Promise((_resolve, reject) => { fail = reject; }) : original(url, init);
    const stale = c.openResource("img_a"); c.releasePreviews(); host.fetch = original;
    await c.openResource("img_a"); fail(Error("old_scope_failed")); await stale;
    expect(a.loaded).toBe(true); expect(a.error).toBeUndefined(); expect(create).toHaveBeenCalledOnce();
  });

  it("closing cancels a stalled producer, creates no URL, and does not publish an abort error", async () => {
    const { c, host, create, a } = await resourceFixture(); const original = host.fetch;
    const valid = await imageResponse(); let cancelled = 0;
    host.fetch = async (url, init) => url.includes("/content?") ? new Response(new ReadableStream({ cancel() { cancelled++; } }), { headers: valid.headers }) : original(url, init);
    const pending = c.openResource("img_a"); await flush(); c.releasePreviews(); await pending;
    expect(cancelled).toBe(1); expect(create).not.toHaveBeenCalled(); expect(a.error).toBeUndefined();
    expect(a.loaded).not.toBe(true);
  });

  it("session switching invalidates the old read even when the host ignores abort", async () => {
    const { c, host, create, a } = await resourceFixture(); const original = host.fetch;
    let finish: (response: Response) => void = () => {}, signal: AbortSignal | undefined;
    host.fetch = (url, init) => {
      if (url.includes("/resources/img_a?")) { signal = init?.signal ?? undefined; return new Promise(resolve => { finish = resolve; }); }
      return original(url, init);
    };
    const pending = c.openResource("img_a"); c.selectedId.value = "a"; await flush();
    expect(signal?.aborted).toBe(true);
    finish(new Response(JSON.stringify(imageMetadata))); await pending;
    expect(a.error).toBeUndefined(); expect(create).not.toHaveBeenCalled();
  });

  it("identity changes and disposal reject old pending failures without touching new resources", async () => {
    const { c, host, create, a } = await resourceFixture(); const original = host.fetch;
    let fail: (reason: Error) => void = () => {}, signal: AbortSignal | undefined;
    host.fetch = (url, init) => {
      if (url.includes("/resources/img_a?")) { signal = init?.signal ?? undefined; return new Promise((_resolve, reject) => { fail = reject; }); }
      return original(url, init);
    };
    const pending = c.openResource("img_a"); host.load = async () => ({ ...identity, instanceId: "new-instance" });
    await c.validateConnection(); await flush();
    expect(signal?.aborted).toBe(true); expect(c.resources.value).toEqual([]);
    c.dispose(); fail(Error("old_identity_failed")); await pending;
    expect(a.error).toBeUndefined(); expect(create).not.toHaveBeenCalled();
  });
});

describe("workbench live view uses the original session port",()=>{
  it("loads real sessions and exposes no fabricated assistant reply on acceptance",async()=>{
    const {c,requests}=fixture();await c.connect();await flush();
    expect(c.selected.value?.speaker).toBe("塞西莉亚");await c.loadEarlier();expect(c.hasEarlier.value).toBe(false);
    c.selectedId.value="a";await flush();await c.send("检查项目");await flush();
    expect(requests.find(r=>r.path==="/messages")).toMatchObject({agent:"a",body:{message:"检查项目"}});
    expect(c.messages.value).toEqual([]);
    await c.stop();expect(requests.filter(r=>r.path==='/stop').at(-1)).toMatchObject({agent:"a",body:{run_id:"original-job",expected_execution_epoch:2,expected_revision:4}});
  });
  it("reuses an uncertain send id and does not duplicate an accepted run on retry",async()=>{
    const {c,requests,failSend}=fixture();await c.connect();await flush();failSend();
    await expect(c.send("继续")).rejects.toThrow("connection_lost");await c.send("继续");
    const sent=requests.filter(r=>r.path==="/messages");expect(sent[0].body.request_id).toBe(sent[1].body.request_id);
  });
  it("keeps expanded text and truthful process state across polling",async()=>{
    const {c,observations,bodyReads}=fixture();
    observations[""]=[e(1,"tool_start",{tool_type:"run_command",call_ref:"t"}),e(2,"tool_result",{tool_type:"run_command",call_ref:"t",status:"succeeded",execution:{run_id:"exec",status:"running"}}),{...e(3,"final",{text:"简略"}),content_length:2000}];
    await c.connect();await flush();
    await c.expandMessage(c.messages.value.at(-1)!);await c.processOutput(c.messages.value[0].tools![0]);
    await vi.advanceTimersByTimeAsync(1201);await flush();
    expect(c.messages.value.at(-1)?.text).toBe("完整正文".repeat(500));expect(bodyReads()).toBe(1);
    expect(c.messages.value[0].tools![0]).toMatchObject({status:"running",processStatus:"completed",processOutput:"新输出"});
  });
  it("expands history continuously without dropping the newer half",async()=>{
    const {c,observations}=fixture();observations[""]=Array.from({length:220},(_,i)=>e(i+1,"input",{text:`消息${i+1}`}));
    await c.connect();await flush();expect(c.messages.value).toHaveLength(100);expect(c.messages.value[0].text).toBe("消息121");
    await c.loadEarlier();expect(c.messages.value[0].text).toBe("消息21");expect(c.messages.value).toHaveLength(200);
    expect(c.messages.value.at(-1)?.text).toBe('消息220');
    c.latest();expect(c.messages.value.at(-1)?.text).toBe("消息220");
  });
  it("keeps text updates moving while the status endpoint is still pending", async () => {
    const {c,host,observations,requests}=fixture(); const original=host.fetch;
    let finish:(value:Response)=>void=()=>{};
    host.fetch=(url,init)=>url.includes('/state') ? new Promise(resolve=>{finish=resolve;}) : original(url,init);
    observations['']=[e(1,'model_start',{request_id:'slow-state',model:'test-model'})];
    await c.connect();await flush();
    observations[''].push(e(2,'model_delta',{request_id:'slow-state',kind:'text',text:'Still streaming'}));
    await vi.advanceTimersByTimeAsync(170);await flush();
    expect(c.messages.value[0].text).toBe('Still streaming');
    expect(requests.filter(r=>r.path==='/events').length).toBeGreaterThan(1);
    const stable=c.messages.value[0];
    await vi.advanceTimersByTimeAsync(170);await flush();
    expect(c.messages.value[0]).toBe(stable);
    finish(new Response(JSON.stringify({status:'running'})));await flush();
  });
  it("merges a prepended page with events that arrived while it was loading", async () => {
    const {c,host,observations}=fixture();const original=host.fetch;
    observations['']=Array.from({length:220},(_,i)=>e(i+1,'input',{text:`row${i+1}`}));
    let finish:(value:Response)=>void=()=>{};
    host.fetch=(url,init)=>{
      const p=new URL(url);
      if(p.pathname.endsWith('/events') && p.searchParams.has('before')) return new Promise(resolve=>{finish=resolve;});
      if(p.pathname.endsWith('/events') && p.searchParams.has('latest'))
        return Promise.resolve(new Response(JSON.stringify({events:observations[''].slice(-100),has_more:true})));
      return original(url,init);
    };
    await c.connect();await flush();
    const loading=c.loadEarlier();await flush();expect(c.loadingEarlier.value).toBe(true);
    observations[''].push(e(221,'input',{text:'arrived during history load'}));
    await vi.advanceTimersByTimeAsync(170);await flush();
    finish(new Response(JSON.stringify({events:observations[''].slice(20,120),has_more:true})));await loading;
    expect(c.messages.value[0].text).toBe('row21');
    expect(c.messages.value.at(-1)?.text).toBe('arrived during history load');
    expect(c.messages.value).toHaveLength(201);
  });
  it("holds the oldest visible message while new messages arrive",async()=>{
    const {c,observations}=fixture();observations['']=Array.from({length:120},(_,i)=>e(i+1,'input',{text:`row${i+1}`}));
    await c.connect();await flush();c.holdReadingPosition();
    observations[''].push(e(121,'input',{text:'new bottom'}));await vi.advanceTimersByTimeAsync(170);await flush();
    expect(c.messages.value[0].text).toBe('row21');expect(c.messages.value).toHaveLength(101);
    c.latest();expect(c.messages.value[0].text).toBe('row22');expect(c.messages.value).toHaveLength(100);
  });
  it("can retry a failed history read without treating it as the end of history",async()=>{
    const {c,host}=fixture();const original=host.fetch;let fail=true;
    host.fetch=(url,init)=>url.includes('/history') && fail ? Promise.reject(Error('history_temporarily_unavailable')) : original(url,init);
    await c.connect();await flush();await c.loadEarlier();
    expect(c.historyError.value).toContain('history_temporarily_unavailable');
    expect(c.hasEarlier.value).toBe(true);expect(c.loadingEarlier.value).toBe(false);
    fail=false;await c.loadEarlier();expect(c.historyError.value).toBe('');expect(c.hasEarlier.value).toBe(false);
  });
  it("rejects a late session list from a previous connection",async()=>{
    const {c,host}=fixture();const original=host.fetch;let finish:(value:Response)=>void=()=>{};let pending=true;
    host.fetch=(url,init)=>{
      if(pending && url.includes("/sessions")){pending=false;return new Promise(resolve=>{finish=resolve;});}
      return original(url,init);
    };
    const first=c.connect();await flush();await c.connect();await flush();
    finish(new Response(JSON.stringify({character:{name:"过时的角色"},sessions:[],next_cursor:0})));
    await first;expect(c.selected.value?.speaker).toBe("塞西莉亚");
  });
  it("keeps imported files with the original selection when the picker returns late",async()=>{
    const {c,host}=fixture();await c.connect();await flush();let finish:(value:any)=>void=()=>{};
    host.choose=()=>new Promise(resolve=>{finish=resolve;});const choosing=c.choose();
    c.selectedId.value="a";await flush();finish({items:[{attachment_id:"file-id",origin_name:"note.md"}]});await choosing;
    expect(c.attachmentNames.character).toEqual(["note.md"]);expect(c.attachmentNames.a).toBeUndefined();
  });
  it("validates focus without hiding the connected view or discarding messages",async()=>{
    const {c,host,observations}=fixture(); observations['']=[e(1,'input',{text:'keep me'})];
    await c.connect();await flush();
    let finish:(value:HostState)=>void=()=>{}; host.load=()=>new Promise(resolve=>{finish=resolve;});
    const pending=c.validateConnection();await flush();
    expect(c.connected.value).toBe(true);expect(c.connecting.value).toBe(false);
    expect(c.messages.value[0].text).toBe('keep me');
    finish({...identity});await pending;expect(c.connected.value).toBe(true);
  });
  it("refreshes background statuses while preserving current event details",async()=>{
    const {c,host}=fixture();const original=host.fetch;let finished=false;
    host.fetch=async(url,init)=>{
      if (finished && url.includes('/workbench/sessions')) return new Response(JSON.stringify({ok:true,
        character:{name:'塞西莉亚',status:'running'},sessions:[{agent_id:'a',label:'开发伙伴',archived:false,status:'succeeded',job_id:'done'}],next_cursor:0}));
      return original(url,init);
    };
    await c.connect();await flush();finished=true;
    await vi.advanceTimersByTimeAsync(2600);await flush();
    expect(c.state.sessions.find(s=>s.id==='a')).toMatchObject({status:'completed',runId:'done'});
    expect(c.selected.value?.status).toBe('running');
  });
  it("removes only the chosen attachment and submits projects to the captured target",async()=>{
    const {c,host,requests}=fixture();await c.connect();await flush();
    host.choose=async()=>({items:[{attachment_id:'one',origin_name:'one.txt'},{attachment_id:'two',origin_name:'two.txt'}]});
    await c.choose();c.removeAttachment(0);await c.send('with second');
    expect(c.attachmentNames.character).toEqual([]);
    expect(requests.find(r=>r.path==='/messages')?.body.attachment_ids).toEqual(['two']);
    await c.selectProject('a',{project_id:'proj-real'});
    expect(requests.find(r=>r.path==='/projects' && r.body)).toMatchObject({path:'/projects',agent:'a',body:{action:'select',project_id:'proj-real'}});
  });
  it("does not reload exhausted history after switching and keeps original authors and attachments",async()=>{
    const {c,host}=fixture();const original=host.fetch;let finish:(value:Response)=>void=()=>{};let historyReads=0;
    host.fetch=(url,init)=>{
      if (url.includes("/history")) { historyReads++;return new Promise(resolve=>{finish=resolve;}); }
      return original(url,init);
    };
    await c.connect();await flush();
    const first=c.loadEarlier();await flush();await c.loadEarlier();
    finish(new Response(JSON.stringify({messages:[{seq_no:7,role:"user",content:"旧消息",timestamp:1,
      memory_metadata:{actor_display_name:"原发言者"},attachments:[{handle:"file_old",title:"note.md"}]}],has_more:false,next_before_seq:null})));
    await first;
    expect(c.messages.value[0]).toMatchObject({role:"user",speaker:"原发言者",resources:["file_old"]});
    c.selectedId.value="a";await flush();c.selectedId.value="character";await flush();await c.loadEarlier();
    expect(c.hasEarlier.value).toBe(false);
    expect(historyReads).toBe(1);
    expect(c.resources.value.find(r=>r.id==="file_old")?.name).toBe("note.md");
    expect(c.messages.value.filter(m=>m.id==="history:7")).toHaveLength(1);
  });
  it("loads scoped session skills lazily, isolates them per session, and preserves newly added skills during slow send", async () => {
    const { c, host } = fixture();
    const original = host.fetch;
    let finishSend!: (value: Response) => void;
    let sentBody: Record<string, unknown> | undefined;
    host.fetch = (url, init) => {
      if (url.includes("/skills?")) {
        const parsed = new URL(url);
        const agent = parsed.searchParams.get("agent_id") || "";
        if (agent === "a") {
          return Promise.resolve(new Response(JSON.stringify({
            ok: true,
            status: "ready",
            skills: [{ name: "coding-project", description: "开发项目", source: "bundled", revision: "r1" }],
          })));
        }
        return Promise.resolve(new Response(JSON.stringify({
          ok: true,
          status: "ready",
          skills: [{ name: "subagent-delegation", description: "委派" }, { name: "agent-room", description: "群聊" }],
        })));
      }
      if (url.includes("/messages?")) {
        sentBody = JSON.parse(String(init?.body || "{}"));
        return new Promise((resolve) => { finishSend = resolve; });
      }
      return original(url, init);
    };
    await c.connect(); await flush();
    await c.loadSkills();
    expect(c.sessionSkills.character.map((s) => s.name)).toEqual(["subagent-delegation", "agent-room"]);
    c.addSkill("subagent-delegation");
    c.addSkill("agent-room");
    const pending = c.send("一起复核这份计划");
    await flush();
    // Add another skill while the first send is still in flight; it must not be cleared on acceptance.
    c.addSkill("coding-project");
    finishSend(new Response(JSON.stringify({ ok: true, run_id: "r-skill" })));
    expect(await pending).toBe(false);
    expect(c.selectedSkills.character).toEqual(["coding-project"]);
    expect(sentBody?.requested_skills).toEqual(["subagent-delegation", "agent-room"]);
    expect(sentBody?.message).toBe("一起复核这份计划");
    c.selectedId.value = "a"; await flush();
    await c.loadSkills();
    expect(c.sessionSkills.a.map((s) => s.name)).toEqual(["coding-project"]);
    expect(c.selectedSkills.a).toBeUndefined();
  });
  it("keeps skill fetch errors scoped to the picker without setting global workbench error", async () => {
    const { c, host } = fixture();
    const original = host.fetch;
    host.fetch = (url, init) => {
      if (url.includes("/skills?")) return Promise.resolve(new Response(JSON.stringify({ ok: false, detail: "not_found" }), { status: 404 }));
      return original(url, init);
    };
    await c.connect(); await flush();
    await c.loadSkills();
    expect(c.skillsError.character).toBeTruthy();
    expect(c.error.value).toBe("");
  });
  it("silently refreshes cached skills in the background without flashing loading state", async () => {
    const { c, host } = fixture();
    const original = host.fetch;
    let round = 0;
    host.fetch = (url, init) => {
      if (url.includes("/skills?")) {
        round += 1;
        const skills = round === 1
          ? [{ name: "draw-cecilia", description: "绘制塞西莉亚" }]
          : [
              { name: "draw-cecilia", description: "绘制塞西莉亚" },
              { name: "fresh-skill", description: "刚刚发布的新技能" },
            ];
        return Promise.resolve(new Response(JSON.stringify({ ok: true, status: "ready", skills })));
      }
      return original(url, init);
    };
    await c.connect(); await flush();
    await c.loadSkills();
    expect(c.sessionSkills.character.map((s) => s.name)).toEqual(["draw-cecilia"]);
    const second = c.loadSkills();
    expect(c.skillsLoading.character).toBe(false);
    await second;
    expect(c.sessionSkills.character.map((s) => s.name)).toEqual(["draw-cecilia", "fresh-skill"]);
  });
  it("sends requested_memories payload only when selected and preserves newly added memory during slow sends", async () => {
    const { c, host } = fixture();
    let sentBody: Record<string, any> | undefined;
    let finishSend!: (res: Response) => void;
    const original = host.fetch;
    host.fetch = (url, init) => {
      if (url.includes("/messages") && init?.method === "POST") {
        sentBody = JSON.parse(String(init.body || "{}"));
        return new Promise((resolve) => {
          finishSend = resolve;
        });
      }
      return original(url, init);
    };
    await c.connect();
    await flush();
    c.addMemory({ memory_id: "ep-1", conversation: "current", title: "深夜台灯", period_label: "2026-11-20" });
    const pending = c.send("那晚你还记得吗");
    await flush();
    c.addMemory({ memory_id: "ep-2", conversation: "group:200", title: "群里夜聊" });
    finishSend(new Response(JSON.stringify({ ok: true, run_id: "r-mem" })));
    expect(await pending).toBe(false);
    expect(sentBody?.requested_memories).toEqual([{ memory_id: "ep-1", conversation: "current" }]);
    expect(c.selectedMemories.character?.map((m) => m.memory_id)).toEqual(["ep-2"]);
  });
  it("backs off polling while hidden, wakes immediately on visibilitychange, and keeps stable references when idle", async () => {
    vi.useFakeTimers();
    const listeners = new Map<string, Set<() => void>>();
    const mockDoc = {
      hidden: false,
      addEventListener(type: string, fn: () => void) {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)!.add(fn);
      },
      removeEventListener(type: string, fn: () => void) {
        listeners.get(type)?.delete(fn);
      },
    };
    vi.stubGlobal("document", mockDoc);
    try {
      const { c, host, requests } = fixture();
      const original = host.fetch;
      host.fetch = (url, init) => {
        if (String(url).includes("/state?")) {
          return Promise.resolve(
            new Response(JSON.stringify({ status: "idle", job_id: "", execution_epoch: 1, state_revision: 1, recovery: {} }), {
              status: 200,
              headers: { "Content-Type": "application/json" },
            }),
          );
        }
        return original(url, init);
      };
      await c.connect();
      await flush();
      const initialSessionsRef = c.state.sessions;
      const initialResourcesRef = c.state.resources.character;
      const beforeHiddenEvents = requests.filter((r) => r.path === "/events").length;
      const beforeHiddenSessions = requests.filter((r) => r.path === "/sessions").length;

      // Hide window: advance 6s -> idle /events backs off to 15s (at most 1 in-flight/scheduled tick) and /sessions skips.
      mockDoc.hidden = true;
      await vi.advanceTimersByTimeAsync(6000);
      await flush();
      const hiddenSessionsDelta = requests.filter((r) => r.path === "/sessions").length - beforeHiddenSessions;
      const hiddenEventsDelta = requests.filter((r) => r.path === "/events").length - beforeHiddenEvents;
      expect(hiddenSessionsDelta).toBe(0);
      expect(hiddenEventsDelta).toBeLessThanOrEqual(1);
      expect(c.state.sessions).toBe(initialSessionsRef);
      expect(c.state.resources.character).toBe(initialResourcesRef);

      // Restore visibility -> immediately polls /events and /sessions without waiting 15s.
      const beforeWakeEvents = requests.filter((r) => r.path === "/events").length;
      const beforeWakeSessions = requests.filter((r) => r.path === "/sessions").length;
      mockDoc.hidden = false;
      for (const fn of listeners.get("visibilitychange") ?? []) fn();
      await flush();
      expect(requests.filter((r) => r.path === "/events").length).toBeGreaterThan(beforeWakeEvents);
      expect(requests.filter((r) => r.path === "/sessions").length).toBeGreaterThan(beforeWakeSessions);
      c.dispose();
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });
  it("propagates in-place final and run_end mutations that arrive after model_end completes", async () => {
    const { c, host, observations } = fixture();
    let runState = "running";
    const original = host.fetch;
    host.fetch = (url, init) => {
      if (String(url).includes("/state?")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              status: runState,
              job_id: runState === "running" ? "run" : "",
              execution_epoch: 1,
              state_revision: 1,
              recovery: {},
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return original(url, init);
    };
    observations[""] = [
      { ...e(1, "run_start", { model: "m1" }), at: 10 },
      { ...e(2, "model_start", { request_id: "req1", model: "m1" }), at: 11 },
      { ...e(3, "model_delta", { request_id: "req1", kind: "text", text: "最终回复内容" }), at: 12 },
      { ...e(4, "model_end", { request_id: "req1", status: "completed", usage: { input_tokens: 10, output_tokens: 5 } }), at: 13 },
    ];
    await c.connect();
    await flush();
    // Let the typewriter finish so phase is 'completed' and streamText is cleared before final arrives.
    await vi.advanceTimersByTimeAsync(1500);
    await flush();
    const msgBeforeFinal = c.messages.value.find((m) => m.id === "model:req1");
    expect(msgBeforeFinal?.phase).toBe("completed");
    expect(msgBeforeFinal?.streamText).toBeUndefined();
    expect(msgBeforeFinal?.isFinal).toBeFalsy();

    // Next poll delivers final + run_end + file_ready, mutating the same projected raw object in place.
    runState = "idle";
    observations[""].push(
      { ...e(5, "final", { text: "最终回复内容", status: "completed", artifacts: [{ handle: "gen_1", name: "out.txt" }] }), at: 15 },
      { ...e(6, "run_end", { status: "completed" }), at: 16 },
    );
    await vi.advanceTimersByTimeAsync(1500);
    await flush();

    const msgAfterFinal = c.messages.value.find((m) => m.id === "model:req1");
    expect(msgAfterFinal).toBe(msgBeforeFinal);
    expect(msgAfterFinal?.isFinal).toBe(true);
    expect(msgAfterFinal?.turnStatus).toBe("completed");
    expect(msgAfterFinal?.runEndedAt).toBe(16);
    expect(msgAfterFinal?.resources).toEqual(["gen_1"]);

    expect(c.selected.value).toBeDefined();
    const groups = conversationGroups(c.messages.value, c.selected.value!);
    expect(groups).toHaveLength(1);
    expect(groups[0].ended).toBe(true);
    expect(groups[0].final).toHaveLength(1);
    expect(groups[0].final[0].text).toBe("最终回复内容");
  });
});
