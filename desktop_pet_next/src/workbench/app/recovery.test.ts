import { effectScope, nextTick } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createLiveState } from './live-state';
import { applyRunSnapshot, exactRun, continueRequestId } from './recovery';
import type { SessionView } from './models';
import type { WorkbenchHost } from '../transport/api';

const cleanups: (() => void)[] = [];
afterEach(() => { cleanups.splice(0).forEach(f => f()); vi.useRealTimers(); });
const flush = async () => { for (let i=0;i<50;i++) await Promise.resolve(); await nextTick(); };
const json = (body: any) => new Response(JSON.stringify(body));
const deferred = <T>() => { let resolve!: (value:T)=>void, reject!: (e:Error)=>void; const promise = new Promise<T>((a,b)=>{resolve=a;reject=b;}); return {promise,resolve,reject}; };
function fixture() {
  vi.useFakeTimers();
  const snapshot: Record<string, any> = {ok:true,status:'failed',run_id:'original',execution_epoch:2,state_revision:8,
    recovery:{stage:'manual_required',actual_attempts:0,continuable:true,stoppable:true,last_failure:{kind:'service_cooldown'},reason:'service_cooldown'}};
  const calls: {path:string;agent:string;body:any}[] = [];
  const host: WorkbenchHost = {
    load:async()=>({backendUrl:'http://fixture',instanceId:'i',boundBotId:'bot',profileUserId:'owner',sessionId:'desktop',characterPackId:'c'}),
    settings:async()=>{},choose:async()=>({items:[]}),file:async()=>{ throw Error('unexpected file action'); },
    fetch:async(input,init)=>{
      const url = new URL(input), path = url.pathname.split('/workbench')[1], agent = url.searchParams.get('agent_id') || '';
      calls.push({path,agent,body:init?.body?JSON.parse(String(init.body)):null});
      if(path==='/state') return json(snapshot);
      if(path==='/sessions') return json({character:{name:'角色'},sessions:[{agent_id:'b',label:'B',archived:false,status:'idle'}],next_cursor:0});
      if(path==='/events') return json({events:[],has_more:false});
      if(path==='/goal') return json({ok:true,goal:null});
      if(path==='/questions') return json({ok:true,questions:[]});
      return json({ok:true,status:'accepted'});
    }
  };
  const scope=effectScope(), c=scope.run(()=>createLiveState(host))!;
  cleanups.push(()=>{c.dispose();scope.stop();});
  return {c,host,snapshot,calls};
}

describe('authoritative recovery snapshots and original-run controls',()=>{
  it('orders only numeric Agent epochs/revisions and clears recovery explicitly',()=>{
    const s = {runId:'r',executionEpoch:2,stateRevision:8,recovery:{stage:'waiting_service'}} as SessionView;
    expect(applyRunSnapshot(s,{run_id:'r',execution_epoch:1,state_revision:20,recovery:{}})).toBe(false);
    expect(applyRunSnapshot(s,{run_id:'r',execution_epoch:2,state_revision:7,recovery:{}})).toBe(false);
    expect(applyRunSnapshot(s,{run_id:'r',execution_epoch:2,state_revision:9,recovery:{}})).toBe(true);
    expect(s.recovery).toEqual({});
    expect(applyRunSnapshot(s,{run_id:'queue',execution_epoch:0,state_revision:'opaque-cas',recovery:{stage:'queued',actual_attempts:null}})).toBe(true);
    expect(exactRun(s)).toBe(true); expect(s.stateRevision).toBe('opaque-cas');
    expect(applyRunSnapshot(s,{run_id:'queue',execution_epoch:-1,state_revision:'opaque-older'})).toBe(false);
  });
  it('uses deterministic scope/run intent keys across re-entry and never replays new input',async()=>{
    expect(await continueRequestId('scope','intent')).toBe(await continueRequestId('scope','intent'));
    expect(await continueRequestId('scope','intent')).not.toBe(await continueRequestId('new-scope','intent'));
    const {c,calls}=fixture(); await c.connect();await flush();
    await c.continueRun();await c.continueRun();
    const controls=calls.filter(r=>r.path==='/continue');
    expect(controls).toHaveLength(2);
    expect(controls[0].body).toMatchObject({run_id:'original',expected_execution_epoch:2,expected_revision:8});
    expect(controls[0].body.request_id).toBe(controls[1].body.request_id);
    expect(calls.some(r=>r.path==='/messages')).toBe(false);
    expect(c.selected.value?.status).toBe('failed'); // accepted is not recovered
    expect(calls.filter(r=>r.path==='/state').length).toBeGreaterThanOrEqual(3);
  });
  it('coalesces duplicate controls, keeps uncertain key, and reports only the captured scope',async()=>{
    const {c,host,calls}=fixture();await c.connect();await flush();
    const original=host.fetch, pending=deferred<Response>(), entered=deferred<void>();
    host.fetch=(input,init)=>{ if(input.includes('/continue?')) {entered.resolve();return pending.promise;} return original(input,init); };
    const first=c.continueRun();await entered.promise;await flush();
    expect(c.selected.value?.controlBusy).toBe(true); expect(await c.continueRun()).toBe(false);
    c.selectedId.value='b';await flush(); pending.reject(Error('old_scope_failure'));await first;
    expect(c.selected.value?.controlError).toBeUndefined(); expect(c.error.value).not.toContain('old_scope_failure');
    c.selectedId.value='character';await flush(); host.fetch=original;
    await c.continueRun();expect(calls.filter(r=>r.path==='/continue')).toHaveLength(1);
  });
  it('rejects late pre-control snapshots, old epochs and late events while preserving cleared state',async()=>{
    const {c,host,snapshot}=fixture();const original=host.fetch, slow=deferred<Response>();let first=true;
    host.fetch=(input,init)=>input.includes('/state?')&&first?(first=false,slow.promise):original(input,init);
    await c.connect();await flush();
    // Re-entering starts a new scoped read; the host deliberately ignores AbortSignal.
    c.selectedId.value='b';await flush();c.selectedId.value='character';await flush();
    expect(c.selected.value?.stateRevision).toBe(8);
    slow.resolve(json({...snapshot,execution_epoch:1,state_revision:99,recovery:{stage:'waiting_service'}}));await flush();
    expect(c.selected.value?.recovery?.stage).toBe('manual_required');
    snapshot.state_revision=9;snapshot.recovery={};snapshot.maintenance={state:'needs_attention',history_preserved:true,committed:false};
    host.fetch=(input,init)=>input.includes('/events?')?Promise.resolve(json({events:[{sequence:999,type:'model_recovery',run_id:'original',at:1,data:{stage:'waiting_service'}}],has_more:false})):original(input,init);
    await vi.advanceTimersByTimeAsync(1400);await flush();
    expect(c.selected.value?.recovery).toEqual({}); expect(c.selected.value?.maintenance?.history_preserved).toBe(true);
    snapshot.execution_epoch=1;snapshot.state_revision=100;snapshot.recovery={stage:'waiting_service'};
    await vi.advanceTimersByTimeAsync(1400);await flush();expect(c.selected.value?.stateRevision).toBe(9);
  });
  it('passes opaque queue revision unchanged and does not infer waiting from cooldown',async()=>{
    const {c,snapshot,calls}=fixture();snapshot.execution_epoch=0;snapshot.state_revision='queue-revision';
    snapshot.recovery={stage:'queued',reason:'service_cooldown',actual_attempts:null,continuable:false,stoppable:true};
    await c.connect();await flush();expect(c.selected.value?.recovery?.stage).toBe('queued');
    await expect(c.continueRun()).rejects.toThrow('不可继续');await c.stop();
    expect(calls.find(r=>r.path==='/stop')?.body).toMatchObject({expected_execution_epoch:0,expected_revision:'queue-revision'});
  });
  it('retains safe failure on CAS conflict and refreshes without resubmission',async()=>{
    const {c,host,calls,snapshot}=fixture();await c.connect();await flush();const original=host.fetch;
    host.fetch=(input,init)=>{
      if(input.includes('/continue?')) { snapshot.state_revision=10;snapshot.recovery={stage:'waiting_service',stoppable:true,continuable:false};return Promise.resolve(new Response(JSON.stringify({detail:'revision_conflict'}),{status:409})); }
      return original(input,init);
    };
    expect(await c.continueRun()).toBe(false);expect(c.selected.value?.stateRevision).toBe(10);
    expect(c.selected.value?.controlError).toContain('revision_conflict');expect(c.selected.value?.recovery?.stage).toBe('waiting_service');
    expect(calls.filter(r=>r.path==='/messages')).toHaveLength(0);
  });
});
