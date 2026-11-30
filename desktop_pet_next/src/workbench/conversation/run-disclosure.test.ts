import { describe, expect, it } from 'vitest';
import type { MessageView, SessionView } from '../app/models';
import { conversationGroups, formatRunDuration, traceIsOpen } from './run-disclosure';
const session = { id: 's', kind: 'agent', status: 'idle' } as SessionView;
const msg = (id: string, extra: Partial<MessageView> = {}): MessageView => ({id, role: 'assistant', speaker: 'Agent', time: '', text: '', runId: 'r', ...extra});
const done = () => [msg('step', {turnStatus:'completed', tools:[{id:'t', name:'run_command', target:'test', status:'completed', input:{}, output:''}]}), msg('answer', {isFinal:true, text:'Final', turnStatus:'completed'})];
const open = (items = done(), overrides = {}, children = {}, selected = session) => { const group = conversationGroups(items,selected)[0]; return traceIsOpen(group,false,overrides,children); };
describe('execution trace presentation', () => {
  it('folds even a short completed execution and keeps only explicit final outside', () => {
    const [g] = conversationGroups(done(),session); expect(g.trace.map(m=>m.id)).toEqual(['step']); expect(g.final.map(m=>m.id)).toEqual(['answer']); expect(open()).toBe(false);
  });
  it('does not mistake model_end.completed or a last text for final/completion', () => {
    const items = [msg('step',{phase:'completed',text:'planning'})]; expect(open(items)).toBe(true); expect(conversationGroups(items,session)[0].final).toEqual([]);
  });
  it('never merges across a human interjection, event or completed final', () => {
    const items = [...done(), msg('human',{role:'user'}), msg('next'), msg('event',{role:'event'}), msg('later'), msg('other',{runId:'r2'})];
    const groups = conversationGroups(items,session); expect(groups.map(g=>g.items.map(m=>m.id))).toEqual([['step','answer'],['human'],['next'],['event'],['later'],['other']]);
  });
  it('keeps a running/recovering exact run open regardless of prior final, not another run', () => {
    for (const status of ['running','queued','paused','unknown','approval'] as const) expect(open(done(),{}, {},{...session,runId:'r',status})).toBe(true);
    expect(open(done(),{}, {},{...session,runId:'other',status:'running'})).toBe(false);
    expect(open(done(),{}, {},{...session,runId:'r',status:'completed',recovery:{stage:'waiting_service'}})).toBe(true);
  });
  it('automatic open closes on completion, explicit outer or child open persists across refreshed objects', () => {
    expect(open([msg('step',{phase:'thinking'})])).toBe(true); expect(open()).toBe(false);
    expect(open(done(),{step:true})).toBe(true); expect(open(done(),{}, {'tool:t':true})).toBe(true);
    expect(open(done(),{}, {'reasoning:step':true})).toBe(true); expect(open(done(),{step:false},{'tool:t':true})).toBe(false);
  });
  it('manual close wins over every running, failure, recovery and approval update', () => {
    expect(open([msg('step',{phase:'thinking'})],{step:false})).toBe(false);
    for (const status of ['failed','approval','stopped','unknown'] as const) {
      const items=done(); items[0].tools![0].status=status; expect(open(items,{step:false})).toBe(false);
    }
    expect(open([msg('step',{phase:'failed',turnStatus:'completed'})],{step:false})).toBe(false);
    for (const status of ['running','queued','paused','unknown','approval','failed','stopped'] as const)
      expect(open(done(),{step:false},{},{...session,runId:'r',status,recovery:{stage:'waiting_service'}})).toBe(false);
  });
  it('ended run is not held open by historical running or failed tool snapshots', () => {
    const items=done(); items[0].tools![0].processStatus='running'; expect(open(items)).toBe(false);
    items[0].tools![0].processStatus='failed'; expect(open(items)).toBe(false);
    items[0].tools![0].error='earlier failed attempt'; expect(open(items)).toBe(false);
    expect(conversationGroups(items,session)[0]).toMatchObject({active:false,attention:true,completed:true});
    expect(open(items,{step:true})).toBe(true);
  });
  it('authoritative current completion overrides stale model and tool states, never another run', () => {
    const items=[msg('step',{phase:'thinking',turnStatus:'running',tools:done()[0].tools})];
    items[0].tools![0].status='running';
    expect(open(items,{}, {},{...session,runId:'r',status:'completed'})).toBe(false);
    expect(conversationGroups(items,{...session,runId:'r',status:'completed'})[0].active).toBe(false);
    expect(open(items,{}, {},{...session,runId:'other',status:'completed'})).toBe(true);
    expect(open([msg('step',{isFinal:true,text:'delivered',turnStatus:'running'})])).toBe(true);
  });
  it('includes final reasoning in trace without duplicating its final body', () => {
    const items=done(); items[1].reasoning='reasoning'; const [g]=conversationGroups(items,session);
    expect(g.trace.map(m=>m.id)).toEqual(['step','answer']); expect(g.final.map(m=>m.id)).toEqual(['answer']);
  });
  it('folds failed/stopped terminal runs while retaining an expandable trace and explicit outcome', () => {
    for (const status of ['failed','stopped'] as const) {
      const items=[msg('step',{turnStatus:status,text:'partial output',phase:'failed'})];
      const [g]=conversationGroups(items,session);
      expect(g).toMatchObject({ended:true,active:false,outcome:status,attention:true});
      expect(g.trace).toHaveLength(1); expect(g.final).toHaveLength(0);
      expect(open(items)).toBe(false); expect(open(items,{step:true})).toBe(true);
    }
  });
  it('computes honest run start/end bounds and formats durations cleanly', () => {
    expect(formatRunDuration(0)).toBe('0s');
    expect(formatRunDuration(42.4)).toBe('42s');
    expect(formatRunDuration(120)).toBe('2m');
    expect(formatRunDuration(227)).toBe('3m 47s');
    expect(formatRunDuration(3660)).toBe('1h 1m');
    const ended = [
      msg('s1', { runStartedAt: 1000, runEndedAt: 1227, turnStatus: 'completed' }),
      msg('s2', { isFinal: true, text: 'ok', runStartedAt: 1000, runEndedAt: 1227, turnStatus: 'completed' }),
    ];
    expect(conversationGroups(ended, session)[0]).toMatchObject({ startedAt: 1000, endedAt: 1227, ended: true });
    const noEnd = [msg('s3', { startedAt: 1000, turnStatus: 'completed' })];
    expect(conversationGroups(noEnd, session)[0]).toMatchObject({ startedAt: undefined, endedAt: undefined, ended: true });
  });
});
