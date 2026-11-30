import { afterEach, describe, expect, it, vi } from 'vitest';
import { createCollaborationState } from './collaboration-state';
import type { WorkbenchApi } from '../transport/api';
import { questionNeedsAttention, type GoalView, type QuestionView } from './models';
const goal = (revision = 1): GoalView => ({goal_id:'g',revision,objective:'目标',status:'active',completion_criteria:'验收',progress:'',next_step:'',blocker:'',checklist:null});
const question: QuestionView = {question_id:'q',revision:1,status:'pending',prompt:'请选择',kind:'single',options:[{option_id:'a',label:'方案A'}],allow_custom:true};
const flush = async () => { for(let n=0;n<25;n++) await Promise.resolve(); };
const cleanups: (() => void)[] = [];
afterEach(() => { cleanups.splice(0).forEach(clean => clean()); vi.useRealTimers(); });
function fixture() {
  vi.useFakeTimers();
  const state = createCollaborationState(), calls: any[] = [];
  const request = vi.fn(async (path:string, agent:string, body?:any, _query: Record<string, unknown> = {}): Promise<any> => {
    calls.push({path,agent,body});
    if(body) return {ok:true,status:'accepted'};
    return path === '/goal' ? {ok:true,goal:goal(),execution:{available:true,armed:false,status:'paused'}} : {ok:true,questions:[question]};
  });
  const api = {request,url: (_p:string,agent:string) => `scope:${agent}`} as unknown as WorkbenchApi;
  cleanups.push(() => state.clear());
  return {state,api,request,calls};
}
describe('server-owned collaboration projection', () => {
  it('loads every attention page rather than hiding older pending questions', async () => {
    const {state,api,request} = fixture();
    request.mockImplementation(async (path,_agent,_body,query = {}) => path === '/goal' ? {goal:goal()} :
      query.offset === 0 ? {questions:[question],next_offset:1} : {questions:[{...question,question_id:'older'}],next_offset:null});
    state.select(api,'a'); await flush();
    expect(state.questions.value.map(q => q.question_id)).toEqual(['q','older']);
  });
  it('retries a saved answer after reentry with its original identity and immutable content', async () => {
    const {state,api,calls} = fixture(); state.select(api,'a'); await flush();
    const saved: QuestionView = {...question, revision:2, status:'answered',answer:{answer_id:'saved-id',
      question_revision:1,selected:['a'],custom:'原答案',delivery_status:'unknown'}};
    expect(questionNeedsAttention(saved)).toBe(true);
    expect(questionNeedsAttention({...saved,answer:{...saved.answer!,delivery_status:'accepted'}})).toBe(false);
    await state.answer(saved,[],'不应该提交的改写');
    expect(calls.find(c=>c.body).body).toEqual({question_id:'q',expected_revision:1,
      selected:['a'],custom:'原答案',answer_id:'saved-id'});
  });
  it('loads exact DTO and clears on selection without treating pending as authorization', async () => {
    const {state,api,calls} = fixture(); state.select(api,'a'); await flush();
    expect(state.goal.value?.objective).toBe('目标'); expect(state.execution.value?.armed).toBe(false);
    expect(state.questions.value[0].status).toBe('pending'); expect(calls.filter(c => c.body)).toHaveLength(0);
    state.clear(); expect(state.goal.value).toBeNull(); expect(state.questions.value).toEqual([]);
  });
  it('ignores old success and error even when a transport ignores cancellation', async () => {
    const {state,api,request} = fixture(); let finish!: (value:any) => void;
    request.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    state.select(api,'old'); await flush(); state.select(api,'new'); await flush();
    finish({goal:{...goal(99),objective:'旧会话'}}); await flush();
    expect(state.goal.value?.objective).toBe('目标'); expect(state.error.value).toBe('');
  });
  it('preserves the editor CAS snapshot and exposes rejection without rewriting it to the newest revision', async () => {
    const {state,api,request,calls} = fixture(); state.select(api,'a'); await flush();
    request.mockImplementation(async (path,agent,body) => {
      calls.push({path,agent,body});
      if(body) throw Error('goal_revision_conflict');
      return path === '/goal' ? {goal:goal(2)} : {questions:[question]};
    });
    await expect(state.updateGoal('update',{objective:'我的编辑'},{goal_id:'g',expected_revision:1})).rejects.toThrow('goal_revision_conflict');
    expect(calls.find(c => c.body).body).toMatchObject({goal_id:'g',expected_revision:1,changes:{objective:'我的编辑'}});
    expect(state.goal.value?.revision).toBe(2); expect(state.error.value).toContain('goal_revision_conflict'); expect(state.busy.value).toBe(false);
  });
  it('reuses answer_id after an unknown response; a changed answer is a different intent', async () => {
    const {state,api,request,calls} = fixture(); state.select(api,'a'); await flush();
    let fail = true; const normal = request.getMockImplementation()!;
    request.mockImplementation(async (path,agent,body) => { if(body && fail) {fail=false;calls.push({path,agent,body});throw Error('network_unknown');} return normal(path,agent,body); });
    await expect(state.answer(question,['a'],'')).rejects.toThrow('network_unknown');
    await state.answer(question,['a'],'');
    const bodies = calls.filter(c => c.body).map(c => c.body);
    expect(bodies[0].answer_id).toBe(bodies[1].answer_id); expect(bodies[1]).toMatchObject({question_id:'q',expected_revision:1,selected:['a'],custom:''});
    await state.answer(question,[],'另一个答案');
    expect(calls.filter(c => c.body).at(-1).body.answer_id).not.toBe(bodies[0].answer_id);
  });
  it('does not repeat a pending mutation and does not update the new object after a late receipt', async () => {
    const {state,api,request,calls} = fixture(); state.select(api,'a'); await flush();
    let finish!: (value:any) => void; const normal = request.getMockImplementation()!;
    request.mockImplementation((path,agent,body) => body ? new Promise(resolve => {calls.push({path,agent,body});finish=resolve;}) : normal(path,agent,body));
    const pending = state.answer(question,['a'],''); await state.answer(question,['a'],'');
    expect(calls.filter(c => c.body)).toHaveLength(1); state.select(api,'b'); await flush();
    finish({ok:true}); await pending; expect(state.busy.value).toBe(false); expect(state.error.value).toBe('');
  });
  it('pauses collaboration polling while document is hidden and refreshes immediately when visible again', async () => {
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
    vi.stubGlobal('document', mockDoc);
    try {
      const { state, api, calls } = fixture();
      state.select(api, 'a');
      await flush();
      const afterInitial = calls.length;

      mockDoc.hidden = true;
      for (const fn of listeners.get('visibilitychange') ?? []) fn();
      await vi.advanceTimersByTimeAsync(15000);
      await flush();
      expect(calls.length).toBe(afterInitial);

      mockDoc.hidden = false;
      for (const fn of listeners.get('visibilitychange') ?? []) fn();
      await flush();
      expect(calls.length).toBeGreaterThan(afterInitial);
      state.clear();
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });
});
