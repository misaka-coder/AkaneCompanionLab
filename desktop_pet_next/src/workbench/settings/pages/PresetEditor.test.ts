import { effectScope, nextTick, proxyRefs } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PresetEditor from './PresetEditor.vue';
import type { CandidateResult } from '../model';

vi.mock('vue', async importOriginal => ({ ...await importOriginal<typeof import('vue')>(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanups: (() => void)[] = [];
afterEach(() => cleanups.splice(0).forEach(cleanup => cleanup()));
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}
const result = (): CandidateResult => ({ available: true, models: ['child-candidate'], reason: '' });
function fixture() {
  const readDraftCandidates = vi.fn(async (): Promise<CandidateResult> => result());
  const emit = vi.fn();
  const scope = effectScope();
  const vm = proxyRefs(scope.run(() => (PresetEditor as any).setup({
    providers: [{ id: 'openai_compatible', protocol: 'openai', baseUrl: '', apiKeyRequired: true }],
    current: null, readDraftCandidates,
  }, { emit, expose() {} })) as Record<string, any>);
  cleanups.push(() => scope.stop());
  vm.draft.name = 'preset'; vm.draft.baseUrl = 'https://preset.example/v1';
  vm.draft.chatModel = 'main'; vm.draft.apiKey = 'fixture-only-key';
  vm.draft.subagent.mode = 'shared_service'; vm.draft.subagent.model = 'child';
  return { vm, readDraftCandidates, emit, scope };
}

describe('preset child candidate ownership', () => {
  it('reads using a frozen preset draft, not active settings, and only fills the preset before save', async () => {
    const { vm, readDraftCandidates, emit } = fixture();
    await vm.readSubagentCandidates();
    expect(readDraftCandidates).toHaveBeenCalledExactlyOnceWith('subagent', expect.objectContaining({
      baseUrl: 'https://preset.example/v1', subagent: expect.objectContaining({ mode: 'shared_service', model: 'child' }),
    }));
    vm.pickSubagentCandidate('child-candidate');
    expect(vm.draft.subagent.model).toBe('child-candidate');
    expect(vm.draft.chatModel).toBe('main'); expect(emit).not.toHaveBeenCalled();
    expect(vm.candidateNotice).toContain('应用到默认配置');
    vm.submit();
    expect(emit).toHaveBeenCalledExactlyOnceWith('save', expect.objectContaining({ subagent: expect.objectContaining({ mode: 'shared_service', model: 'child-candidate' }) }));
  });

  it('locks duplicate reads and rejects stale A→B→A drafts without mutating the captured request', async () => {
    const { vm, readDraftCandidates } = fixture();
    const pending = deferred<CandidateResult>(); readDraftCandidates.mockImplementationOnce(() => pending.promise);
    const first = vm.readSubagentCandidates();
    await vm.readSubagentCandidates(); expect(readDraftCandidates).toHaveBeenCalledTimes(1);
    const captured = readDraftCandidates.mock.calls[0] as unknown as [string, any];
    vm.draft.subagent.model = 'other'; vm.draft.subagent.model = 'child';
    expect(captured[1].subagent.model).toBe('child');
    pending.resolve(result()); await first;
    expect(vm.subagentCandidates).toBeNull(); expect(vm.readingCandidates).toBe(false);
  });

  it('invalidates candidates on mode/credential changes, close, and scope disposal', async () => {
    const { vm, readDraftCandidates, scope } = fixture();
    await vm.readSubagentCandidates(); vm.draft.apiKey = 'changed-fixture-key';
    expect(vm.subagentCandidates).toBeNull();
    vm.draft.subagent.mode = 'inherit'; await vm.readSubagentCandidates();
    expect(readDraftCandidates).toHaveBeenCalledTimes(1);
    vm.draft.subagent.mode = 'independent';
    const pending = deferred<CandidateResult>(); readDraftCandidates.mockImplementationOnce(() => pending.promise);
    const run = vm.readSubagentCandidates(); vm.close(); scope.stop();
    pending.resolve(result()); await run;
    expect(vm.subagentCandidates).toBeNull();
  });

  it('shows failures/empty lists without replacing the model and permits retry', async () => {
    const { vm, readDraftCandidates } = fixture();
    readDraftCandidates.mockRejectedValueOnce(new Error('fixture connection failure'));
    await vm.readSubagentCandidates();
    expect(vm.subagentCandidates.reason).toBe('fixture connection failure');
    expect(vm.draft.subagent.model).toBe('child'); expect(vm.readingCandidates).toBe(false);
    readDraftCandidates.mockResolvedValueOnce({ available: false, models: [], reason: 'empty' });
    await vm.readSubagentCandidates(); expect(vm.subagentCandidates.reason).toBe('empty');
    await vm.readSubagentCandidates(); expect(vm.subagentCandidates.models).toEqual(['child-candidate']);
    await nextTick();
  });
});
