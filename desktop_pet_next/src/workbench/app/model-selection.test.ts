import { describe, expect, it, vi } from 'vitest';
import { createModelSelection, modelSelectionError, type ModelSelectionSnapshot } from './model-selection';
const snapshot = (extra: Partial<ModelSelectionSnapshot> = {}): ModelSelectionSnapshot => ({ ok: true, agent_id: 'a', revision: 1,
  override_model: '', default_model: 'default', effective_model: 'default', route_mode: 'inherited', applies_to: 'new_runs', ...extra });
function deferred<T>() { let resolve!: (value: T) => void, reject!: (error: unknown) => void;
  const promise = new Promise<T>((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }
function fixture(override = '') {
  const api = { snapshot: vi.fn(async () => snapshot({ override_model: override })),
    options: vi.fn(async () => ({ ok: true as const, models: ['one', 'two'], candidate_ref: 'candidate' })),
    select: vi.fn(async (input: { model: string }) => snapshot({ revision: 2, override_model: input.model, effective_model: input.model || 'default' })) };
  const ctl = createModelSelection(); ctl.reset(api, 'a'); return { api, ...ctl };
}
describe('Per-session model selection', () => {
  it('automatically reads candidates and click chooses once; current choice is a no-op', async () => {
    const f = fixture(); await f.refresh();
    expect(f.api.options).toHaveBeenCalledTimes(1);
    expect(await f.choose('')).toBe(true); expect(f.api.select).not.toHaveBeenCalled();
    expect(await f.choose('unlisted')).toBeUndefined();
    const pending = deferred<ModelSelectionSnapshot>(); f.api.select.mockReturnValueOnce(pending.promise);
    const choosing = f.choose('one'); await f.choose('two');
    expect(f.state.draft).toBe('one'); expect(f.state.snapshot?.override_model).toBe('');
    pending.resolve(snapshot({ revision: 2, override_model: 'one' }));
    expect(await choosing).toBe(true); expect(f.api.select).toHaveBeenCalledTimes(1);
  });
  it('refresh chain never probes new scope after old read completes', async () => {
    const f = fixture(), pending = deferred<ModelSelectionSnapshot>(); f.api.snapshot.mockReturnValueOnce(pending.promise);
    const refreshing = f.refresh(); f.reset(f.api, 'a'); await f.read();
    pending.resolve(snapshot()); await refreshing; expect(f.api.options).not.toHaveBeenCalled();
  });
  it('does not confirm a mismatched save response or a late successful choice after scope reset', async () => {
    const f = fixture(); await f.refresh();
    f.api.select.mockResolvedValueOnce(snapshot({ override_model: 'wrong' }));
    expect(await f.choose('one')).toBeUndefined(); expect(f.state.saveError).toBe('invalid_snapshot');
    expect(f.api.snapshot).toHaveBeenCalledTimes(2);
    await f.refresh(); const pending = deferred<ModelSelectionSnapshot>(); f.api.select.mockReturnValueOnce(pending.promise);
    const saving = f.choose('two'); f.reset(f.api, 'a'); await f.refresh();
    pending.resolve(snapshot({ override_model: 'two' }));
    expect(await saving).toBeUndefined(); expect(f.state.snapshot?.override_model).toBe('');
  });
  it('failed/unknown clicks never confirm success, and default still clears after options failure', async () => {
    const f = fixture('old'); await f.refresh();
    f.api.select.mockRejectedValueOnce({ code: 'workbench_model_candidates_expired', outcome: 'rejected' });
    expect(await f.choose('one')).toBeUndefined(); expect(f.state.snapshot?.override_model).toBe('old');
    await f.refresh(); f.api.select.mockRejectedValueOnce({ code: 'network_error', outcome: 'unknown' });
    f.api.snapshot.mockResolvedValueOnce(snapshot({ override_model: 'one', revision: 2 }));
    expect(await f.choose('one')).toBeUndefined(); expect(f.api.select).toHaveBeenCalledTimes(2);
    f.api.options.mockRejectedValueOnce({ code: 'offline' }); await f.loadOptions();
    expect(await f.choose('')).toBe(true); expect(f.api.select).toHaveBeenLastCalledWith({ model: '', expected_revision: 2 });
  });
  it('reads before candidates, persists CAS and candidate reference, does not change actual model', async () => {
    const f = fixture(); await f.loadOptions(); expect(f.api.options).not.toHaveBeenCalled();
    await f.read(); expect(f.api.options).not.toHaveBeenCalled(); expect(f.state.snapshot?.effective_model).toBe('default');
    f.state.draft = 'one'; expect(f.canSave.value).toBe(false);
    await f.loadOptions(); expect(f.canSave.value).toBe(true); await f.save();
    expect(f.api.select).toHaveBeenCalledWith({ model: 'one', expected_revision: 1, candidate_ref: 'candidate' });
    expect(f.state.snapshot?.revision).toBe(2); expect(f.state.models).toEqual([]); expect(f.canSave.value).toBe(false);
  });
  it('clears override without fetching candidates or requiring provider connectivity', async () => {
    const f = fixture('old'); await f.read(); f.state.draft = ''; await f.save();
    expect(f.api.select).toHaveBeenCalledWith({ model: '', expected_revision: 1 }); expect(f.api.options).not.toHaveBeenCalled();
  });
  it('clears stale candidates at refresh start and on failure, preserving draft', async () => {
    const f = fixture(); await f.read(); await f.loadOptions(); f.state.draft = 'two';
    const pending = deferred<any>(); f.api.options.mockReturnValueOnce(pending.promise);
    const loading = f.loadOptions(); expect(f.state.models).toEqual([]); expect(f.state.loadingOptions).toBe(true);
    expect(f.canSave.value).toBe(false); pending.reject({ code: 'workbench_models_fetch_failed' }); await loading;
    expect(f.state.draft).toBe('two'); expect(f.state.candidateRef).toBe(''); expect(f.state.optionsError).toBe('workbench_models_fetch_failed');
    await f.save(); expect(f.api.select).not.toHaveBeenCalled();
  });
  it('deduplicates reads, candidate fetches and writes while pending', async () => {
    const f = fixture('old'); const r = deferred<ModelSelectionSnapshot>(); f.api.snapshot.mockReturnValueOnce(r.promise);
    const reading = f.read(); await f.read(); expect(f.api.snapshot).toHaveBeenCalledTimes(1); r.resolve(snapshot({ override_model: 'old' })); await reading;
    const o = deferred<any>(); f.api.options.mockReturnValueOnce(o.promise); const options = f.loadOptions(); await f.loadOptions();
    expect(f.api.options).toHaveBeenCalledTimes(1); o.resolve({ ok: true, models: [], candidate_ref: 'c' }); await options;
    const w = deferred<ModelSelectionSnapshot>(); f.api.select.mockReturnValueOnce(w.promise); f.state.draft = '';
    const saving = f.save(); await f.save(); await f.read(); await f.loadOptions(); expect(f.api.select).toHaveBeenCalledTimes(1);
    w.resolve(snapshot({ revision: 2 })); await saving; expect(f.state.saving).toBe(false);
  });
  it('keeps rejected selections and requires fresh candidates, supports manual revision refresh', async () => {
    const f = fixture(); await f.read(); await f.loadOptions(); f.state.draft = 'one';
    f.api.select.mockRejectedValueOnce({ code: 'workbench_model_revision_conflict', outcome: 'rejected' }); await f.save();
    expect(f.state.draft).toBe('one'); expect(f.state.saveError).toBe('workbench_model_revision_conflict');
    expect(f.state.uncertain).toBe(false); expect(f.api.snapshot).toHaveBeenCalledTimes(1); expect(f.canSave.value).toBe(false);
    f.api.snapshot.mockResolvedValueOnce(snapshot({ revision: 3 })); await f.read(true); expect(f.state.draft).toBe('one');
    await f.loadOptions(); await f.save(); expect(f.api.select).toHaveBeenLastCalledWith({ model: 'one', expected_revision: 3, candidate_ref: 'candidate' });
  });
  it('unknown write performs GET, never auto retries and preserves desired selection if GET fails', async () => {
    const f = fixture(); await f.read(); await f.loadOptions(); f.state.draft = 'one';
    f.api.select.mockRejectedValueOnce(new Error('connection dropped')); f.api.snapshot.mockRejectedValueOnce({ code: 'read_timeout' });
    await f.save(); expect(f.api.select).toHaveBeenCalledTimes(1); expect(f.api.snapshot).toHaveBeenCalledTimes(2);
    expect(f.state.uncertain).toBe(true); expect(f.state.readError).toBe('read_timeout'); expect(f.state.draft).toBe('one');
    await f.save(); expect(f.api.select).toHaveBeenCalledTimes(1);
    f.api.snapshot.mockResolvedValueOnce(snapshot({ revision: 2, override_model: 'one' })); await f.read(true);
    expect(f.state.uncertain).toBe(false); expect(f.canSave.value).toBe(false); expect(f.state.draft).toBe('one');
    expect(f.state.notice).toContain('已重新读取'); expect(f.state.notice).not.toContain('正在重新读取');
  });
  it('unknown successful write readback shows server state without reporting POST success', async () => {
    const f = fixture(); await f.read(); await f.loadOptions(); f.state.draft = 'two';
    f.api.select.mockRejectedValueOnce({ code: 'network_error', outcome: 'unknown' });
    f.api.snapshot.mockResolvedValueOnce(snapshot({ revision: 2, override_model: 'two' })); await f.save();
    expect(f.state.snapshot?.override_model).toBe('two'); expect(f.state.notice).toContain('未自动重发');
    expect(f.state.saveError).toBe('network_error'); expect(f.api.select).toHaveBeenCalledTimes(1);
  });
  it.each(['read', 'options', 'save'] as const)('isolates delayed %s results after A -> B -> A', async kind => {
    const f = fixture(); const pending = deferred<any>(); let operation: Promise<unknown>;
    if (kind === 'read') { f.api.snapshot.mockReturnValueOnce(pending.promise); operation = f.read(); }
    else {
      await f.read();
      if (kind === 'options') { f.api.options.mockReturnValueOnce(pending.promise); operation = f.loadOptions(); }
      else { await f.loadOptions(); f.state.draft = 'one'; f.api.select.mockReturnValueOnce(pending.promise); operation = f.save(); }
    }
    f.reset(f.api, 'b'); f.reset(f.api, 'a'); await f.read();
    pending.resolve(kind === 'options' ? { ok: true, models: ['stale'], candidate_ref: 'stale' } : snapshot({ override_model: 'stale' }));
    await operation; expect(f.state.snapshot?.override_model).toBe(''); expect(f.state.draft).toBe(''); expect(f.state.models).toEqual([]);
  });
  it('rejects mismatched agent snapshots and unsafe error text', async () => {
    const f = fixture(); f.api.snapshot.mockResolvedValueOnce(snapshot({ agent_id: 'other' })); await f.read();
    expect(f.state.readError).toBe('invalid_snapshot'); expect(f.state.snapshot).toBe(null);
    expect(modelSelectionError(new Error('sensitive body'))).toBe('request_failed');
    expect(modelSelectionError({ code: 'https://secret' })).toBe('request_failed');
  });
  it('late unknown write failure after switching does not read or lock the new scope', async () => {
    const f = fixture(); await f.read(); await f.loadOptions(); f.state.draft = 'one';
    const pending = deferred<ModelSelectionSnapshot>(); f.api.select.mockReturnValueOnce(pending.promise);
    const saving = f.save(); f.reset(f.api, 'a'); await f.read();
    pending.reject({ code: 'network_error', outcome: 'unknown' }); await saving;
    expect(f.api.snapshot).toHaveBeenCalledTimes(2); expect(f.state.saveError).toBe(''); expect(f.state.uncertain).toBe(false);
  });
  it('candidate expiry rejects without reusing the old candidate ref; malformed write is unknown', async () => {
    const f = fixture(); await f.read(); await f.loadOptions(); f.state.draft = 'one';
    f.api.select.mockRejectedValueOnce({ code: 'workbench_model_candidates_expired', outcome: 'rejected' }); await f.save();
    expect(f.state.candidateRef).toBe(''); expect(f.state.draft).toBe('one'); expect(f.canSave.value).toBe(false);
    await f.loadOptions(); f.api.select.mockResolvedValueOnce({ ok: false } as any); await f.save();
    expect(f.api.snapshot).toHaveBeenCalledTimes(2); expect(f.state.saveError).toBe('invalid_snapshot');
    expect(f.state.draft).toBe('one'); expect(f.canSave.value).toBe(false);
  });
  it('refresh cancels old candidate response and initializes draft after first read error', async () => {
    const f = fixture('old'); f.api.snapshot.mockRejectedValueOnce({ code: 'read_timeout' }); await f.read(); await f.read(true);
    expect(f.state.draft).toBe('old'); const pending = deferred<any>(); f.api.options.mockReturnValueOnce(pending.promise);
    const loading = f.loadOptions(); await f.read(true); pending.resolve({ ok: true, models: ['stale'], candidate_ref: 'stale' }); await loading;
    expect(f.state.models).toEqual([]); expect(f.state.loadingOptions).toBe(false);
  });
});
