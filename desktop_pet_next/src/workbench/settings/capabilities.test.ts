import { describe, expect, it } from 'vitest';
import {
  CAPABILITY_PATHS,
  SAVED_EXPOSURE_MODES,
  WRITABLE_APPROVAL_FAMILIES,
  approvalModeLabel,
  buildConclusion,
  changeMcpServer,
  decideApprovalRequest,
  exposureModeLabel,
  exposureQuery,
  MCP_LIFECYCLE_ACTIONS,
  modeCount,
  pluginSkills,
  profileQuery,
  readApprovalPolicy,
  readApprovalRequests,
  readBackendSnapshot,
  readExposure,
  readMcpServers,
  readModelSummary,
  readPlugins,
  readToolInventory,
  reasonLabel,
  restartPluginRuntime,
  saveApprovalFamilyMode,
  saveToolExposure,
  setPluginEnabled,
  checkProviderHealth,
  discardPluginStage,
  discoverMcpServer,
  installPluginStage,
  readCapabilityProviders,
  readPluginConnection,
  readPluginManagement,
  readPluginMarket,
  readSkillsCatalog,
  readWorkflows,
  removeMcpServer,
  rollbackPlugin,
  saveMcpServerConfig,
  savePluginConnection,
  saveProviderConfig,
  saveWorkflowConfig,
  stageMarketPlugin,
  stagePluginSource,
  stagePluginWheel,
  uninstallPlugin,
  validateWorkflowConfig,
} from './capabilities';

// Payload shapes below mirror the real routes: control_center.py snapshot,
// capabilities_runtime/{approval,mcp,catalog}.py and plugins inventory.public_snapshot.

const snapshot = {
  ok: true,
  status: 'available',
  runtime: {
    health: {
      status: 'ok',
      pid: 4321,
      python: 'C:/Python311/python.exe',
      yt_dlp: true,
      contracts: { desktop_pet: { version: 'v2', streaming_tts: true } },
    },
    diagnostics: {
      status: 'ok',
      capabilities: {
        declared: ['chat'],
        effective_modules: ['core', 'memory'],
        tool_layers: ['chat', 'trace'],
        tool_names: ['browser_page', 'run_command'],
      },
    },
  },
};

describe('backend snapshot and tool inventory', () => {
  it('reads health and the real tool selection without inventing fields', () => {
    const backend = readBackendSnapshot(snapshot);
    expect(backend).toMatchObject({ available: true, status: 'ok', pid: 4321, streamingTts: true });

    const inventory = readToolInventory(snapshot);
    expect(inventory.available).toBe(true);
    expect(inventory.tools).toEqual(['browser_page', 'run_command']);
    expect(inventory.modules).toEqual(['core', 'memory']);
    expect(inventory.layers).toEqual(['chat', 'trace']);
    expect(inventory.declared).toEqual(['chat']);
  });

  it('reports a failed runtime field instead of a healthy default', () => {
    const failed = {
      ok: true,
      runtime: {
        health: { ok: false, status: 'unavailable', error: 'placeholder' },
        diagnostics: { ok: false, status: 'unavailable', error: 'provider-failed' },
      },
    };
    expect(readBackendSnapshot(failed)).toMatchObject({ available: false, reason: 'placeholder', pid: null });
    const inventory = readToolInventory(failed);
    expect(inventory.available).toBe(false);
    expect(inventory.reason).toBe('provider-failed');
    expect(inventory.tools).toEqual([]);
  });

  it('treats an empty diagnostics payload as unavailable, not as zero tools', () => {
    const empty = readToolInventory({ ok: true, runtime: { diagnostics: { capabilities: {} } } });
    expect(empty.available).toBe(false);
    expect(empty.reason).toBe('diagnostics_capabilities_missing');
  });
});

describe('model service', () => {
  it('keeps the reported chat model and provider', () => {
    const model = readModelSummary({ ok: true, status: 'configured', providerId: 'deepseek', protocol: 'openai', chatModel: 'deepseek-chat' });
    expect(model).toMatchObject({ available: true, chatModel: 'deepseek-chat', providerId: 'deepseek' });
  });

  it('marks missing configuration as unavailable', () => {
    const model = readModelSummary({ ok: true, status: 'missing_config', chatModel: '' });
    expect(model.available).toBe(false);
    expect(model.chatModel).toBe('');
  });
});

describe('plugin catalog', () => {
  const payload = {
    ok: true,
    status: 'ready',
    plugins: [
      {
        plugin_id: 'bilibili',
        version: '1.2.0',
        source: 'bundled',
        enabled: true,
        runtime_status: 'ready',
        surfaces: ['desktop', 'qq'],
        contributions: { capabilities: ['video.read'], commands: ['/bv'], skills: ['bilibili-leisure'], hooks: [], background_services: [] },
        pending_activation: false,
        declared_only: false,
      },
      { version: '0.0.0' },
    ],
  };

  it('keeps only entries with a real plugin id', () => {
    const plugins = readPlugins(payload);
    expect(plugins.available).toBe(true);
    expect(plugins.plugins).toHaveLength(1);
    expect(plugins.plugins[0]).toMatchObject({
      id: 'bilibili',
      version: '1.2.0',
      enabled: true,
      runtimeStatus: 'ready',
      surfaces: ['desktop', 'qq'],
    });
    expect(plugins.plugins[0].contributions.skills).toEqual(['bilibili-leisure']);
  });

  it('deduplicates plugin-provided skills across plugins', () => {
    const list = readPlugins({
      ok: true,
      plugins: [
        { plugin_id: 'a', contributions: { skills: ['shared', 'only-a'] } },
        { plugin_id: 'b', contributions: { skills: ['shared', 'only-b'] } },
      ],
    }).plugins;
    expect(pluginSkills(list)).toEqual(['only-a', 'only-b', 'shared']);
  });
});

describe('mcp servers', () => {
  it('reads server rows and their real status', () => {
    const payload = {
      ok: true,
      mcpServers: [
        {
          serverId: 'anysearch',
          name: 'Anysearch',
          status: 'ready',
          reason: '',
          transport: 'stdio',
          toolCount: 4,
          enabled: true,
          configured: true,
          lastDiscovery: { status: 'ready', toolCount: 4 },
        },
        { name: 'no id' },
      ],
    };
    const mcp = readMcpServers(payload);
    expect(mcp.available).toBe(true);
    expect(mcp.servers).toHaveLength(1);
    expect(mcp.servers[0]).toMatchObject({ serverId: 'anysearch', name: 'Anysearch', toolCount: 4, discoveryStatus: 'ready' });
  });

  it('falls back to the server id when a display name is absent', () => {
    const mcp = readMcpServers({ ok: true, mcpServers: [{ serverId: 'x' }] });
    expect(mcp.servers[0].name).toBe('x');
    expect(mcp.servers[0].toolCount).toBeNull();
  });
});

describe('approval policy and requests', () => {
  it('keeps both families with their modes and options', () => {
    const policy = readApprovalPolicy({
      ok: true,
      approvalPolicy: {
        families: [
          {
            id: 'ops',
            label: '本机与外部操作',
            summary: 'Shell、浏览器交互。',
            mode: 'ask_each_time',
            availableModes: [
              { id: 'trusted_auto_allow', label: '直接允许', summary: '无需逐次确认。' },
              { id: 'ask_each_time', label: '每次询问', summary: '创建审批请求后再执行。' },
              { id: 'disabled', label: '关闭', summary: '不允许执行这类动作。' },
            ],
          },
          { id: 'extensions', mode: 'trusted_auto_allow' },
        ],
        updatedAt: '2026-11-10T12:00:00Z',
      },
    });
    expect(policy.available).toBe(true);
    expect(policy.families.map((family) => family.modeLabel)).toEqual(['每次询问', '直接允许']);
    expect(policy.families[0].availableModes).toHaveLength(3);
    expect(policy.families[1].availableModes).toEqual([]);
    expect(policy.updatedAt).toBe('2026-11-10T12:00:00Z');
  });

  it('reports a policy payload without families as unavailable', () => {
    const policy = readApprovalPolicy({ ok: true, approvalPolicy: {} });
    expect(policy.available).toBe(false);
    expect(policy.reason).toBe('approval_policy_unavailable');
  });

  it('keeps pendingCount numeric only when the backend sent one', () => {
    const withCount = readApprovalRequests({
      ok: true,
      pendingCount: 2,
      approvalRequests: [{ requestId: 'req_1', title: '写入文件', risk: 'high', capabilityId: 'tool.write_file' }],
    });
    expect(withCount.pendingCount).toBe(2);
    expect(withCount.requests[0]).toMatchObject({ requestId: 'req_1', capabilityId: 'tool.write_file' });

    const withoutCount = readApprovalRequests({ ok: true, approvalRequests: [] });
    expect(withoutCount.pendingCount).toBeNull();
  });
});

describe('tool exposure', () => {
  const payload = {
    ok: true,
    status: 'immediate',
    backend: 'memcore',
    tools: [
      { id: 'browser_page', name: 'Browser Page', source: '宿主工具', targetMode: 'resident', currentMode: 'resident', pending: false },
      { id: 'run_command', name: 'Run Command', source: '宿主工具', targetMode: 'on_demand', currentMode: 'on_demand', pending: true, pendingReason: 'next_rebuild' },
      { id: 'mcp.anysearch.search', currentMode: 'catalog_only' },
    ],
  };

  it('counts the current mode per tool and keeps pending separately', () => {
    const exposure = readExposure(payload);
    expect(exposure.available).toBe(true);
    expect(exposure.tools).toHaveLength(3);
    expect(modeCount(exposure, 'resident')).toBe(1);
    expect(modeCount(exposure, 'on_demand')).toBe(1);
    expect(modeCount(exposure, 'catalog_only')).toBe(1);
    expect(modeCount(exposure, 'not_published')).toBe(0);
    expect(exposure.pendingCount).toBe(1);
  });

  it('keeps the backend reason when the scope was refused', () => {
    const exposure = readExposure({ ok: false, status: 'unavailable', reason: 'tool_exposure_scope_required', tools: [] });
    expect(exposure.available).toBe(false);
    expect(exposure.reason).toBe('tool_exposure_scope_required');
    expect(reasonLabel(exposure.reason)).toContain('角色包');
  });

  it('keeps the CAS revision so a write can prove which version it edited', () => {
    const withRevision = readExposure({ ...payload, preferences: { revision: 'abc123', toolModes: {} } });
    expect(withRevision.revision).toBe('abc123');
    // A payload without preferences must not invent a revision.
    expect(readExposure(payload).revision).toBe('');
  });
});

describe('settings writes', () => {
  const scope = { user_id: 's', real_user_id: 'p', character_pack_id: 'akane_v1', client_mode: 'desktop_pet' };

  function fakeData(respond: (path: string, body: Record<string, unknown>) => unknown) {
    const calls: { path: string; body: Record<string, unknown>; query: Record<string, unknown> }[] = [];
    return {
      calls,
      data: {
        async get<T>(): Promise<T> {
          throw new Error('unexpected read');
        },
        async read<T>(): Promise<T> {
          throw new Error('unexpected open read');
        },
        async post<T>(path: string, body: Record<string, unknown>, query: Record<string, unknown> = {}) {
          calls.push({ path, body, query });
          return respond(path, body) as T;
        },
      },
    };
  }

  it('sets a group mode with the revision it read, and adopts the fresh state', async () => {
    const { calls, data } = fakeData(() => ({
      ok: true,
      status: 'updated',
      state: {
        ok: true,
        status: 'awaiting_rebuild',
        tools: [{ id: 'run_command', currentMode: 'on_demand', targetMode: 'on_demand', pending: true }],
        preferences: { revision: 'next' },
      },
    }));
    const result = await saveToolExposure(data, scope, 'rev1', {
      capabilityIds: ['run_command'],
      mode: 'on_demand',
    });
    expect(calls).toHaveLength(1);
    expect(calls[0].path).toBe(CAPABILITY_PATHS.toolExposure);
    expect(calls[0].query).toEqual(scope);
    expect(calls[0].body).toEqual({
      revision: 'rev1',
      action: 'set',
      capability_ids: ['run_command'],
      mode: 'on_demand',
    });
    expect(result.exposure?.revision).toBe('next');
    expect(result.exposure?.pendingCount).toBe(1);
  });

  it('sends reset without a mode and without ids', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'updated' }));
    await saveToolExposure(data, scope, 'rev1', { reset: true });
    expect(calls[0].body).toEqual({ revision: 'rev1', action: 'reset' });
  });

  it('refuses an unsaved mode or an empty id list before any request', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    // `not_published` is a state, not a selectable mode.
    await expect(saveToolExposure(data, scope, 'rev1', { capabilityIds: ['x'], mode: 'not_published' }))
      .rejects.toThrow('tool_exposure_change_invalid');
    await expect(saveToolExposure(data, scope, 'rev1', { capabilityIds: [], mode: 'resident' }))
      .rejects.toThrow('tool_exposure_change_invalid');
    expect(calls).toHaveLength(0);
    expect([...SAVED_EXPOSURE_MODES]).toEqual(['resident', 'on_demand', 'catalog_only']);
  });

  it('writes an approval family mode only for the families the backend persists', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'updated' }));
    await saveApprovalFamilyMode(data, scope, 'ops', 'ask_each_time');
    expect(calls[0].body).toEqual({ familyId: 'ops', mode: 'ask_each_time' });
    expect(calls[0].path).toBe(CAPABILITY_PATHS.approvalPolicy);

    await expect(saveApprovalFamilyMode(data, scope, 'memory', 'disabled'))
      .rejects.toThrow('approval_policy_family_read_only');
    await expect(saveApprovalFamilyMode(data, scope, 'ops', 'sometimes'))
      .rejects.toThrow('approval_policy_mode_unknown');
    expect(calls).toHaveLength(1);
    expect([...WRITABLE_APPROVAL_FAMILIES]).toEqual(['ops', 'extensions']);
  });

  it('decides one approval request through its encoded decision path', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'approved' }));
    await decideApprovalRequest(data, scope, 'req/1', 'approved');
    expect(calls[0].path).toBe('/capabilities/approval-requests/req%2F1/decision');
    expect(calls[0].body).toEqual({ decision: 'approved' });
    await expect(decideApprovalRequest(data, scope, '', 'denied'))
      .rejects.toThrow('approval_request_id_required');
  });

  it('surfaces a backend rejection instead of reporting success', async () => {
    const data = {
      async get<T>(): Promise<T> {
        throw new Error('unexpected read');
      },
      async read<T>(): Promise<T> {
        throw new Error('unexpected open read');
      },
      async post<T>(): Promise<T> {
        throw new Error('tool_exposure_revision_conflict');
      },
    };
    await expect(saveToolExposure(data, scope, 'stale', { capabilityIds: ['x'], mode: 'resident' }))
      .rejects.toThrow('tool_exposure_revision_conflict');
  });

  it('toggles one plugin through the management admin path, not the catalog path', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'disabled' }));
    const off = await setPluginEnabled(data, 'akane.gomoku', false);
    expect(calls[0].path).toBe('/admin/plugins/akane.gomoku/enabled');
    expect(calls[0].body).toEqual({ enabled: false });
    // Plugin lifecycle takes no profile scope: the backend keys it by install.
    expect(calls[0].query).toEqual({});
    expect(off).toEqual({ ok: true, status: 'disabled' });
    expect(CAPABILITY_PATHS.plugins).toBe('/plugins/catalog');
  });

  it('encodes a dotted or slashed plugin id instead of pasting it raw', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'enabled' }));
    await setPluginEnabled(data, 'weird/name', true);
    expect(calls[0].path).toBe('/admin/plugins/weird%2Fname/enabled');
  });

  it('refuses a blank plugin id before sending anything', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    await expect(setPluginEnabled(data, '   ', true)).rejects.toThrow('plugin_id_required');
    expect(calls).toHaveLength(0);
  });

  it('reloads the plugin runtime without touching any install route', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'active' }));
    await restartPluginRuntime(data);
    expect(calls[0].path).toBe('/admin/plugins/restart');
    expect(calls[0].body).toEqual({});
  });

  it('changes an MCP server through its own lifecycle route with the profile scope', async () => {
    const { calls, data } = fakeData(() => ({ ok: true, status: 'ready' }));
    await changeMcpServer(data, scope, 'anysearch', 'disable');
    expect(calls[0].path).toBe('/capabilities/mcp-servers/anysearch/disable');
    expect(calls[0].body).toEqual({});
    expect(calls[0].query).toEqual(scope);

    await changeMcpServer(data, scope, 'anysearch', 'restart');
    expect(calls[1].path).toBe('/capabilities/mcp-servers/anysearch/restart');
  });

  it('rejects an unknown MCP action and a blank server id', async () => {
    const { calls, data } = fakeData(() => ({ ok: true }));
    await expect(changeMcpServer(data, scope, '', 'enable')).rejects.toThrow('mcp_server_id_required');
    await expect(changeMcpServer(data, scope, 'anysearch', 'remove' as never))
      .rejects.toThrow('mcp_lifecycle_action_unknown');
    expect(calls).toHaveLength(0);
    // Removing a server stays out of the desk on purpose.
    expect([...(MCP_LIFECYCLE_ACTIONS as readonly string[])]).toEqual(['enable', 'disable', 'restart']);
  });
});

describe('mode labels', () => {
  it('translates known modes and passes unknown ones through', () => {
    expect(exposureModeLabel('resident')).toBe('常驻');
    expect(exposureModeLabel('on_demand')).toBe('按需');
    expect(exposureModeLabel('catalog_only')).toBe('仅目录');
    expect(exposureModeLabel('not_published')).toBe('未发布');
    expect(exposureModeLabel('')).toBe('未提供');
    expect(exposureModeLabel('future_mode')).toBe('future_mode');

    expect(approvalModeLabel('trusted_auto_allow')).toBe('直接允许');
    expect(approvalModeLabel('ask_each_time')).toBe('每次询问');
    expect(approvalModeLabel('disabled')).toBe('关闭');
    expect(approvalModeLabel('')).toBe('未提供');
  });
});

describe('scope queries', () => {
  it('refuses to ask profile-scoped routes without a profile identity', () => {
    expect(profileQuery(undefined)).toBeNull();
    expect(profileQuery({ sessionId: 's' })).toBeNull();
    expect(profileQuery({ sessionId: 's', profileUserId: 'owner' })).toEqual({ user_id: 's', real_user_id: 'owner' });
  });

  it('requires the character pack for tool exposure', () => {
    expect(exposureQuery({ sessionId: 's', profileUserId: 'owner' })).toBeNull();
    expect(exposureQuery({ sessionId: 's', profileUserId: 'owner', characterPackId: 'cecilia' })).toEqual({
      user_id: 's',
      real_user_id: 'owner',
      character_pack_id: 'cecilia',
      client_mode: 'desktop_pet',
    });
  });
});

describe('conclusion strip', () => {
  it('only shows sources that answered', () => {
    const items = buildConclusion({ backend: null, inventory: null, model: null, exposure: null, approvals: null });
    expect(items).toEqual([]);
  });

  it('deduplicates repeated backend inventory lists while preserving order', () => {
    const inventory = readToolInventory({
      runtime: {
        diagnostics: {
          ok: true,
          capabilities: {
            declared: ['tts', 'care_runtime', 'care_runtime', 'asr'],
            effective_modules: ['core', 'core', 'memory'],
            tool_layers: ['chat', 'chat'],
            tool_names: ['run_command', 'run_command'],
          },
        },
      },
    });
    expect(inventory.declared).toEqual(['tts', 'care_runtime', 'asr']);
    expect(inventory.modules).toEqual(['core', 'memory']);
    expect(inventory.layers).toEqual(['chat']);
    expect(inventory.tools).toEqual(['run_command']);
  });

  it('shows backend, model and tool count without percentages', () => {
    const items = buildConclusion({
      backend: readBackendSnapshot(snapshot),
      inventory: readToolInventory(snapshot),
      model: readModelSummary({ ok: true, status: 'configured', providerId: 'deepseek', chatModel: 'deepseek-chat' }),
      exposure: null,
      approvals: null,
    });
    expect(items.map((item) => item.key)).toEqual(['backend', 'model', 'tools']);
    expect(items[0]).toMatchObject({ value: '连通', detail: 'PID 4321', tone: 'ok' });
    expect(items[1]).toMatchObject({ value: 'deepseek-chat', detail: 'deepseek' });
    expect(items[2]).toMatchObject({ label: '已登记工具', value: '2', detail: '2 个模块' });
    expect(items.some((item) => item.value.includes('%'))).toBe(false);
  });

  it('prefers exposure counts over the inventory count and flags pending switches', () => {
    const exposure = readExposure({
      ok: true,
      tools: [
        { id: 'a', currentMode: 'resident', pending: false },
        { id: 'b', currentMode: 'on_demand', pending: true },
      ],
    });
    const items = buildConclusion({
      backend: readBackendSnapshot(snapshot),
      inventory: readToolInventory(snapshot),
      model: null,
      exposure,
      approvals: readApprovalRequests({ ok: true, pendingCount: 0, approvalRequests: [] }),
    });
    expect(items.map((item) => item.key)).toEqual(['backend', 'exposure', 'exposure-pending', 'approvals']);
    expect(items[1]).toMatchObject({ label: '工具发布', value: '2', detail: '常驻 1 · 按需 1 · 仅目录 0' });
    expect(items[2]).toMatchObject({ label: '待生效档位', value: '1', tone: 'warn' });
    expect(items[3]).toMatchObject({ value: '0', tone: 'ok' });
  });

  it('reports unpublished exposure snapshots honestly instead of showing all-zero mode counts', () => {
    const allUnpublished = readExposure({
      ok: true,
      tools: [
        { id: 'a', currentMode: 'not_published', pending: true },
        { id: 'b', currentMode: 'not_published', pending: true },
      ],
    });
    const itemsAll = buildConclusion({
      backend: null,
      inventory: null,
      model: null,
      exposure: allUnpublished,
      approvals: null,
    });
    expect(itemsAll[0]).toMatchObject({ label: '工具发布', value: '2', detail: '未发布 2 · 待下次请求生成' });

    const partial = readExposure({
      ok: true,
      tools: [
        { id: 'a', currentMode: 'resident', pending: false },
        { id: 'b', currentMode: 'not_published', pending: true },
      ],
    });
    const itemsPartial = buildConclusion({
      backend: null,
      inventory: null,
      model: null,
      exposure: partial,
      approvals: null,
    });
    expect(itemsPartial[0]).toMatchObject({
      label: '工具发布',
      value: '2',
      detail: '常驻 1 · 按需 0 · 仅目录 0 · 未发布 1',
    });
  });

  it('marks an unreachable backend as an error and keeps the reason', () => {
    const items = buildConclusion({
      backend: readBackendSnapshot({ ok: true, runtime: { health: { ok: false, error: 'placeholder' } } }),
      inventory: null,
      model: null,
      exposure: null,
      approvals: null,
    });
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ key: 'backend', value: '不可用', tone: 'err', detail: 'placeholder' });
  });
});

describe('route paths', () => {
  it('stays inside the paths the desk transport allows', () => {
    // policy.rs only admits "control-center/", "capabilities/", "plugins/" … prefixes.
    const allowed = ['/control-center/', '/capabilities/', '/plugins/', '/admin/'];
    for (const path of Object.values(CAPABILITY_PATHS)) {
      expect(allowed.some((prefix) => path.startsWith(prefix))).toBe(true);
    }
    // The aggregated catalogue is exactly "/capabilities": not covered by that allowlist.
    expect(Object.values(CAPABILITY_PATHS)).not.toContain('/capabilities');
  });
});

describe('Slice F advanced readers and writers', () => {
  const scope = { user_id: 'desktop', real_user_id: 'master' };

  function fullData(respond: (method: string, path: string, body?: Record<string, unknown>) => unknown) {
    const calls: { method: string; path: string; body?: Record<string, unknown>; query?: Record<string, unknown> }[] = [];
    return {
      calls,
      data: {
        async get<T>(path: string, query: Record<string, unknown> = {}) {
          calls.push({ method: 'GET', path, query });
          return respond('GET', path) as T;
        },
        async post<T>(path: string, body: Record<string, unknown>, query: Record<string, unknown> = {}) {
          calls.push({ method: 'POST', path, body, query });
          return respond('POST', path, body) as T;
        },
        async put<T>(path: string, body: Record<string, unknown>, query: Record<string, unknown> = {}) {
          calls.push({ method: 'PUT', path, body, query });
          return respond('PUT', path, body) as T;
        },
        async delete<T>(path: string, query: Record<string, unknown> = {}) {
          calls.push({ method: 'DELETE', path, query });
          return respond('DELETE', path) as T;
        },
        async read<T>(): Promise<T> {
          throw new Error('unexpected open read');
        },
      },
    };
  }

  it('parses /capabilities/skills, providers, workflows, plugin management and market', () => {
    const skills = readSkillsCatalog({
      ok: true,
      status: 'ready',
      catalogRevision: 'rev42',
      summary: { total: 2, bundled: 1, managed: 1 },
      entries: [{ name: 'coding-project', description: 'build apps', source: 'bundled', resourceCount: 3 }],
    });
    expect(skills).toMatchObject({ available: true, total: 2, bundled: 1, managed: 1 });
    expect(skills.entries[0].name).toBe('coding-project');

    const providers = readCapabilityProviders({
      ok: true,
      providers: [{ id: 'provider.comfyui.local', name: 'ComfyUI', enabled: true, endpoint: 'http://127.0.0.1:8188' }],
    });
    expect(providers.providers[0]).toMatchObject({ id: 'provider.comfyui.local', enabled: true });

    const workflows = readWorkflows({
      ok: true,
      workflows: [
        {
          workflowId: 'workflow.workshop.portrait.cutout',
          name: '立绘抠图',
          enabled: true,
          configured: true,
          slotMapping: { input_image_handle: 'load_image', output_image_handle: 'save_image' },
        },
      ],
    });
    expect(workflows.workflows[0]).toMatchObject({
      workflowId: 'workflow.workshop.portrait.cutout',
      inputImageSlot: 'load_image',
      outputImageSlot: 'save_image',
    });

    const mgmt = readPluginManagement({
      ok: true,
      management: { status: 'ready', supports: ['install', 'rollback'] },
      artifacts: {
        dependency_supply: { kind: 'host_only', status: 'ready' },
        stages: [{ stage_id: 'stg_1', plugin_id: 'demo.plugin', ok: true, permissions: ['fs.read'] }],
      },
    });
    expect(mgmt).toMatchObject({ available: true, dependencySupplyKind: 'host_only' });
    expect(mgmt.stages[0].permissions).toEqual(['fs.read']);

    const market = readPluginMarket({
      ok: true,
      source_kind: 'local_release',
      plugins: [{ plugin_id: 'demo.plugin', version: '1.0.0', sha256: 'a'.repeat(64), size_bytes: 2048 }],
    });
    expect(market.entries[0]).toMatchObject({ pluginId: 'demo.plugin', digest: 'a'.repeat(64) });
  });

  it('sends provider, workflow, mcp, and plugin advanced writes with expected contracts', async () => {
    const { calls, data } = fullData((method, path) => {
      if (method === 'GET' && path.includes('/connections/')) {
        return { status: 'configured', revision: 3, enabled: true, values: { host: '127.0.0.1' }, configured_private_fields: ['token'] };
      }
      return { ok: true, status: 'ok' };
    });

    await saveProviderConfig(data, scope, 'provider.comfyui.local', { enabled: true, endpoint: 'http://127.0.0.1:8188' });
    await checkProviderHealth(data, scope, 'provider.comfyui.local', 'http://127.0.0.1:8188');
    await saveWorkflowConfig(data, scope, 'wf.1', { enabled: true, workflowPath: 'wf.json', inputImageSlot: 'in', outputImageSlot: 'out' });
    await validateWorkflowConfig(data, scope, 'wf.1');
    await discoverMcpServer(data, scope, 'anysearch');
    await saveMcpServerConfig(data, scope, 'anysearch', { enabled: true, command: 'npx', args: ['-y', 'mcp'] });
    await removeMcpServer(data, scope, 'anysearch');
    await stagePluginWheel(data, 'C:/tmp/a.whl');
    await stagePluginSource(data, 'C:/tmp/src');
    await stageMarketPlugin(data, 'demo.plugin', 'b'.repeat(64));
    await installPluginStage(data, 'stg_1', ['fs.read']);
    await discardPluginStage(data, 'stg_1');
    await rollbackPlugin(data, 'demo.plugin');
    await uninstallPlugin(data, 'demo.plugin');
    const conn = await readPluginConnection(data, 'demo.plugin', 'main', 'master');
    expect(conn.revision).toBe(3);
    await savePluginConnection(data, 'demo.plugin', 'main', 'master', {
      expectedRevision: 3,
      enabled: true,
      values: { host: 'localhost' },
      clearFields: ['token'],
    });

    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      'POST /capabilities/providers/provider.comfyui.local/config',
      'POST /capabilities/providers/provider.comfyui.local/health-check',
      'POST /capabilities/workflows/wf.1/config',
      'POST /capabilities/workflows/wf.1/validate',
      'POST /capabilities/mcp-servers/anysearch/discover',
      'POST /capabilities/mcp-servers/anysearch/config',
      'DELETE /capabilities/mcp-servers/anysearch',
      'POST /admin/plugins/stages',
      'POST /admin/plugins/stages/source',
      'POST /admin/plugins/market/demo.plugin/stage',
      'POST /admin/plugins/stages/stg_1/install',
      'DELETE /admin/plugins/stages/stg_1',
      'POST /admin/plugins/demo.plugin/rollback',
      'DELETE /admin/plugins/demo.plugin',
      'GET /admin/plugins/demo.plugin/connections/main',
      'PUT /admin/plugins/demo.plugin/connections/main',
    ]);
  });
});
