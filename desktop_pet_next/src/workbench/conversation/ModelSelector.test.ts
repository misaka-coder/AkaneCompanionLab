import { effectScope, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ModelSelector from './ModelSelector.vue';
import type { SessionView } from '../app/models';
import type { ModelSelectionApi } from '../app/model-selection';
vi.mock('vue', async original => ({ ...await original<typeof import('vue')>(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanup: (() => void)[] = [];
afterEach(() => cleanup.splice(0).forEach(fn => fn()));
function fixture() {
  const api = { snapshot: vi.fn(async () => ({ ok: true as const, agent_id: 'a', revision: 1, override_model: '', default_model: 'default', effective_model: 'default', route_mode: 'inherited', applies_to: 'new_runs' as const })), options: vi.fn(async () => ({ ok: true, models: ['one', 'two'], candidate_ref: 'ticket' })), select: vi.fn() };
  const props = reactive({ session: { id: 'a', kind: 'agent', model: 'reported-model' } as SessionView, scopeKey: 'scope', demo: false, api: api as ModelSelectionApi | undefined });
  const emit = vi.fn(), scope = effectScope();
  const vm = proxyRefs(scope.run(() => (ModelSelector as any).setup(props, { emit, expose() {} })) as Record<string, any>);
  cleanup.push(() => scope.stop());
  return { props, emit, vm, api, scope };
}
describe('Model selector UI boundary', () => {
  it('opens snapshot and candidates automatically, searches without altering actual model', async () => {
    const { props, vm, api } = fixture(); expect(api.snapshot).not.toHaveBeenCalled();
    await vm.toggle(); expect(api.snapshot).toHaveBeenCalledTimes(1); expect(api.options).toHaveBeenCalledTimes(1);
    expect(vm.triggerLabel).toContain('跟随默认'); expect(props.session.model).toBe('reported-model');
    vm.query = 'TWO'; expect(vm.filtered).toEqual(['two']);
  });
  it('character continues shared settings, demo never reads or writes', async () => {
    const { props, emit, vm, api } = fixture(); props.session.kind = 'character';
    await vm.toggle(); expect(api.snapshot).not.toHaveBeenCalled(); expect(vm.available).toBe(false);
    vm.configure(); expect(emit).toHaveBeenCalledExactlyOnceWith('settings'); expect(vm.opened).toBe(false);
    props.session.kind = 'agent'; props.demo = true; await vm.toggle(); vm.configure();
    expect(api.snapshot).not.toHaveBeenCalled(); expect(api.select).not.toHaveBeenCalled(); expect(emit).toHaveBeenCalledTimes(1);
  });
  it('closes and clears state across session, identity, API and demo changes', async () => {
    const { props, vm } = fixture(); await vm.toggle(); props.session.id = 'b';
    expect(vm.opened).toBe(false); expect(vm.state.snapshot).toBe(null);
    vm.opened = true; props.scopeKey = 'other'; expect(vm.opened).toBe(false);
    vm.opened = true; props.api = undefined; expect(vm.opened).toBe(false); expect(vm.available).toBe(false);
    vm.opened = true; props.demo = true; expect(vm.opened).toBe(false);
  });
  it('unmount invalidates a late read without changing the old VM', async () => {
    const { vm, api, scope } = fixture(); let resolve!: (value: any) => void;
    api.snapshot.mockReturnValueOnce(new Promise(r => resolve = r)); const opening = vm.toggle(); scope.stop();
    resolve({ ok: true, agent_id: 'a', revision: 8, override_model: 'late', default_model: '', effective_model: 'late', route_mode: 'override', applies_to: 'new_runs' });
    await opening; expect(vm.state.snapshot).toBe(null);
  });
  it('click saves immediately and only confirmed success closes the menu', async () => {
    const { vm, api } = fixture(); await vm.toggle();
    api.select.mockRejectedValueOnce({ code: 'workbench_model_revision_conflict', outcome: 'rejected' });
    await vm.choose('one'); expect(vm.opened).toBe(true); expect(vm.state.snapshot.override_model).toBe('');
    await vm.selection.refresh();
    api.select.mockResolvedValueOnce({ ...await api.snapshot(), revision: 2, override_model: 'two' });
    await vm.choose('two'); expect(vm.opened).toBe(false); expect(vm.triggerLabel).toBe('two');
    expect(api.select).toHaveBeenLastCalledWith({ model: 'two', expected_revision: 1, candidate_ref: 'ticket' });
  });
  it('unknown GET reconciliation stays open; late old-scope success cannot close a new menu', async () => {
    const { vm, api, props } = fixture(); await vm.toggle();
    api.select.mockRejectedValueOnce({ code: 'network_error', outcome: 'unknown' });
    api.snapshot.mockResolvedValueOnce({ ...await api.snapshot(), revision: 2, override_model: 'one' });
    await vm.choose('one'); expect(vm.opened).toBe(true); expect(vm.triggerLabel).toBe('one');
    await vm.selection.refresh(); let resolve!: (value: any) => void;
    api.select.mockReturnValueOnce(new Promise(r => resolve = r)); const choosing = vm.choose('two');
    props.scopeKey = 'new'; await vm.toggle();
    resolve({ ...await api.snapshot(), revision: 3, override_model: 'two' }); await choosing;
    expect(vm.opened).toBe(true); expect(vm.state.snapshot.override_model).toBe('');
  });
});
