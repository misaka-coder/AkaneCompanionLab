import { effectScope, nextTick, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import GoalBar from './GoalBar.vue';
import type { GoalView } from '../app/models';

vi.mock('vue', async importOriginal => ({ ...await importOriginal<typeof import('vue')>(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanups: (() => void)[] = [];
afterEach(() => cleanups.splice(0).forEach(f => f()));
const goal = (changes: Partial<GoalView> = {}): GoalView => ({goal_id:'goal-1',revision:1,status:'active',objective:'goal',completion_criteria:'',progress:'',next_step:'',blocker:'',checklist:null,...changes});
function fixture(initial: GoalView | null = null) {
  const props = reactive({goal:initial,busy:false});
  const events: any[][] = [];
  const scope = effectScope();
  const vm = proxyRefs(scope.run(() => (GoalBar as any).setup(props, {emit: (...args:any[]) => events.push(args), expose() {}})) as Record<string, any>);
  cleanups.push(() => scope.stop());
  return {props, events, vm};
}
describe('goal form domain contract', () => {
  it('creates with only allowed fields and closes on accepted domain values', async () => {
    const {props, events, vm} = fixture(); vm.edit(true); vm.form.objective = 'goal';
    vm.form.blocker = 'must never be submitted on create';
    expect(vm.formKeys).not.toContain('blocker'); vm.save();
    expect(events[0]).toEqual(['action','create',{objective:'goal',completion_criteria:'',progress:'',next_step:'',checklist:null},{goal_id:'',expected_revision:0}]);
    props.goal = goal(); await nextTick();
    expect(vm.editing).toBe(false); expect(vm.open).toBe(false);
  });
  it('keeps blocker editable on an existing goal and closes on its accepted revision', async () => {
    const {props, events, vm} = fixture(goal()); vm.edit(); vm.form.blocker = 'waiting'; vm.save();
    expect(vm.formKeys).toContain('blocker');
    expect(events[0]).toEqual(['action','update',expect.objectContaining({blocker:'waiting'}),{goal_id:'goal-1',expected_revision:1}]);
    props.goal = goal({revision:2,blocker:'waiting'}); await nextTick(); expect(vm.editing).toBe(false);
  });
  it('retains an edited blocker after a conflicting revision', async () => {
    const {props, vm} = fixture(goal()); vm.edit(); vm.form.blocker = 'my draft'; vm.save();
    props.goal = goal({revision:2,blocker:'another edit'}); await nextTick();
    expect(vm.editing).toBe(true); expect(vm.form.blocker).toBe('my draft');
  });
  it('starts a replacement after a terminal goal without its old blocker', () => {
    const {events, vm} = fixture(goal({status:'complete',blocker:'old blocker'}));
    vm.edit(true); vm.form.objective = 'new'; vm.save();
    expect(events[0][1]).toBe('create'); expect(events[0][2]).not.toHaveProperty('blocker');
  });
});
