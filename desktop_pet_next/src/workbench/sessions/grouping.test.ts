import { effectScope, nextTick, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SessionView } from '../app/models';
import SessionSidebar from './SessionSidebar.vue';
import { groupIsOpen, groupSessions, sessionProjectGroup, sessionSubtitle } from './grouping';

vi.mock('vue', async importOriginal => ({ ...await importOriginal<typeof import('vue')>(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanups: (() => void)[] = [];
afterEach(() => cleanups.splice(0).forEach(cleanup => cleanup()));
const session = (id: string, projectSummary?: SessionView['projectSummary']): SessionView => ({
  id, name: id, speaker: id, kind: id === 'character' ? 'character' : 'agent',
  archived: false, model: '', status: 'idle', projectSummary,
});
const bound = (project_id: string, name = '同名项目') => ({ available: true, bound: true, project_id, name, working_directory: 'C:\\shared' });

describe('real session project groups', () => {
  it('separates stable project IDs even with identical names/paths, preserving original identities/order', () => {
    const a = session('a', bound('p1')), b = session('b', bound('p2')), c = session('c', bound('p1'));
    const role = session('character');
    const grouped = groupSessions([a, role, b, c]);
    expect(grouped.characters).toEqual([role]);
    expect(grouped.groups.map(group => group.key)).toEqual(['project:p1', 'project:p2']);
    expect(grouped.groups[0].sessions).toEqual([a, c]);
    expect(grouped.groups[0].sessions[0]).toBe(a);
  });
  it('uses the real bound directory fallback, not the display name', () => {
    expect(sessionProjectGroup(session('a', {available:true, working_directory:'C:\\work'})).key).toBe('directory:C:\\work');
    expect(sessionProjectGroup(session('a', {available:true, bound:false, working_directory:'C:\\execution'})).key).toBe('unbound');
  });
  it('keeps missing or unavailable evidence distinct from confirmed unbound and retains failed bindings', () => {
    expect(sessionProjectGroup(session('missing')).name).toBe('项目待确认');
    expect(sessionProjectGroup(session('error', {available:false})).key).toBe('unknown');
    expect(sessionProjectGroup(session('clear', {available:true, bound:false})).key).toBe('unbound');
    expect(sessionProjectGroup(session('gone', {...bound('gone'), available:false})).key).toBe('project:gone');
  });
  it('uses the newest list binding instead of a previously selected snapshot', () => {
    const a = session('a', {...bound('next'), pending:true});
    a.project = bound('old');
    expect(sessionProjectGroup(a).key).toBe('project:next');
    expect(a.project.project_id).toBe('old');
  });
  it('never hides search matches behind collapsed groups', () => {
    expect(groupIsOpen('p', new Set(['p']), 'query')).toBe(true);
    expect(groupIsOpen('p', new Set(['p']), '')).toBe(false);
  });
  it('orders real projects ahead of unbound and unknown groups while preserving order within each tier', () => {
    const unknown = session('u1');
    const unbound = session('f1', { available: true, bound: false });
    const p2 = session('a2', bound('p2', '项目二'));
    const dir = session('d1', { available: true, working_directory: 'C:\\work' });
    const p1 = session('a1', bound('p1', '项目一'));
    const grouped = groupSessions([unknown, unbound, p2, dir, p1]);
    expect(grouped.groups.map(g => g.key)).toEqual(['project:p2', 'directory:C:\\work', 'project:p1', 'unbound', 'unknown']);
  });
});

describe('sidebar collapse state ownership', () => {
  function fixture() {
    const props = reactive({ sessions:[session('character'), session('a', bound('p1')), session('b', bound('p2'))], selectedId:'a', archived:false, query:'', scopeKey:'scope-a' });
    const events: string[] = [];
    const scope = effectScope();
    const vm = proxyRefs(scope.run(() => (SessionSidebar as any).setup(props, { emit: (name: string) => events.push(name), expose() {} })) as Record<string, any>);
    cleanups.push(() => scope.stop());
    return {props, vm, events};
  }
  it('expands a selected group and resets collapse state after identity changes', async () => {
    const {props, vm} = fixture();
    vm.toggleGroup('project:p2'); expect(vm.open('project:p2')).toBe(false);
    props.selectedId = 'b'; await nextTick(); expect(vm.open('project:p2')).toBe(true);
    vm.toggleGroup('project:p1'); props.scopeKey = 'scope-b'; await nextTick();
    expect(vm.open('project:p1')).toBe(true);
  });
  it('reveals search matches temporarily without destroying manual collapse choices', async () => {
    const {props, vm} = fixture();
    vm.toggleGroup('project:p2'); props.query = 'b'; await nextTick(); expect(vm.open('project:p2')).toBe(true);
    props.query = ''; await nextTick(); expect(vm.open('project:p2')).toBe(false);
  });
  it('expands the selected session when its project changes', async () => {
    const {props, vm} = fixture();
    vm.toggleGroup('project:p2'); props.sessions[1].projectSummary = bound('p2'); await nextTick();
    expect(vm.open('project:p2')).toBe(true);
  });
  it('collapses legacy unknown group by default unless selected or searched, and restores default on scope change', async () => {
    const props = reactive({
      sessions: [session('character'), session('a', bound('p1')), session('legacy')],
      selectedId: 'a',
      archived: false,
      query: '',
      scopeKey: 'scope-a',
    });
    const scope = effectScope();
    const vm = proxyRefs(scope.run(() => (SessionSidebar as any).setup(props, { emit() {}, expose() {} })) as Record<string, any>);
    cleanups.push(() => scope.stop());
    expect(vm.open('project:p1')).toBe(true);
    expect(vm.open('unknown')).toBe(false);
    props.query = 'legacy'; await nextTick(); expect(vm.open('unknown')).toBe(true);
    props.query = ''; await nextTick(); expect(vm.open('unknown')).toBe(false);
    props.selectedId = 'legacy'; await nextTick(); expect(vm.open('unknown')).toBe(true);
    props.selectedId = 'a'; props.scopeKey = 'scope-b'; await nextTick();
    expect(vm.open('unknown')).toBe(false);
  });
  it('requires explicit confirmation before emitting archive and resets confirmation when selection changes', async () => {
    const {props, vm, events} = fixture();
    expect(vm.confirmingArchive).toBe(false);
    vm.requestArchive();
    expect(vm.confirmingArchive).toBe(true);
    expect(events).toEqual([]);
    props.selectedId = 'b';
    await nextTick();
    expect(vm.confirmingArchive).toBe(false);
    vm.requestArchive();
    vm.confirmArchive();
    expect(vm.confirmingArchive).toBe(false);
    expect(events).toEqual(['archive']);
  });
});

describe('sidebar session subtitles', () => {
  const branch = { branch_id: 'branch_abc', source_agent_id: 'main', event_id: 'event:9',
    mode: 'fork_after', status: 'ready', created_at: new Date(2026, 11, 1, 13, 50).getTime() / 1000 };

  it('keeps same-name branches distinguishable at the same instant, even without their siblings', () => {
    const main = { ...session('main'), name: 'gemini', summary: 'Session registered.' };
    const old = { ...main, id: 'subagent_aaa11111', branch };
    const fresh = { ...main, id: 'subagent_bbb22222', branch: { ...branch, branch_id: 'branch_def' } };
    const siblings = [main, old, fresh];
    expect(sessionSubtitle(old, siblings)).toMatch(/^分支 #11111 · .*13:50$/);
    expect(sessionSubtitle(fresh, siblings)).toMatch(/^分支 #22222 · .*13:50$/);
    expect(sessionSubtitle(old, [old])).toBe(sessionSubtitle(old, siblings));
    expect(sessionSubtitle(main, siblings)).toBe('#main');
    expect(sessionSubtitle(main)).toBe('工作会话');
  });

  it('leads with the branch identity before summary/model or project flags, including older DTOs', () => {
    const { created_at, ...legacy } = branch;
    const item = { ...session('subagent_33333', { available: false, error: 'project_selection_unknown' }),
      name: '我的命名', branch: legacy, summary: 'Session registered. 后续是有用的说明' };
    expect(sessionSubtitle(item)).toBe('分支 #33333 · 项目待确认 · Session registered. 后续是有用的说明');
    expect(sessionSubtitle({ ...item, model: 'gemini', summary: 'Session registered.',
      projectSummary: { available: false, project_id: 'gone', error: 'project_catalog_unavailable' } }))
      .toBe('分支 #33333 · 项目不可用 · gemini');
  });

  it('prefers cleaned backend summary or model instead of repeating the project group name', () => {
    const withSummary: SessionView = {
      ...session('subagent_aaaa11111', bound('p1', 'AkaneCompanionLab')),
      name: 'gemini',
      summary: '## 已完成\n修完 **能力页** 重复项 `care_runtime`',
      model: 'gemini-4-neon-xhigh',
    };
    const withModelOnly: SessionView = {
      ...session('subagent_bbbb22222', bound('p1', 'AkaneCompanionLab')),
      name: 'gemini',
      model: 'gemini-4-flash',
    };
    const siblings = [withSummary, withModelOnly];
    expect(sessionSubtitle(withSummary, siblings)).toBe('已完成 修完 能力页 重复项 care_runtime');
    expect(sessionSubtitle(withModelOnly, siblings)).toBe('gemini-4-flash · #22222');
  });

  it('keeps pending/error project flags visible alongside fallback subtitles', () => {
    const pending: SessionView = {
      ...session('subagent_cccc33333', { ...bound('p1', 'AkaneCompanionLab'), pending: true }),
      name: 'codex',
      model: 'gpt-5',
    };
    const plain: SessionView = {
      ...session('subagent_dddd44444', bound('p1', 'AkaneCompanionLab')),
      name: 'claude',
    };
    expect(sessionSubtitle(pending, [pending, plain])).toBe('项目切换下次生效 · gpt-5');
    expect(sessionSubtitle(plain, [pending, plain])).toBe('工作会话');
  });
});
