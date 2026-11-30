import { effectScope, nextTick, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ModelPage from './ModelPage.vue';
import type { SettingsData } from '../data';
import { MODEL_PATHS, blankSubagentDraft, blankVisionDraft, subagentBody, type PresetDraft } from '../model';

// Exercise the actual SFC setup; browser smoke also exercises the DOM and dialog.
vi.mock('vue', async importOriginal => ({ ...await importOriginal<typeof import('vue')>(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanups: (() => void)[] = [];
afterEach(() => cleanups.splice(0).forEach(cleanup => cleanup()));
const flush = async () => { for (let i = 0; i < 8; i++) await nextTick(); };
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}
function backend(chatModel = 'main-saved') {
  const snapshot: Record<string, any> = {
    ok: true, status: 'configured', source: 'local_file', providerId: 'openai_compatible',
    protocol: 'openai', baseUrl: 'https://relay.example/v1', hasApiKey: true,
    chatModel, useForVision: true, standaloneVision: true, visionModel: 'vision-saved',
    visionBaseUrl: 'https://vision.example/v1', visionApiProtocol: 'openai', hasVisionApiKey: true,
    chatThinkingMode: 'enabled', chatReasoningEffort: 'high', chatMaxOutputTokens: 0, timeoutSeconds: 120,
    subagent: { mode: 'inherit', model: chatModel },
    providers: [
      { id: 'openai_compatible', label: '兼容服务', protocol: 'openai', baseUrl: '', apiKeyRequired: true },
      { id: 'anthropic', label: 'Anthropic', protocol: 'anthropic', baseUrl: 'https://api.anthropic.com', apiKeyRequired: true },
    ], presets: [],
  };
  const get = vi.fn(async () => ({ ...snapshot }));
  const post = vi.fn(async (path: string, body: Record<string, any> = {}): Promise<any> => {
    if (path === MODEL_PATHS.candidates) return { ok: true, models: [body.target === 'vision' ? 'vision-candidate' : body.target === 'subagent' ? 'child-candidate' : 'main-candidate'] };
    if (path === MODEL_PATHS.service) Object.assign(snapshot, body);
    return { ok: true, status: 'configured', message: '已保存' };
  });
  const data = { get, post } as unknown as SettingsData;
  return { snapshot, get, post, data };
}
async function fixture() {
  const server = backend();
  const props = reactive({ data: server.data as SettingsData | null, connected: true });
  const scope = effectScope();
  const vm = proxyRefs(scope.run(() => (ModelPage as any).setup(props, { expose() {} })) as Record<string, any>);
  cleanups.push(() => scope.stop());
  await flush();
  return { ...server, props, vm };
}

function presetDraft(vm: Record<string, any>): PresetDraft {
  return {
    name: 'fixture preset', providerId: 'openai_compatible', protocol: 'openai', baseUrl: 'https://draft.example/v1',
    apiKey: 'fixture-key', chatModel: 'draft-main', chatThinkingMode: '', chatReasoningEffort: '',
    chatMaxOutputTokens: 0, timeoutSeconds: 120, vision: blankVisionDraft({ useForVision: false }),
    subagent: blankSubagentDraft(vm.view.subagent, vm.view.providers),
  };
}

describe('model page draft ownership and direct candidate saves', () => {
  it('uses a single model draft for quick and expanded editors and preserves collapsed connection drafts', async () => {
    const { vm } = await fixture();
    vm.chatDraft = 'typed-model';
    expect(vm.mainConn.chatModel).toBe('typed-model');
    vm.mainConn.chatModel = 'expanded-model';
    expect(vm.chatDraft).toBe('expanded-model');
    vm.visionForm.visionModel = 'expanded-vision';
    expect(vm.visionDraft).toBe('expanded-vision');
    vm.toggleMainConn(); vm.mainConn.baseUrl = 'https://unsaved.example/v1';
    vm.toggleMainConn(); vm.toggleMainConn();
    expect(vm.mainConn.baseUrl).toBe('https://unsaved.example/v1');
    vm.toggleVisionConn(); vm.visionForm.visionApiProtocol = 'responses';
    vm.toggleVisionConn(); vm.toggleVisionConn();
    expect(vm.visionForm.visionApiProtocol).toBe('responses');
  });

  it('saving vision preserves pending main, generation, and main connection fields', async () => {
    const { vm, post, snapshot } = await fixture();
    vm.chatDraft = 'pending-main'; vm.effortDraft = 'xhigh';
    vm.mainConn.baseUrl = 'https://pending.example/v1'; vm.mainConn.apiKey = 'fixture-key';
    vm.visionDraft = 'new-vision'; vm.saveVision(); await flush();
    expect(post).toHaveBeenCalledExactlyOnceWith(MODEL_PATHS.service, { visionModel: 'new-vision' });
    expect(snapshot.chatModel).toBe('main-saved');
    expect(vm.chatDraft).toBe('pending-main'); expect(vm.effortDraft).toBe('xhigh');
    expect(vm.mainConn.baseUrl).toBe('https://pending.example/v1'); expect(vm.mainConn.apiKey).toBe('fixture-key');
    expect(vm.dirtySections).toEqual(['主模型', '主连接', '思考与预算']);
  });

  it('saving just a model name never resets its unsaved connection or the other model', async () => {
    const { vm } = await fixture();
    vm.mainConn.baseUrl = 'https://pending.example/v1'; vm.chatDraft = 'new-main';
    vm.visionForm.visionApiProtocol = 'responses'; vm.visionDraft = 'pending-vision';
    vm.saveMain(); await flush();
    expect(vm.mainConn.baseUrl).toBe('https://pending.example/v1');
    expect(vm.visionForm.visionApiProtocol).toBe('responses'); expect(vm.visionDraft).toBe('pending-vision');
    expect(vm.chatDirty).toBe(false); expect(vm.mainConnectionDirty).toBe(true);
  });

  it('saves every dirty section including both connection forms in one request', async () => {
    const { vm, post } = await fixture();
    vm.mainConn.protocol = 'responses'; vm.chatDraft = 'new-main'; vm.effortDraft = 'xhigh';
    vm.visionForm.visionApiProtocol = 'responses'; vm.visionDraft = 'new-vision';
    vm.saveAllDirty(); await flush();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0]).toEqual([MODEL_PATHS.service, {
      providerId: 'openai_compatible', protocol: 'responses', baseUrl: 'https://relay.example/v1', chatModel: 'new-main',
      useForVision: true, standaloneVision: true, visionModel: 'new-vision',
      visionApiProtocol: 'responses', visionBaseUrl: 'https://vision.example/v1',
      chatThinkingMode: 'enabled', chatReasoningEffort: 'xhigh', chatMaxOutputTokens: 0, timeoutSeconds: 120,
    }]);
    expect(vm.dirtySections).toEqual([]);
  });

  it('validates the complete combined draft before sending anything and retains invalid input', async () => {
    const { vm, post } = await fixture();
    vm.chatDraft = 'new-main'; vm.visionForm.visionBaseUrl = 'https://different.example/v1';
    vm.saveAllDirty(); await flush();
    expect(post).not.toHaveBeenCalled();
    expect(vm.error).toContain('接口地址'); expect(vm.chatDraft).toBe('new-main');
    expect(vm.visionForm.visionBaseUrl).toBe('https://different.example/v1');
  });

  it('candidate click saves immediately once, keeps other drafts, and leaves failed choice retryable', async () => {
    const { vm, post } = await fixture();
    vm.visionDraft = 'pending-vision'; vm.mainConn.protocol = 'responses';
    await vm.probeCandidates('main');
    const pending = deferred<any>(); post.mockImplementationOnce(() => pending.promise);
    vm.pickCandidate('main-candidate'); vm.pickCandidate('main-candidate');
    expect(post.mock.calls.filter(([path]) => path === MODEL_PATHS.service)).toHaveLength(1);
    expect(vm.locked).toBe(true); expect(vm.candidateTarget).toBe('main');
    pending.resolve({ ok: false, reason: 'invalid_config' }); await flush();
    expect(vm.error).toContain('拒绝'); expect(vm.chatDraft).toBe('main-candidate');
    expect(vm.candidates.models).toEqual(['main-candidate']); expect(vm.candidateTarget).toBe('main');
    vm.pickCandidate('main-candidate'); await flush();
    expect(vm.candidateTarget).toBe(''); expect(vm.candidates).toBeNull();
    expect(vm.visionDraft).toBe('pending-vision'); expect(vm.mainConn.protocol).toBe('responses');
  });

  it('reads vision candidates from the vision route and directly saves that model only', async () => {
    const { vm, post } = await fixture();
    vm.chatDraft = 'pending-main'; await vm.probeCandidates('vision');
    expect(post).toHaveBeenLastCalledWith(MODEL_PATHS.candidates, { target: 'vision' });
    vm.pickCandidate('vision-candidate'); await flush();
    expect(post).toHaveBeenLastCalledWith(MODEL_PATHS.service, { visionModel: 'vision-candidate' });
    expect(vm.chatDraft).toBe('pending-main'); expect(vm.visionDirty).toBe(false);
  });

  it('retains the last readable snapshot and every draft when post-save refresh fails', async () => {
    const { vm, get } = await fixture();
    vm.chatDraft = 'pending-main'; vm.visionDraft = 'new-vision';
    get.mockRejectedValueOnce(new Error('fixture read failure'));
    vm.saveVision(); await flush();
    expect(vm.view.available).toBe(true); expect(vm.error).toBe('fixture read failure');
    expect(vm.chatDraft).toBe('pending-main'); expect(vm.visionDraft).toBe('new-vision');
    expect(vm.locked).toBe(false);
  });

  it('ignores an old write after A→B→A and never lets it refresh or unlock the new request', async () => {
    const { vm, props, data, post, get } = await fixture();
    const oldWrite = deferred<any>(); post.mockImplementationOnce(() => oldWrite.promise);
    vm.chatDraft = 'old-write'; vm.saveMain();
    const other = backend('other-main'); props.data = other.data; await flush();
    props.data = data; await flush();
    const newWrite = deferred<any>(); post.mockImplementationOnce(() => newWrite.promise);
    vm.chatDraft = 'new-write'; vm.saveMain();
    const reads = get.mock.calls.length;
    oldWrite.resolve({ ok: true, message: 'old response' }); await flush();
    expect(vm.busy).toBe('main'); expect(vm.chatDraft).toBe('new-write');
    expect(get).toHaveBeenCalledTimes(reads); expect(vm.notice).toBe('');
    newWrite.resolve({ ok: false, reason: 'invalid_config' }); await flush();
    expect(vm.busy).toBe(''); expect(vm.chatDraft).toBe('new-write');
  });

  it('discards delayed candidate reads after disconnect and re-reads actual saved values on re-entry', async () => {
    const { vm, props, post } = await fixture();
    const oldProbe = deferred<any>(); post.mockImplementationOnce(() => oldProbe.promise);
    const probe = vm.probeCandidates('main'); props.connected = false;
    oldProbe.resolve({ ok: true, models: ['stale-model'] }); await probe; await flush();
    expect(vm.candidates).toBeNull(); expect(vm.view).toBeNull(); expect(vm.busy).toBe('');
    props.connected = true; await flush();
    expect(vm.chatDraft).toBe('main-saved'); expect(vm.candidates).toBeNull();
  });

  it('chooses a subagent candidate from inherit as shared service, keeping saved main parameters and all other drafts', async () => {
    const { vm, post } = await fixture();
    vm.chatDraft = 'pending-main'; vm.effortDraft = 'xhigh'; vm.visionDraft = 'pending-vision';
    await vm.probeCandidates('subagent');
    expect(post).toHaveBeenLastCalledWith(MODEL_PATHS.candidates, { target: 'subagent' });
    vm.pickCandidate('child-candidate'); await flush();
    expect(post).toHaveBeenLastCalledWith(MODEL_PATHS.service, { subagent: {
      mode: 'shared_service', model: 'child-candidate', thinkingMode: 'enabled', reasoningEffort: 'high', maxOutputTokens: 0, timeoutSeconds: 120,
    } });
    expect(vm.subagentForm.mode).toBe('shared_service'); expect(vm.subagentDirty).toBe(false);
    expect(vm.chatDraft).toBe('pending-main'); expect(vm.effortDraft).toBe('xhigh'); expect(vm.visionDraft).toBe('pending-vision');
  });

  it.each(['shared_service', 'independent'])('candidate in %s retains active child knobs/connection and pending child drafts', async mode => {
    const { vm, snapshot, post } = await fixture();
    snapshot.subagent = { mode, model: 'saved-child', providerId: 'openai_compatible', protocol: 'responses',
      baseUrl: 'https://child.example/v1', hasApiKey: true, thinkingMode: 'disabled', reasoningEffort: 'low', maxOutputTokens: 4096, timeoutSeconds: 90 };
    await vm.load({ resetAll: true });
    vm.subagentForm.chatReasoningEffort = 'xhigh'; vm.subagentForm.timeoutSeconds = 250;
    if (mode === 'independent') { vm.subagentForm.baseUrl = 'https://pending-child.example/v1'; vm.subagentForm.apiKey = 'new-fixture-key'; }
    await vm.probeCandidates('subagent'); vm.pickCandidate('new-child'); await flush();
    const sub = post.mock.calls.at(-1)![1]!.subagent;
    expect(sub).toMatchObject({ mode, model: 'new-child', reasoningEffort: 'low', thinkingMode: 'disabled', maxOutputTokens: 4096, timeoutSeconds: 90 });
    if (mode === 'independent') expect(sub).toMatchObject({ baseUrl: 'https://child.example/v1', protocol: 'responses' });
    expect(sub.apiKey).toBeUndefined();
    expect(vm.subagentForm.chatReasoningEffort).toBe('xhigh'); expect(vm.subagentForm.timeoutSeconds).toBe(250);
    if (mode === 'independent') expect(vm.subagentForm.apiKey).toBe('new-fixture-key');
    expect(vm.subagentDirty).toBe(true);
  });

  it('subagent candidate failures retain the selected draft and candidates, lock repeats, and can retry', async () => {
    const { vm, post } = await fixture();
    await vm.probeCandidates('subagent');
    const pending = deferred<any>(); post.mockImplementationOnce(() => pending.promise);
    vm.pickCandidate('child-candidate'); vm.pickCandidate('child-candidate');
    expect(post.mock.calls.filter(([path]) => path === MODEL_PATHS.service)).toHaveLength(1);
    pending.resolve({ ok: false, reason: 'invalid_config' }); await flush();
    expect(vm.subagentForm.model).toBe('child-candidate'); expect(vm.subagentForm.mode).toBe('shared_service');
    expect(vm.candidates.models).toEqual(['child-candidate']); expect(vm.error).toContain('拒绝');
    vm.pickCandidate('child-candidate'); await flush(); expect(vm.candidates).toBeNull(); expect(vm.subagentDirty).toBe(false);
  });

  it('saves a child draft with every other dirty section in one request, validates first, and retains it on unrelated saves', async () => {
    const { vm, post } = await fixture();
    vm.subagentForm.mode = 'independent'; vm.subagentForm.model = 'typed-child'; vm.subagentForm.baseUrl = 'https://child.example/v1';
    vm.chatDraft = 'new-main'; vm.saveAllDirty(); await flush();
    expect(post).not.toHaveBeenCalled(); expect(vm.error).toContain('API Key');
    vm.subagentForm.apiKey = 'fixture-child-key'; vm.visionDraft = 'new-vision'; vm.saveVision(); await flush();
    expect(vm.subagentForm.apiKey).toBe('fixture-child-key'); expect(vm.subagentDirty).toBe(true);
    post.mockClear(); vm.saveAllDirty(); await flush();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0]![1]).toMatchObject({ chatModel: 'new-main', subagent: { mode: 'independent', model: 'typed-child', apiKey: 'fixture-child-key' } });
    expect(vm.dirtySections).toEqual([]); expect(vm.subagentForm.apiKey).toBe('');
  });

  it('child save does not discard collapsed independent connection drafts in other sections', async () => {
    const { vm, post } = await fixture();
    vm.mainConn.baseUrl = 'https://pending-main.example/v1'; vm.visionDraft = 'pending-vision';
    vm.subagentForm.mode = 'shared_service'; vm.subagentForm.model = 'typed-child';
    vm.saveSubagent(); await flush();
    expect(post).toHaveBeenLastCalledWith(MODEL_PATHS.service, { subagent: subagentBody(vm.subagentForm) });
    expect(vm.mainConn.baseUrl).toBe('https://pending-main.example/v1'); expect(vm.visionDraft).toBe('pending-vision');
  });

  it('isolates delayed subagent writes and candidate reads on connection switch', async () => {
    const { vm, props, post } = await fixture();
    await vm.probeCandidates('subagent');
    const pending = deferred<any>(); post.mockImplementationOnce(() => pending.promise);
    vm.pickCandidate('old-child'); props.data = backend('other-main').data; await flush();
    pending.resolve({ ok: true }); await flush();
    expect(vm.subagentForm.mode).toBe('inherit'); expect(vm.notice).toBe('');
    const probe = deferred<any>(); (props.data as any).post.mockImplementationOnce(() => probe.promise);
    const read = vm.probeCandidates('subagent'); props.connected = false;
    probe.resolve({ ok: true, models: ['old-candidate'] }); await read; expect(vm.candidates).toBeNull();
  });

  it('reads preset draft candidates with the editing identity and rejects results from an old page epoch', async () => {
    const { vm, post, props } = await fixture();
    const draft = presetDraft(vm); vm.presetEditing = { id: 'edited' };
    await vm.readDraftCandidates('subagent', draft);
    expect(post.mock.calls.at(-1)).toEqual([MODEL_PATHS.candidates, expect.objectContaining({
      presetId: 'edited', target: 'subagent', baseUrl: 'https://draft.example/v1', apiKey: 'fixture-key',
    })]);
    vm.presetEditing = null;
    const pending = deferred<any>(); post.mockImplementationOnce(() => pending.promise);
    const read = vm.readDraftCandidates('subagent', draft);
    expect(post.mock.calls.at(-1)![1]).toMatchObject({ presetSource: 'new', target: 'subagent' });
    props.connected = false; pending.resolve({ ok: true, models: ['stale'] });
    expect(await read).toMatchObject({ available: false, models: [], reason: expect.stringContaining('连接已切换') });
  });

  it('the sole preset save action automatically applies exactly the returned saved preset', async () => {
    const { vm, post } = await fixture(); const draft = presetDraft(vm);
    post.mockImplementationOnce(async () => ({ ok: true, presetId: 'saved-two' }));
    vm.presetEditorOpen = true;
    await vm.savePresetDraft(draft);
    expect(post.mock.calls.map(([path]) => path)).toEqual([MODEL_PATHS.presetsSave, MODEL_PATHS.service]);
    expect(post.mock.calls[1]).toEqual([MODEL_PATHS.service, { presetId: 'saved-two' }]);
    expect(vm.presetEditorOpen).toBe(false); expect(vm.notice).toContain('已保存并套用');
  });

  it.each(['failure', 'unknown', 'missing-id'])('reports a saved preset but unconfirmed apply on %s without re-creating it', async failure => {
    const { vm, post } = await fixture(); const draft = presetDraft(vm);
    vm.chatDraft = 'pending-main'; vm.presetEditorOpen = true;
    post.mockImplementationOnce(async () => ({ ok: true, ...(failure === 'missing-id' ? {} : { presetId: 'saved' }) }));
    if (failure === 'unknown') post.mockRejectedValueOnce(new Error('network uncertain'));
    else if (failure === 'failure') post.mockImplementationOnce(async () => ({ ok: false, reason: 'invalid_config' }));
    await vm.savePresetDraft(draft);
    expect(post.mock.calls.filter(([path]) => path === MODEL_PATHS.presetsSave)).toHaveLength(1);
    expect(post.mock.calls.filter(([path]) => path === MODEL_PATHS.service)).toHaveLength(failure === 'missing-id' ? 0 : 1);
    expect(vm.presetEditorOpen).toBe(false); expect(vm.error).toContain('预设已保存，但未确认套用成功');
    expect(vm.chatDraft).toBe('pending-main'); expect(vm.busy).toBe('');
  });

  it('automatically saves a typed child model only against the active connection, not pending child credentials or knobs', async () => {
    const { vm, post } = await fixture();
    vm.subagentForm.mode = 'independent'; vm.subagentForm.baseUrl = 'https://pending.example/v1';
    vm.subagentForm.apiKey = 'fixture-secret'; vm.subagentForm.chatReasoningEffort = 'xhigh'; vm.subagentForm.model = 'typed-child';
    vm.saveSubagentName(); await flush();
    expect(post).toHaveBeenCalledExactlyOnceWith(MODEL_PATHS.service, { subagent: {
      mode: 'shared_service', model: 'typed-child', thinkingMode: 'enabled', reasoningEffort: 'high', maxOutputTokens: 0, timeoutSeconds: 120,
    } });
    expect(vm.subagentForm.mode).toBe('independent'); expect(vm.subagentForm.apiKey).toBe('fixture-secret');
    expect(vm.subagentForm.chatReasoningEffort).toBe('xhigh');
    post.mockClear(); vm.saveSubagentName(); await flush(); expect(post).not.toHaveBeenCalled();
  });

  it('a failed preset save neither applies nor closes the editable draft', async () => {
    const { vm, post } = await fixture(); const draft = presetDraft(vm); vm.presetEditorOpen = true;
    post.mockImplementationOnce(async () => ({ ok: false, reason: 'invalid_config' }));
    await vm.savePresetDraft(draft);
    expect(post).toHaveBeenCalledTimes(1); expect(vm.presetEditorOpen).toBe(true); expect(vm.presetEditorError).toContain('拒绝');
  });

  it('prevents repeated preset creation during save-and-apply and isolates a delayed apply after switching connection', async () => {
    const { vm, post, props } = await fixture(); const draft = presetDraft(vm);
    post.mockImplementationOnce(async () => ({ ok: true, presetId: 'created' }));
    const application = deferred<any>(); post.mockImplementationOnce(() => application.promise);
    const save = vm.savePresetDraft(draft); await flush();
    expect(vm.busy).toBe('preset-apply-saved'); await vm.savePresetDraft(draft); expect(post).toHaveBeenCalledTimes(2);
    props.data = backend('other-main').data; await flush();
    application.resolve({ ok: true }); await save;
    expect(vm.chatDraft).toBe('other-main'); expect(vm.notice).toBe(''); expect(vm.error).toBe('');
  });
});
