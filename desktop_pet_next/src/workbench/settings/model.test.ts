import { describe, expect, it } from 'vitest';
import type { SettingsData } from './data';
import {
  MAX_OUTPUT_TOKEN_LIMIT,
  MODEL_PATHS,
  applyPreset,
  blankVisionDraft,
  clampGeneration,
  createPreset,
  defaultConfigRows,
  deletePreset,
  generationDiffers,
  modelReasonLabel,
  normalizeEndpointUrl,
  sameCredentialEndpoint,
  pickProviderConnectionDraft,
  presetDraftProblem,
  presetDraftPayload,
  readCandidates,
  readModelService,
  saveChatModel,
  saveGeneration,
  saveMainConnection,
  saveModelPatch,
  savePresetFromCurrent,
  saveSubagentModel,
  subagentModelDraft,
  saveVisionModel,
  saveVisionSettings,
  shapeModelService,
  blankSubagentDraft,
  subagentBody,
  subagentDraftProblem,
  subagentModeLabel,
  testModelConnection,
  updatePreset,
  visionDraftProblem,
  type PresetDraft,
  type ProviderView,
  type SubagentDraft,
} from './model';

/** The "follow the main model" half every preset draft needs. */
function inheritSubagent(overrides: Partial<SubagentDraft> = {}): SubagentDraft {
  return {
    mode: 'inherit',
    providerId: '',
    protocol: 'openai',
    baseUrl: '',
    apiKey: '',
    clearApiKey: false,
    model: '',
    chatThinkingMode: '',
    chatReasoningEffort: '',
    chatMaxOutputTokens: 0,
    timeoutSeconds: 120,
    ...overrides,
  };
}

// Shapes below mirror companion_v01/configuration/models/views.py
// public_model_service_snapshot + presets.py public_preset_catalog, copied from
// a live GET /control-center/model-service of the local instance.
const live = {
  ok: true,
  status: 'configured',
  loadStatus: 'ok',
  source: 'local_file',
  providerId: 'openai_compatible',
  protocol: 'openai',
  baseUrl: 'https://opencode.ai/inference/go/v1',
  hasApiKey: true,
  chatModel: 'deepseek-v4.1-flash',
  useForVision: true,
  visionModel: 'deepseek-v4.1-flash',
  visionConfigured: false,
  standaloneVision: false,
  hasVisionApiKey: false,
  visionBaseUrl: '',
  visionApiProtocol: 'openai',
  timeoutSeconds: 120,
  chatThinkingMode: '',
  chatReasoningEffort: '',
  chatMaxOutputTokens: 0,
  subagent: {
    mode: 'inherit',
    providerId: 'openai_compatible',
    protocol: 'openai',
    baseUrl: 'https://opencode.ai/inference/go/v1',
    hasApiKey: false,
    model: 'deepseek-v4.1-flash',
    configured: true,
  },
  providers: [
    { id: 'openai_compatible', label: '其他 OpenAI 兼容服务', protocol: 'openai', baseUrl: '' },
  ],
  presets: [
    {
      id: 'opencode',
      name: 'opencode',
      scope: 'bundle',
      providerId: 'openai_compatible',
      chatModel: 'deepseek-v4.1-flash',
      hasApiKey: true,
    },
    {
      id: 'pinai',
      name: 'pinai-claude',
      scope: 'bundle',
      providerId: 'openai_compatible',
      chatModel: 'claude-opus-5-5',
      hasApiKey: true,
    },
  ],
  activePresetId: 'opencode',
  presetsLoadStatus: 'ok',
};

function fakeData(respond: (path: string, body: Record<string, unknown>) => unknown) {
  const calls: { path: string; body: Record<string, unknown> }[] = [];
  const data: SettingsData = {
    async get<T>(path: string): Promise<T> {
      calls.push({ path, body: {} });
      return respond(path, {}) as T;
    },
    async read<T>(): Promise<T> {
      throw new Error('unexpected open read');
    },
    async post<T>(path: string, body: Record<string, unknown>) {
      calls.push({ path, body });
      return respond(path, body) as T;
    },
  };
  return { calls, data };
}

describe('model service snapshot shaping', () => {
  it('keeps the real values and resolves the provider label', () => {
    const summary = shapeModelService(live);
    expect(summary).toMatchObject({
      available: true,
      status: 'configured',
      providerId: 'openai_compatible',
      providerLabel: '其他 OpenAI 兼容服务',
      chatModel: 'deepseek-v4.1-flash',
      hasApiKey: true,
      useForVision: true,
      standaloneVision: false,
      timeoutSeconds: 120,
    });
  });

  it('marks the active preset instead of guessing by name order', () => {
    const summary = shapeModelService(live);
    expect(summary.activePresetId).toBe('opencode');
    expect(summary.presets.map((preset) => [preset.name, preset.active])).toEqual([
      ['opencode', true],
      ['pinai-claude', false],
    ]);
  });

  it('falls back to the raw provider id when the catalogue has no label', () => {
    const summary = shapeModelService({ ...live, providerId: 'mystery_gateway' });
    expect(summary.providerLabel).toBe('mystery_gateway');
  });

  it('does not invent a subagent block that the backend did not send', () => {
    const raw: Record<string, unknown> = { ...live };
    delete raw.subagent;
    expect(shapeModelService(raw).subagent).toBeNull();
    const rows = defaultConfigRows(shapeModelService(raw));
    expect(rows.find((row) => row.key === 'subagent')).toMatchObject({
      value: '后端未提供',
      tone: 'neutral',
    });
  });

  it('labels unknown subagent modes verbatim', () => {
    expect(subagentModeLabel('inherit')).toBe('跟随主模型');
    expect(subagentModeLabel('__weird__')).toBe('__weird__');
    expect(subagentModeLabel('')).toBe('未提供');
  });
});

describe('three default-configuration rows', () => {
  it('shows actual child models for shared service and inherited summaries', () => {
    const summary = shapeModelService(live);
    summary.subagent = { ...summary.subagent!, mode: 'shared_service', modeLabel: '共用主服务', model: 'child-special' };
    const shared = defaultConfigRows(summary).find((row) => row.key === 'subagent')!;
    expect(shared.value).toBe('child-special');
    expect(shared.detail).toContain('主模型的服务与密钥');
    summary.subagent.model = '';
    expect(defaultConfigRows(summary).find((row) => row.key === 'subagent')!.value).toBe('未配置');
    summary.subagent = { ...summary.subagent, mode: 'inherit', modeLabel: '跟随主模型', model: 'inherited-active' };
    const inherited = defaultConfigRows(summary).find((row) => row.key === 'subagent')!;
    expect(inherited.value).toBe('跟随主模型');
    expect(inherited.detail).toContain('inherited-active');
  });

  it('reports main and vision as configured when key and model are present', () => {
    const rows = defaultConfigRows(shapeModelService(live));
    expect(rows[0]).toMatchObject({ key: 'main', value: 'deepseek-v4.1-flash', tone: 'ok' });
    expect(rows[1]).toMatchObject({ key: 'vision', value: 'deepseek-v4.1-flash', tone: 'ok' });
    expect(rows[1].detail).toContain('共用同一服务');
    expect(rows[2]).toMatchObject({ key: 'subagent', value: '跟随主模型', tone: 'ok' });
  });

  it('warns instead of pretending a keyless configuration is ready', () => {
    const rows = defaultConfigRows(shapeModelService({ ...live, hasApiKey: false }));
    expect(rows[0].tone).toBe('warn');
    expect(rows[0].detail).toContain('没有密钥');
  });

  it('describes a standalone vision service by its own address', () => {
    const rows = defaultConfigRows(
      shapeModelService({
        ...live,
        standaloneVision: true,
        visionModel: 'gpt-vision',
        visionBaseUrl: 'https://vision.example/v1',
        hasVisionApiKey: true,
      }),
    );
    expect(rows[1]).toMatchObject({ value: 'gpt-vision', tone: 'ok' });
    expect(rows[1].detail).toContain('https://vision.example/v1');
  });

  it('says the vision model is off when the configuration does not use one', () => {
    const rows = defaultConfigRows(shapeModelService({ ...live, useForVision: false }));
    expect(rows[1]).toMatchObject({ value: '不用于看图', tone: 'neutral' });
  });

  it('shows an independent subagent model with its own key state', () => {
    const rows = defaultConfigRows(
      shapeModelService({
        ...live,
        subagent: {
          mode: 'independent',
          providerId: 'deepseek',
          model: 'gpt-6.1-sol',
          hasApiKey: true,
          configured: true,
        },
      }),
    );
    expect(rows[2]).toMatchObject({ value: 'gpt-6.1-sol', tone: 'ok' });
    expect(rows[2].detail).toContain('独立配置');
  });
});

describe('writes use the smallest honest body', () => {
  it('applies a preset by id so the backend supplies its own fields and secret', async () => {
    const { calls, data } = fakeData(() => ({ ...live, status: 'configured' }));
    const receipt = await applyPreset(data, 'pinai');
    expect(calls).toHaveLength(1);
    expect(calls[0]).toEqual({ path: MODEL_PATHS.service, body: { presetId: 'pinai' } });
    expect(receipt.ok).toBe(true);
  });

  it('saves only the edited model name and lets the backend keep the connection', async () => {
    const { calls, data } = fakeData(() => ({ ...live, chatModel: 'next-model' }));
    const receipt = await saveChatModel(data, '  next-model  ');
    expect(calls[0]).toEqual({ path: MODEL_PATHS.service, body: { chatModel: 'next-model' } });
    expect(receipt.ok).toBe(true);
  });

  it('saves the vision model separately', async () => {
    const { calls, data } = fakeData(() => live);
    await saveVisionModel(data, 'gpt-vision');
    expect(calls[0]).toEqual({ path: MODEL_PATHS.service, body: { visionModel: 'gpt-vision' } });
  });

  it('reports a rejection with its reason instead of a fake success', async () => {
    const { data } = fakeData(() => ({ ok: false, status: 'forbidden', reason: 'forbidden' }));
    const receipt = await applyPreset(data, 'pinai');
    expect(receipt.ok).toBe(false);
    expect(receipt.message).toContain('没有获得写入授权');
  });

  it('explains a preset that disappeared between read and write', async () => {
    const { data } = fakeData(() => ({ ok: false, status: 'invalid_config', reason: 'model_service_preset_not_found' }));
    const receipt = await applyPreset(data, 'gone');
    expect(receipt.message).toBe('这个预设已经不存在了，刷新后再试。');
  });

  it('keeps an unknown backend reason readable', () => {
    expect(modelReasonLabel('some_new_code')).toBe('some_new_code');
    expect(modelReasonLabel('')).toBe('');
  });
});

describe('candidate probe', () => {
  it('routes subagent candidates and unsaved preset payloads without applying or saving them', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, models: ['child'] }));
    await readCandidates(data, 'subagent');
    await readCandidates(data, 'subagent', { payload: { presetSource: 'new', apiKey: 'draft-key', target: 'vision' } });
    await readCandidates(data, 'main', { payload: { presetSource: 'new', presetId: 'wrong' }, presetId: 'edited' });
    expect(calls).toEqual([
      { path: MODEL_PATHS.candidates, body: { target: 'subagent' } },
      { path: MODEL_PATHS.candidates, body: { presetSource: 'new', apiKey: 'draft-key', target: 'subagent' } },
      { path: MODEL_PATHS.candidates, body: { presetSource: 'new', presetId: 'edited', target: 'main' } },
    ]);
  });

  it('keeps an explicit backend candidate failure even if it contains stale model names', async () => {
    const { data } = fakeData(() => ({ ok: false, reason: 'model_service_api_key_non_ascii', models: ['stale'] }));
    expect(await readCandidates(data, 'subagent')).toMatchObject({ available: false, models: [], reason: expect.stringContaining('非 ASCII') });
  });

  it('builds inherit candidate selection using saved main generation controls, not reset defaults', () => {
    const summary = shapeModelService({ ...live, chatThinkingMode: 'enabled', chatReasoningEffort: 'xhigh', chatMaxOutputTokens: 24576, timeoutSeconds: 300 });
    expect(subagentBody(subagentModelDraft(summary, ' child '))).toEqual({
      mode: 'shared_service', model: 'child', thinkingMode: 'enabled', reasoningEffort: 'xhigh', maxOutputTokens: 24576, timeoutSeconds: 300,
    });
    expect(summary.subagent!.mode).toBe('inherit');
  });

  it('preserves the complete independent child block on model-only save without echoing a secret', async () => {
    const summary = shapeModelService({ ...live, subagent: {
      mode: 'independent', providerId: 'openai_compatible', protocol: 'responses', baseUrl: 'https://child.example/v1',
      hasApiKey: true, model: 'old', thinkingMode: 'disabled', reasoningEffort: 'low', maxOutputTokens: 4096, timeoutSeconds: 80,
    } });
    const { calls, data } = fakeData(() => ({ ok: true }));
    await saveSubagentModel(data, summary, 'new');
    expect(calls[0]).toEqual({ path: MODEL_PATHS.service, body: { subagent: {
      mode: 'independent', providerId: 'openai_compatible', protocol: 'responses', baseUrl: 'https://child.example/v1',
      model: 'new', thinkingMode: 'disabled', reasoningEffort: 'low', maxOutputTokens: 4096, timeoutSeconds: 80,
    } } });
  });

  it('validates child settings before sending a combined save and includes them in a single atomic request', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    await expect(saveModelPatch(data, { chatModel: 'new', subagent: inheritSubagent({ mode: 'independent' }) })).rejects.toThrow('模型名');
    expect(calls).toEqual([]);
    await saveModelPatch(data, { chatModel: 'new', subagent: inheritSubagent({ mode: 'shared_service', model: 'child', chatReasoningEffort: 'high' }) });
    expect(calls).toEqual([{ path: MODEL_PATHS.service, body: { chatModel: 'new', subagent: {
      mode: 'shared_service', model: 'child', thinkingMode: '', reasoningEffort: 'high', maxOutputTokens: 0, timeoutSeconds: 120,
    } } }]);
  });

  it('lists the models the provider actually returned', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'available', models: ['a', 'b'], count: 2 }));
    const result = await readCandidates(data);
    expect(calls[0]).toEqual({ path: MODEL_PATHS.candidates, body: {} });
    expect(result).toMatchObject({ available: true, models: ['a', 'b'] });
  });

  it('reports an empty answer as unavailable so the page keeps the current model', async () => {
    const { data } = fakeData(() => ({ ok: true, status: 'available', models: [] }));
    const result = await readCandidates(data);
    expect(result.available).toBe(false);
    expect(result.reason).toContain('没有返回任何模型名');
  });

  it('turns a thrown probe failure into a reason, not a crash', async () => {
    const data: SettingsData = {
      async get<T>(): Promise<T> {
        throw new Error('unexpected read');
      },
      async read<T>(): Promise<T> {
        throw new Error('unexpected open read');
      },
      async post<T>(): Promise<T> {
        throw new Error('model_service_api_key_non_ascii');
      },
    };
    const result = await readCandidates(data);
    expect(result.available).toBe(false);
    expect(result.reason).toContain('非 ASCII');
  });
});

describe('reading the configuration', () => {
  it('returns the shaped snapshot on success', async () => {
    const { calls, data } = fakeData(() => live);
    const summary = await readModelService(data);
    expect(calls[0].path).toBe(MODEL_PATHS.service);
    expect(summary.available).toBe(true);
    expect(summary.chatModel).toBe('deepseek-v4.1-flash');
  });

  it('reports a failed read as unavailable with no fabricated numbers', async () => {
    const data: SettingsData = {
      async get<T>(): Promise<T> {
        throw new Error('请求失败（HTTP 500）');
      },
      async read<T>(): Promise<T> {
        throw new Error('unexpected open read');
      },
      async post<T>(): Promise<T> {
        throw new Error('unexpected write');
      },
    };
    const summary = await readModelService(data);
    expect(summary.available).toBe(false);
    expect(summary.reason).toBe('请求失败（HTTP 500）');
    expect(summary.chatModel).toBe('');
    expect(summary.presets).toEqual([]);
  });

  it('never softens a broken preset catalog into an empty "no presets" claim', () => {
    const summary = shapeModelService({ ...live, presets: [], presetsLoadStatus: 'invalid_config' });
    expect(summary.presets).toEqual([]);
    expect(summary.presetsLoadStatus).toBe('invalid_config');
  });
});

describe('generation knobs', () => {
  it('reads the stored thinking mode, effort and output budget', () => {
    const summary = shapeModelService({
      ...live,
      chatThinkingMode: 'enabled',
      chatReasoningEffort: 'high',
      chatMaxOutputTokens: 8192,
    });
    expect(summary).toMatchObject({
      chatThinkingMode: 'enabled',
      chatReasoningEffort: 'high',
      chatMaxOutputTokens: 8192,
    });
  });

  it('shows unset values as following the system default', () => {
    const rows = defaultConfigRows(shapeModelService(live));
    const row = rows.find((item) => item.key === 'generation');
    expect(row?.value).toContain('跟默认');
    expect(row?.detail).toContain('默认值');
  });

  it('clamps numbers to the bounds the backend accepts', () => {
    expect(
      clampGeneration({
        chatThinkingMode: 'auto',
        chatReasoningEffort: 'max',
        chatMaxOutputTokens: 999999,
        timeoutSeconds: 1,
      }),
    ).toEqual({
      chatThinkingMode: 'auto',
      chatReasoningEffort: 'max',
      chatMaxOutputTokens: MAX_OUTPUT_TOKEN_LIMIT,
      timeoutSeconds: 5,
    });
    expect(
      clampGeneration({
        chatThinkingMode: '',
        chatReasoningEffort: '',
        chatMaxOutputTokens: -5,
        timeoutSeconds: 900,
      }),
    ).toMatchObject({ chatMaxOutputTokens: 0, timeoutSeconds: 600 });
  });

  it('reports no change when the draft matches what is stored', () => {
    const summary = shapeModelService(live);
    expect(
      generationDiffers(summary, {
        chatThinkingMode: '',
        chatReasoningEffort: '',
        chatMaxOutputTokens: 0,
        timeoutSeconds: 120,
      }),
    ).toBe(false);
    expect(
      generationDiffers(summary, {
        chatThinkingMode: 'enabled',
        chatReasoningEffort: '',
        chatMaxOutputTokens: 0,
        timeoutSeconds: 120,
      }),
    ).toBe(true);
  });

  it('sends only the four knobs so the connection and key stay untouched', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'configured', message: '已保存' }));
    const receipt = await saveGeneration(data, {
      chatThinkingMode: 'enabled',
      chatReasoningEffort: 'high',
      chatMaxOutputTokens: 4096,
      timeoutSeconds: 90,
    });
    expect(calls).toEqual([
      {
        path: MODEL_PATHS.service,
        body: {
          chatThinkingMode: 'enabled',
          chatReasoningEffort: 'high',
          chatMaxOutputTokens: 4096,
          timeoutSeconds: 90,
        },
      },
    ]);
    expect(receipt.ok).toBe(true);
  });
});

describe('preset writes', () => {
  it('saves the current configuration under a name and reports the new id', async () => {
    const { calls, data } = fakeData(() => ({
      ok: true,
      status: 'saved',
      presetId: 'new-id',
      message: '预设已保存；应用配置后才切换当前模型。',
    }));
    const receipt = await savePresetFromCurrent(data, '  轻量档  ');
    expect(calls[0]).toEqual({ path: MODEL_PATHS.presetsSave, body: { presetName: '轻量档' } });
    expect(receipt).toMatchObject({ ok: true, presetId: 'new-id' });
  });

  it('refuses to write a preset without a name', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    await expect(savePresetFromCurrent(data, '   ')).rejects.toThrow('起个名字');
    expect(calls).toEqual([]);
  });

  it('deletes by id and repeats a backend refusal in plain words', async () => {
    const { calls, data } = fakeData(() => ({
      ok: false,
      status: 'invalid_config',
      reason: 'model_service_preset_not_found',
    }));
    const receipt = await deletePreset(data, 'gone');
    expect(calls[0]).toEqual({ path: MODEL_PATHS.presetsDelete, body: { presetId: 'gone' } });
    expect(receipt.ok).toBe(false);
    expect(receipt.message).toContain('已经不存在');
  });
});

describe('new preset dialog', () => {
  const openai: ProviderView = {
    id: 'openai',
    label: 'OpenAI',
    protocol: 'openai',
    baseUrl: 'https://api.openai.com/v1',
    apiKeyRequired: true,
    description: 'OpenAI 官方接口。',
  };
  const ollama: ProviderView = {
    id: 'ollama',
    label: 'Ollama 本地模型',
    protocol: 'ollama',
    baseUrl: 'http://127.0.0.1:11434',
    apiKeyRequired: false,
    description: '本机 Ollama 的 OpenAI 兼容接口。',
  };
  const filled: PresetDraft = {
    name: '官方 DeepSeek',
    providerId: 'openai',
    protocol: 'openai',
    baseUrl: 'https://api.openai.com/v1',
    apiKey: 'sk-test',
    chatModel: 'gpt-5',
    chatThinkingMode: 'auto',
    chatReasoningEffort: 'low',
    chatMaxOutputTokens: 4096,
    timeoutSeconds: 90,
    vision: blankVisionDraft(),
    subagent: inheritSubagent(),
  };

  it('keeps the provider list the backend sent', () => {
    const summary = shapeModelService({
      ...live,
      providers: [
        { id: 'openai', label: 'OpenAI', protocol: 'openai', baseUrl: 'https://api.openai.com/v1', apiKeyRequired: true, description: 'OpenAI 官方接口。' },
        { id: 'ollama', label: 'Ollama 本地模型', protocol: 'ollama', baseUrl: 'http://127.0.0.1:11434', apiKeyRequired: false, description: '本机。' },
      ],
    });
    expect(summary.providers).toEqual([openai, { ...ollama, description: '本机。' }]);
  });

  it('marks a new preset with presetSource so nothing is inherited from the live config', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'saved', presetId: 'p9', message: '预设已保存' }));
    const receipt = await createPreset(data, filled, openai);
    expect(calls[0]).toEqual({
      path: MODEL_PATHS.presetsSave,
      body: {
        presetSource: 'new',
        presetName: '官方 DeepSeek',
        providerId: 'openai',
        protocol: 'openai',
        baseUrl: 'https://api.openai.com/v1',
        chatModel: 'gpt-5',
        chatThinkingMode: 'auto',
        chatReasoningEffort: 'low',
        chatMaxOutputTokens: 4096,
        timeoutSeconds: 90,
        useForVision: true,
        standaloneVision: false,
        visionModel: '',
        subagent: { mode: 'inherit' },
        apiKey: 'sk-test',
      },
    });
    expect(receipt).toMatchObject({ ok: true, presetId: 'p9' });
  });

  it('leaves the key out instead of sending an empty string', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'saved', presetId: 'p9', message: '预设已保存' }));
    await createPreset(data, { ...filled, apiKey: '  ' }, ollama);
    expect(calls[0].body).not.toHaveProperty('apiKey');
  });

  it('clamps the numbers before they leave the desk', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'saved', presetId: 'p9', message: '预设已保存' }));
    await createPreset(data, { ...filled, chatMaxOutputTokens: 999999, timeoutSeconds: 1 }, openai);
    expect(calls[0].body).toMatchObject({ chatMaxOutputTokens: MAX_OUTPUT_TOKEN_LIMIT, timeoutSeconds: 5 });
  });

  it('states the first thing missing and sends nothing', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    expect(presetDraftProblem({ ...filled, name: '   ' }, openai)).toContain('起个名字');
    expect(presetDraftProblem({ ...filled, baseUrl: '' }, openai)).toContain('接口地址');
    expect(presetDraftProblem({ ...filled, chatModel: '' }, openai)).toContain('模型名');
    expect(presetDraftProblem({ ...filled, apiKey: '' }, openai)).toContain('不会沿用当前配置');
    expect(presetDraftProblem({ ...filled, apiKey: '' }, ollama)).toBe('');
    await expect(createPreset(data, { ...filled, apiKey: '' }, openai)).rejects.toThrow('不会沿用当前配置');
    expect(calls).toEqual([]);
  });
});

describe('editing a saved preset', () => {
  const provider: ProviderView = {
    id: 'openai_compatible',
    label: '其他 OpenAI 兼容服务',
    protocol: 'openai',
    baseUrl: '',
    apiKeyRequired: true,
    description: '',
  };
  const draft: PresetDraft = {
    name: 'opencode',
    providerId: 'openai_compatible',
    protocol: 'openai',
    baseUrl: 'https://opencode.ai/inference/go/v1',
    apiKey: '',
    chatModel: 'deepseek-v4.1-flash',
    chatThinkingMode: '',
    chatReasoningEffort: '',
    chatMaxOutputTokens: 0,
    timeoutSeconds: 120,
    vision: blankVisionDraft(),
    subagent: inheritSubagent(),
  };

  it('keys the body by presetId so the backend edits that preset', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'saved', presetId: 'p1', message: '预设已保存' }));
    const receipt = await updatePreset(data, 'p1', { ...draft, chatModel: 'new-model' }, provider, {
      keyStored: true,
      originalBaseUrl: draft.baseUrl,
    });
    expect(calls[0]).toEqual({
      path: MODEL_PATHS.presetsSave,
      body: {
        presetId: 'p1',
        presetName: 'opencode',
        providerId: 'openai_compatible',
        protocol: 'openai',
        baseUrl: 'https://opencode.ai/inference/go/v1',
        chatModel: 'new-model',
        chatThinkingMode: '',
        chatReasoningEffort: '',
        chatMaxOutputTokens: 0,
        timeoutSeconds: 120,
        useForVision: true,
        standaloneVision: false,
        visionModel: '',
        subagent: { mode: 'inherit' },
      },
    });
    expect(calls[0].body).not.toHaveProperty('presetSource');
    expect(receipt).toMatchObject({ ok: true, presetId: 'p1' });
  });

  it('keeps the stored key while the address is unchanged', () => {
    expect(presetDraftProblem(draft, provider, { keyStored: true, originalBaseUrl: draft.baseUrl })).toBe('');
  });

  it('asks for a new key when the address changed, because the old one cannot follow', () => {
    expect(
      presetDraftProblem({ ...draft, baseUrl: 'https://other.example/v1' }, provider, {
        keyStored: true,
        originalBaseUrl: draft.baseUrl,
      }),
    ).toContain('换了接口地址');
  });

  it('refuses to edit without an id', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    await expect(updatePreset(data, '  ', draft, provider)).rejects.toThrow('缺少预设编号');
    expect(calls).toEqual([]);
  });

  it('always sends the subagent block so "follow the main model" overwrites a previous one', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'saved', presetId: 'p1', message: '预设已保存' }));
    await updatePreset(data, 'p1', draft, provider, { keyStored: true, originalBaseUrl: draft.baseUrl });
    expect(calls[0].body).toMatchObject({ subagent: { mode: 'inherit' } });
  });

  it('sends the independent subagent connection with its own key', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'saved', presetId: 'p1', message: '预设已保存' }));
    const sub = inheritSubagent({
      mode: 'independent',
      providerId: 'openai_compatible',
      protocol: 'openai',
      baseUrl: 'https://sub.example/v1',
      apiKey: 'sk-sub',
      model: 'sub-model',
      chatThinkingMode: 'auto',
      chatReasoningEffort: 'high',
      chatMaxOutputTokens: 2048,
      timeoutSeconds: 60,
    });
    await updatePreset(data, 'p1', { ...draft, subagent: sub }, provider, {
      keyStored: true,
      originalBaseUrl: draft.baseUrl,
    });
    expect(calls[0].body).toMatchObject({
      subagent: {
        mode: 'independent',
        providerId: 'openai_compatible',
        protocol: 'openai',
        baseUrl: 'https://sub.example/v1',
        model: 'sub-model',
        thinkingMode: 'auto',
        reasoningEffort: 'high',
        maxOutputTokens: 2048,
        timeoutSeconds: 60,
        apiKey: 'sk-sub',
      },
    });
  });

  it('carries the preset connection and generation fields into the page', () => {
    const summary = shapeModelService({
      ...live,
      presets: [
        {
          id: 'p-custom',
          name: 'opencode',
          scope: 'bundle',
          providerId: 'openai_compatible',
          protocol: 'openai',
          baseUrl: 'https://opencode.ai/inference/go/v1',
          chatModel: 'deepseek-v4.1-flash',
          chatThinkingMode: 'auto',
          chatReasoningEffort: 'low',
          chatMaxOutputTokens: 4096,
          timeoutSeconds: 90,
          hasApiKey: true,
        },
      ],
    });
    expect(summary.presets[0]).toMatchObject({
      protocol: 'openai',
      baseUrl: 'https://opencode.ai/inference/go/v1',
      chatThinkingMode: 'auto',
      chatReasoningEffort: 'low',
      chatMaxOutputTokens: 4096,
      timeoutSeconds: 90,
      hasApiKey: true,
      active: false,
    });
  });
});

describe('active connection, vision config, and connection testing', () => {
  it('saves main connection fields and optional key flags without touching unrelated settings', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'configured', message: '已保存' }));
    const receipt = await saveMainConnection(data, {
      providerId: 'openai_compatible',
      protocol: 'anthropic',
      baseUrl: 'https://api.example.com/v1',
      chatModel: 'claude-sonnet',
      apiKey: 'sk-new',
      clearApiKey: false,
    });
    expect(receipt.ok).toBe(true);
    expect(calls[0]).toEqual({
      path: MODEL_PATHS.service,
      body: {
        providerId: 'openai_compatible',
        protocol: 'anthropic',
        baseUrl: 'https://api.example.com/v1',
        chatModel: 'claude-sonnet',
        apiKey: 'sk-new',
      },
    });
  });

  it('guards standalone vision URL and model while keeping key across protocol changes on the same URL', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'configured', message: '已保存' }));
    const standalone = blankVisionDraft({
      useForVision: true,
      standaloneVision: true,
      visionApiProtocol: 'openai',
      visionBaseUrl: 'https://vision.example/v1',
      visionModel: 'gpt-4o',
    });
    expect(visionDraftProblem(standalone, {})).toContain('视觉 API Key');
    expect(
      visionDraftProblem(standalone, {
        visionKeyStored: true,
        originalVisionBaseUrl: 'https://vision.example/v1',
        originalVisionProtocol: 'openai',
      }),
    ).toBe('');
    expect(
      visionDraftProblem(
        { ...standalone, visionApiProtocol: 'gemini' },
        {
          visionKeyStored: true,
          originalVisionBaseUrl: 'https://vision.example/v1',
          originalVisionProtocol: 'openai',
        },
      ),
    ).toBe('');
    expect(
      visionDraftProblem(
        { ...standalone, visionBaseUrl: 'https://other-vision.example/v1' },
        {
          visionKeyStored: true,
          originalVisionBaseUrl: 'https://vision.example/v1',
          originalVisionProtocol: 'openai',
        },
      ),
    ).toContain('换了独立视觉服务');
    await saveVisionSettings(data, { ...standalone, visionApiKey: 'sk-vis' }, {});
    expect(calls[0]).toEqual({
      path: MODEL_PATHS.service,
      body: {
        useForVision: true,
        standaloneVision: true,
        visionModel: 'gpt-4o',
        visionApiProtocol: 'openai',
        visionBaseUrl: 'https://vision.example/v1',
        visionApiKey: 'sk-vis',
      },
    });
  });

  it('posts /control-center/model-service/test for active targets and draft payloads', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'connected', message: 'pong' }));
    const activeRes = await testModelConnection(data, 'vision');
    expect(activeRes).toEqual({ ok: true, status: 'connected', message: 'pong' });
    expect(calls[0]).toEqual({ path: MODEL_PATHS.test, body: { target: 'vision' } });

    const draftPayload = presetDraftPayload({
      name: 'test-preset',
      providerId: 'openai_compatible',
      protocol: 'openai',
      baseUrl: 'https://example.com/v1',
      apiKey: 'sk-p',
      chatModel: 'm1',
      chatThinkingMode: '',
      chatReasoningEffort: '',
      chatMaxOutputTokens: 0,
      timeoutSeconds: 120,
      vision: blankVisionDraft({ useForVision: true, standaloneVision: true, visionBaseUrl: 'https://vis/v1', visionModel: 'vl', visionApiProtocol: 'openai' }),
      subagent: inheritSubagent(),
    });
    await testModelConnection(data, 'subagent', { presetId: 'p1', payload: draftPayload });
    expect(calls[1]).toEqual({
      path: MODEL_PATHS.test,
      body: { ...draftPayload, target: 'subagent', presetId: 'p1' },
    });
  });

  it('preserves existing URL and protocol when switching provider templates and supports combined patch saves', async () => {
    const compatible: ProviderView = {
      id: 'openai_compatible',
      label: '其他 OpenAI 兼容服务',
      protocol: 'openai',
      baseUrl: '',
      apiKeyRequired: true,
      description: '',
    };
    const anthropic: ProviderView = {
      id: 'anthropic',
      label: 'Anthropic Claude',
      protocol: 'anthropic',
      baseUrl: 'https://api.anthropic.com',
      apiKeyRequired: true,
      description: '',
    };
    const first = pickProviderConnectionDraft(
      { providerId: 'openai_compatible', protocol: 'openai', baseUrl: '' },
      anthropic,
      'anthropic',
      { autoBaseUrl: '', protocolTouched: false },
    );
    expect(first.baseUrl).toBe('https://api.anthropic.com');
    expect(first.protocol).toBe('anthropic');

    const switchedToCompat = pickProviderConnectionDraft(
      { providerId: 'pinai', protocol: 'responses', baseUrl: 'https://relay.example/v1' },
      compatible,
      'openai_compatible',
      { autoBaseUrl: '', protocolTouched: true },
    );
    expect(switchedToCompat.baseUrl).toBe('https://relay.example/v1');
    expect(switchedToCompat.protocol).toBe('responses');

    expect(normalizeEndpointUrl('https://relay.example/v1/chat/completions')).toBe('https://relay.example/v1');

    const { calls, data } = fakeData(() => ({ ok: true, status: 'configured', message: '已保存' }));
    await saveModelPatch(data, {
      chatModel: 'claude-opus-4-6',
      visionModel: 'gemini-3-flash',
      generation: {
        chatThinkingMode: 'enabled',
        chatReasoningEffort: 'high',
        chatMaxOutputTokens: 8192,
        timeoutSeconds: 180,
      },
    });
    expect(calls[0]).toEqual({
      path: MODEL_PATHS.service,
      body: {
        chatModel: 'claude-opus-4-6',
        visionModel: 'gemini-3-flash',
        chatThinkingMode: 'enabled',
        chatReasoningEffort: 'high',
        chatMaxOutputTokens: 8192,
        timeoutSeconds: 180,
      },
    });

    await readCandidates(data, 'vision');
    expect(calls[1]).toEqual({ path: MODEL_PATHS.candidates, body: { target: 'vision' } });
  });
});

describe('subagent drafts', () => {
  it('retains identical full endpoint URLs across protocol changes without merging other destinations', () => {
    const original = 'https://gateway.example/v1/messages';
    expect(sameCredentialEndpoint(original, 'responses', original, 'anthropic')).toBe(true);
    expect(sameCredentialEndpoint('https://gateway.example/v1', 'responses', original, 'anthropic')).toBe(true);
    expect(sameCredentialEndpoint(original, 'responses', 'https://gateway.example/v1', 'responses')).toBe(false);
    expect(sameCredentialEndpoint('https://anthropic.example/v1', 'responses', 'https://anthropic.example/v1/messages', 'auto')).toBe(true);
    expect(sameCredentialEndpoint('https://relay.example/claude/v1', 'responses', 'https://relay.example/claude/v1/messages', '')).toBe(true);
    expect(sameCredentialEndpoint('https://anthropic.example/v1', 'responses', 'https://anthropic.example/v1/messages', 'responses')).toBe(false);
    for (const other of ['', 'http://gateway.example/v1/messages', 'https://other.example/v1/messages',
      'https://gateway.example:8443/v1/messages', 'https://gateway.example/other/messages', original + '?route=other']) {
      expect(sameCredentialEndpoint(other, 'responses', original, 'anthropic')).toBe(false);
    }
    const draft = inheritSubagent({ mode: 'independent', providerId: 'openai_compatible', protocol: 'responses', baseUrl: original, model: 'child' });
    const provider: ProviderView = { id: 'openai_compatible', label: '兼容服务', protocol: 'openai', baseUrl: '', apiKeyRequired: true, description: '' };
    expect(subagentDraftProblem(draft, provider, { subagentKeyStored: true, subagentOriginalBaseUrl: original, subagentOriginalProtocol: 'anthropic' })).toBe('');
    expect(subagentDraftProblem({ ...draft, baseUrl: 'https://gateway.example/v1' }, provider,
      { subagentKeyStored: true, subagentOriginalBaseUrl: original, subagentOriginalProtocol: 'anthropic' })).toBe('');
  });
  const provider: ProviderView = {
    id: 'openai_compatible',
    label: '其他 OpenAI 兼容服务',
    protocol: 'openai',
    baseUrl: '',
    apiKeyRequired: true,
    description: '',
  };
  const localProvider: ProviderView = {
    id: 'ollama',
    label: 'Ollama 本地模型',
    protocol: 'ollama',
    baseUrl: 'http://127.0.0.1:11434',
    apiKeyRequired: false,
    description: '',
  };

  it('starts from the stored block, and from "inherit" when there is none', () => {
    expect(blankSubagentDraft(null, [localProvider]).mode).toBe('inherit');
    const stored = blankSubagentDraft(
      {
        mode: 'shared_service',
        modeLabel: '共用主模型服务',
        providerId: 'openai_compatible',
        protocol: 'openai',
        baseUrl: 'https://sub.example/v1',
        model: 'sub-model',
        thinkingMode: 'auto',
        reasoningEffort: 'low',
        maxOutputTokens: 2048,
        timeoutSeconds: 45,
        configured: true,
        hasApiKey: true,
      },
      [localProvider],
    );
    expect(stored).toMatchObject({
      mode: 'shared_service',
      model: 'sub-model',
      chatThinkingMode: 'auto',
      chatReasoningEffort: 'low',
      chatMaxOutputTokens: 2048,
      timeoutSeconds: 45,
      // Never echo a secret back into the form.
      apiKey: '',
    });
  });

  it('sends nothing but the mode when the subagent follows the main model', () => {
    expect(subagentBody(inheritSubagent())).toEqual({ mode: 'inherit' });
  });

  it('leaves the connection out under shared_service, which reuses the main one', () => {
    const body = subagentBody(inheritSubagent({ mode: 'shared_service', model: 'sub-model' }));
    expect(body).toEqual({
      mode: 'shared_service',
      model: 'sub-model',
      thinkingMode: '',
      reasoningEffort: '',
      maxOutputTokens: 0,
      timeoutSeconds: 120,
    });
    expect(body).not.toHaveProperty('baseUrl');
    expect(body).not.toHaveProperty('apiKey');
  });

  it('clamps the subagent numbers the same way as the main ones', () => {
    const body = subagentBody(
      inheritSubagent({ mode: 'shared_service', model: 'sub-model', chatMaxOutputTokens: 999999, timeoutSeconds: 1 }),
    );
    expect(body).toMatchObject({ maxOutputTokens: MAX_OUTPUT_TOKEN_LIMIT, timeoutSeconds: 5 });
  });

  it('asks for the minimum each mode needs and nothing more', () => {
    expect(subagentDraftProblem(inheritSubagent(), provider)).toBe('');
    expect(subagentDraftProblem(inheritSubagent({ mode: 'shared_service' }), provider)).toContain('指定模型名');
    const independent = inheritSubagent({
      mode: 'independent',
      providerId: 'openai_compatible',
      baseUrl: 'https://sub.example/v1',
      model: 'sub-model',
    });
    expect(subagentDraftProblem(independent, provider)).toContain('子代理密钥');
    expect(subagentDraftProblem(independent, localProvider)).toBe('');
    expect(
      subagentDraftProblem({ ...independent, apiKey: 'sk' }, provider, {
        subagentKeyStored: true,
        subagentOriginalBaseUrl: 'https://other.example/v1',
      }),
    ).toBe('');
    expect(
      subagentDraftProblem(
        { ...independent, baseUrl: 'https://changed.example/v1' },
        provider,
        { subagentKeyStored: true, subagentOriginalBaseUrl: 'https://sub.example/v1' },
      ),
    ).toContain('换了子代理的接口地址');
  });

  it('lets an existing subagent key be dropped on purpose', () => {
    const independent = inheritSubagent({
      mode: 'independent',
      providerId: 'openai_compatible',
      baseUrl: 'https://sub.example/v1',
      model: 'sub-model',
      clearApiKey: true,
    });
    expect(subagentDraftProblem(independent, provider, { subagentKeyStored: true })).toBe('');
    expect(subagentBody(independent)).toMatchObject({ clearApiKey: true });
  });
});
