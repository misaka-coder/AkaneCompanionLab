import { effectScope, nextTick, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ToolActivity from './ToolActivity.vue';
import type { ToolView } from '../app/models';

vi.mock('vue', async importOriginal => {
  const vue = await importOriginal<typeof import('vue')>();
  return { ...vue, useSSRContext: () => ({ modules: new Set() }),
    inject: (_key: string, fallback: unknown) => fallback,
    onMounted: () => {}, onBeforeUnmount: vue.onScopeDispose };
});
const cleanups: (() => void)[] = [];
afterEach(() => { cleanups.splice(0).forEach(f => f()); vi.unstubAllGlobals(); });
const tool = (id: string, changes: Partial<ToolView> = {}): ToolView => ({ id, name: 'run_command', target: 'command', status: 'running', input: {}, output: '', inputSequence: 1, ...changes });
function fixture(tools: ToolView[]) {
  vi.stubGlobal('document', { visibilityState: 'hidden', removeEventListener() {} });
  const props = reactive({ tools }); const events: any[][] = []; const scope = effectScope();
  const vm = proxyRefs(scope.run(() => (ToolActivity as any).setup(props, { emit: (...args: any[]) => events.push(args), expose() {} })) as Record<string, any>);
  cleanups.push(() => scope.stop()); return { vm, events, tools: props.tools };
}
describe('tool rows and parameter provenance', () => {
  it('does not render the projection placeholder as real empty arguments', () => {
    const { vm, tools } = fixture([tool('a')]);
    expect(vm.inputState(tools[0])).toBe('loading');
    tools[0].error = 'read failed'; expect(vm.inputState(tools[0])).toBe('error');
    tools[0].inputText = '{}'; expect(vm.inputState(tools[0])).toBe('loaded');
    tools[0].inputText = ''; expect(vm.inputState(tools[0])).toBe('empty');
    expect(vm.inputState(tool('b', { inputSequence: undefined }))).toBe('unavailable');
  });
  it('opens concurrent calls independently and only requests uncached details', async () => {
    const { vm, tools, events } = fixture([tool('a'), tool('b', { inputSequence: 2 })]);
    expect(events).toEqual([]); vm.toggle(tools[0]); await nextTick();
    expect(vm.isOpen(tools[0])).toBe(true); expect(vm.isOpen(tools[1])).toBe(false);
    expect(events.map(e => e[1].id)).toEqual(['a']);
    tools[0].inputText = '{}'; vm.toggle(tools[1]); await nextTick();
    expect(events.map(e => e[1].id)).toEqual(['a', 'b']);
    tools[1].inputText = ''; vm.toggle(tools[0]); await nextTick(); vm.toggle(tools[0]); await nextTick();
    expect(events).toHaveLength(2);
    tools[0].resultSequence = 3; await nextTick(); expect(events).toHaveLength(3);
    tools[0].outputLoaded = true; vm.toggle(tools[0]); await nextTick(); vm.toggle(tools[0]); await nextTick();
    expect(events).toHaveLength(3);
  });
  it('does not automatically retry a failed detail when another row opens', async () => {
    const { vm, tools, events } = fixture([tool('a', { error: 'failure' }), tool('b')]);
    vm.toggle(tools[0]); await nextTick(); vm.toggle(tools[1]); await nextTick();
    expect(events.map(e => e[1].id)).toEqual(['b']);
  });
  it('uses bounded Chinese categories including unknown plugin calls', () => {
    const { vm } = fixture([]);
    for (const [name, category] of [['run_command', '命令'], ['read_task_output', '命令'], ['project_inspect', '读取'], ['write_file', '写入'], ['apply_patch', '编辑'], ['browser_page', '调用'], ['plugin.long.unknown', '调用']]) expect(vm.toolCategory(name)).toBe(category);
  });
  it('extracts the meaningful command line from multiline boilerplate scripts while preserving single-line targets', () => {
    const { vm } = fixture([]);
    expect(vm.toolSummary(tool('c1', { target: 'git status --short' }))).toBe('git status --short');
    expect(vm.toolSummary(tool('c1b', { name: 'read_task_output', target: '' }))).toBe('读取任务输出');
    expect(vm.toolSummary(tool('c1c', { name: 'write_command_input', target: '' }))).toBe('向命令写入输入');
    expect(vm.toolSummary(tool('c2', {
      target: '$ErrorActionPreference = "Stop"\nSet-Location desktop_pet_next\nnpm run verify:workbench\nnpm run check:pet-runtime',
    }))).toBe('npm run verify:workbench');
    expect(vm.toolSummary(tool('c3', {
      target: '@\'\n"""Stage acceptance verification & cross-layer audit."""\nimport json\nprint(1)\n\'@ | .\\.venv\\Scripts\\python.exe -',
    }))).toBe('Stage acceptance verification & cross-layer audit.');
  });
});
