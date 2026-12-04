<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { CapabilitiesPort } from "../../transport/api";
import type { SettingsData } from "../data";
import {
  CAPABILITY_PATHS,
  SAVED_EXPOSURE_MODES,
  WRITABLE_APPROVAL_FAMILIES,
  buildConclusion,
  changeMcpServer,
  checkProviderHealth,
  decideApprovalRequest,
  discardPluginStage,
  discoverMcpServer,
  exposureModeLabel,
  exposureQuery,
  installPluginStage,
  modeCount,
  pluginSkills,
  profileQuery,
  readApprovalPolicy,
  readApprovalRequests,
  readBackendSnapshot,
  readCapabilityProviders,
  readExposure,
  readMcpServers,
  readModelSummary,
  readPluginConnection,
  readPluginManagement,
  readPluginMarket,
  readPlugins,
  readSkillsCatalog,
  readToolInventory,
  readWorkflows,
  reasonLabel,
  removeMcpServer,
  restartPluginRuntime,
  rollbackPlugin,
  saveApprovalFamilyMode,
  saveMcpServerConfig,
  savePluginConnection,
  saveProviderConfig,
  saveToolExposure,
  saveWorkflowConfig,
  setPluginEnabled,
  stageMarketPlugin,
  stagePluginSource,
  stagePluginWheel,
  uninstallPlugin,
  validateWorkflowConfig,
  type ApprovalPolicy,
  type ApprovalSummary,
  type BackendSummary,
  type ExposureSummary,
  type ExposureToolRow,
  type McpServerRow,
  type McpSummary,
  type ModelSummary,
  type PluginConnectionDeclaration,
  type PluginConnectionState,
  type PluginManagementState,
  type PluginMarketState,
  type PluginRow,
  type PluginSummary,
  type ProviderConfigList,
  type ProviderConfigRow,
  type SettingsIdentity,
  type SkillsCatalog,
  type ToolInventory,
  type WorkflowConfigList,
  type WorkflowConfigRow,
} from "../capabilities";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
  /**
   * Live session/profile identity. Profile-scoped routes answer for
   * `default_session` when it is missing, so this page refuses to ask instead
   * of showing another profile's numbers.
   */
  identity?: SettingsIdentity;
  /** Native local helper for Skill directory & plugin source/wheel picker. */
  capabilitiesPort?: CapabilitiesPort;
}>();

const backend = ref<BackendSummary | null>(null);
const inventory = ref<ToolInventory | null>(null);
const model = ref<ModelSummary | null>(null);
const pluginCatalog = ref<PluginSummary | null>(null);
const mcp = ref<McpSummary | null>(null);
const policy = ref<ApprovalPolicy | null>(null);
const approvals = ref<ApprovalSummary | null>(null);
const exposure = ref<ExposureSummary | null>(null);
const skillsCatalog = ref<SkillsCatalog | null>(null);
const pluginManagement = ref<PluginManagementState | null>(null);
const pluginMarket = ref<PluginMarketState | null>(null);
const providerConfigs = ref<ProviderConfigList | null>(null);
const workflowConfigs = ref<WorkflowConfigList | null>(null);
const errors = ref<Record<string, string>>({});
const loading = ref(false);

/* Collapsible advanced states (Q1: folded by default so main page stays clean). */
const pluginInstallOpen = ref(false);
const advancedServicesOpen = ref(false);
const pluginStagePath = ref("");
const uninstallConfirmId = ref("");
const mcpRemoveConfirmId = ref("");
const newMcpOpen = ref(false);
const newMcpForm = ref({ serverId: "", displayName: "", command: "", cwd: "", argsText: "", enabled: true });

const mcpForms = ref<Record<string, { enabled: boolean; displayName: string; command: string; cwd: string; argsText: string }>>({});
const providerForms = ref<Record<string, { enabled: boolean; endpoint: string }>>({});
const workflowForms = ref<Record<string, { enabled: boolean; workflowPath: string; inputImageSlot: string; outputImageSlot: string }>>({});

const connectionStates = ref<Record<string, PluginConnectionState & { loading?: boolean; error?: string }>>({});
const connectionDrafts = ref<
  Record<string, { enabled: boolean; values: Record<string, string | boolean>; clearFields: Record<string, boolean> }>
>({});

const SOURCE_LABELS: Record<string, string> = {
  snapshot: "运行状态",
  model: "模型服务",
  plugins: "插件目录",
  policy: "权限策略",
  mcp: "MCP",
  approvals: "授权请求",
  exposure: "工具档位",
  skills: "Skill 目录",
  pluginManagement: "插件管理",
  pluginMarket: "插件市场",
  providers: "本地服务",
  workflows: "本地工作流",
};

const ready = computed(() => props.connected && props.data !== null);
const scope = computed(() => profileQuery(props.identity));
const toolScope = computed(() => exposureQuery(props.identity));

const conclusion = computed(() =>
  buildConclusion({
    backend: backend.value,
    inventory: inventory.value,
    model: model.value,
    exposure: exposure.value,
    approvals: approvals.value,
  }),
);

/* Non-null views so the template narrows once instead of guessing. */
const inventoryView = computed(() => (inventory.value?.available ? inventory.value : null));
const pluginView = computed(() => (pluginCatalog.value?.available ? pluginCatalog.value : null));
const mcpView = computed(() => (mcp.value?.available ? mcp.value : null));
const policyView = computed(() => (policy.value?.available ? policy.value : null));
const exposureView = computed(() => (exposure.value?.available ? exposure.value : null));
const skillsView = computed(() => (skillsCatalog.value?.available ? skillsCatalog.value : null));

const pluginSkillNames = computed(() => pluginSkills(pluginCatalog.value?.plugins ?? []));

const pendingRequests = computed(() => approvals.value?.requests ?? []);

const errorList = computed(() =>
  Object.entries(errors.value).map(([key, message]) => ({
    key,
    label: SOURCE_LABELS[key] ?? key,
    message: reasonLabel(message),
  })),
);

let generation = 0;
let disposed = false;

function message(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return String(error ?? "未知错误");
}

const EXPOSURE_MODES = ["resident", "on_demand", "catalog_only", "not_published"] as const;

const exposureModeSummary = computed(() => {
  const view = exposureView.value;
  if (!view) return "";
  return EXPOSURE_MODES
    .map((mode) => {
      const total = modeCount(view, mode);
      return total ? `${exposureModeLabel(mode)} ${total}` : "";
    })
    .filter(Boolean)
    .join(" · ");
});

const inventoryTechSummary = computed(() => {
  const view = inventoryView.value;
  if (!view) return "";
  const parts: string[] = [];
  if (view.modules.length) parts.push(`${view.modules.length} 个模块`);
  if (view.layers.length) parts.push(`${view.layers.length} 层工具`);
  if (view.declared.length) parts.push(`${view.declared.length} 项桌面能力`);
  if (view.tools.length) parts.push(`${view.tools.length} 个工具`);
  return parts.join(" · ");
});

const exposureRows = computed(() => {
  const rows = exposure.value?.tools ?? [];
  return [...rows].sort((left, right) => {
    const byMode = EXPOSURE_MODES.indexOf(left.currentMode as (typeof EXPOSURE_MODES)[number])
      - EXPOSURE_MODES.indexOf(right.currentMode as (typeof EXPOSURE_MODES)[number]);
    return byMode !== 0 ? byMode : (left.id ?? "").localeCompare(right.id ?? "");
  });
});

/* ------------------------------------------------------------------ *
 * Writes
 *
 * Only the routes the backend really persists are wired here: tool exposure,
 * approval family mode, an approval decision, and plugin / MCP lifecycle. A
 * busy key stops a second click from racing the first, and a stale CAS revision
 * surfaces as a conflict instead of overwriting whatever changed underneath.
 *
 * Lifecycle writes re-read their own section afterwards, because the answer that
 * matters is what the backend now reports — not that the request was accepted.
 * ------------------------------------------------------------------ */

const writeBusy = ref("");
const writeNotices = ref<Record<string, string>>({});
const writeErrors = ref<Record<string, string>>({});

/** Messages belong to the section that produced them, not to the whole page. */
type WriteArea = "exposure" | "policy" | "approval" | "plugin" | "skills" | "mcp" | "providers" | "workflows";

function clearWrite(area: WriteArea) {
  writeNotices.value = { ...writeNotices.value, [area]: "" };
  writeErrors.value = { ...writeErrors.value, [area]: "" };
}

function failWrite(area: WriteArea, text: string) {
  writeErrors.value = { ...writeErrors.value, [area]: reasonLabel(text) };
}

interface ExposureGroup {
  source: string;
  ids: string[];
  count: number;
  modes: string;
  pendingCount: number;
}

/** Group by `source` so 100+ tools become a handful of decisions. */
const exposureGroups = computed<ExposureGroup[]>(() => {
  const buckets = new Map<string, ExposureToolRow[]>();
  for (const tool of exposureRows.value) {
    const key = tool.source || "未标注来源";
    const list = buckets.get(key);
    if (list) list.push(tool);
    else buckets.set(key, [tool]);
  }
  return [...buckets.entries()].map(([source, tools]) => {
    const counts = new Map<string, number>();
    for (const tool of tools) {
      const mode = tool.currentMode || "unknown";
      counts.set(mode, (counts.get(mode) ?? 0) + 1);
    }
    return {
      source,
      ids: tools.map((tool) => tool.id),
      count: tools.length,
      modes: [...counts.entries()]
        .sort(
          (left, right) =>
            EXPOSURE_MODES.indexOf(left[0] as (typeof EXPOSURE_MODES)[number])
            - EXPOSURE_MODES.indexOf(right[0] as (typeof EXPOSURE_MODES)[number]),
        )
        .map(([mode, total]) => `${exposureModeLabel(mode)} ${total}`)
        .join(" · "),
      pendingCount: tools.filter((tool) => tool.pending).length,
    };
  });
});

const writableFamilies = new Set<string>(WRITABLE_APPROVAL_FAMILIES);

async function runWrite(area: WriteArea, key: string, task: () => Promise<void>) {
  if (writeBusy.value) return;
  writeBusy.value = key;
  clearWrite(area);
  try {
    await task();
  } catch (error) {
    failWrite(area, message(error));
  } finally {
    writeBusy.value = "";
  }
}

function noted(area: WriteArea, text: string) {
  writeNotices.value = { ...writeNotices.value, [area]: text };
}

async function refreshExposure() {
  const source = props.data;
  const tools = toolScope.value;
  if (!source || !tools) return;
  exposure.value = readExposure(await source.get(CAPABILITY_PATHS.toolExposure, tools));
}

async function refreshPolicy() {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  policy.value = readApprovalPolicy(await source.get(CAPABILITY_PATHS.approvalPolicy, scoped));
}

function applyGroupMode(group: ExposureGroup, mode: string) {
  const source = props.data;
  const tools = toolScope.value;
  const revision = exposure.value?.revision ?? "";
  if (!source || !tools) return;
  if (!revision) {
    clearWrite("exposure");
    failWrite("exposure", "tool_exposure_scope_required");
    return;
  }
  void runWrite("exposure", `exposure:${group.source}:${mode}`, async () => {
    const result = await saveToolExposure(source, tools, revision, {
      capabilityIds: group.ids,
      mode,
    });
    if (result.exposure) exposure.value = result.exposure;
    else await refreshExposure();
    noted("exposure", `「${group.source}」已设为${exposureModeLabel(mode)}，下一次请求或工具集重建时生效。`);
  });
}

function resetGroup(group: ExposureGroup) {
  const source = props.data;
  const tools = toolScope.value;
  const revision = exposure.value?.revision ?? "";
  if (!source || !tools) return;
  if (!revision) {
    clearWrite("exposure");
    failWrite("exposure", "tool_exposure_scope_required");
    return;
  }
  void runWrite("exposure", `exposure:${group.source}:reset`, async () => {
    const result = await saveToolExposure(source, tools, revision, { reset: true });
    if (result.exposure) exposure.value = result.exposure;
    else await refreshExposure();
    noted("exposure", `「${group.source}」已恢复默认档位。`);
  });
}

function applyFamilyMode(familyId: string, mode: string) {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  void runWrite("policy", `policy:${familyId}:${mode}`, async () => {
    await saveApprovalFamilyMode(source, scoped, familyId, mode);
    await refreshPolicy();
    noted("policy", `权限族已改为「${approvalModeText(mode)}」。`);
  });
}

function decide(requestId: string, decision: "approved" | "denied") {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  void runWrite("approval", `approval:${requestId}:${decision}`, async () => {
    await decideApprovalRequest(source, scoped, requestId, decision);
    approvals.value = readApprovalRequests(
      await source.get(CAPABILITY_PATHS.approvalRequests, { ...scoped, limit: 20 }),
    );
    noted("approval", decision === "approved" ? "已批准这条请求。" : "已拒绝这条请求。");
  });
}

function approvalModeText(mode: string): string {
  for (const family of policy.value?.families ?? []) {
    const option = family.availableModes.find((item) => item.id === mode);
    if (option) return option.label || option.id;
  }
  return mode;
}

async function refreshPlugins() {
  if (!props.data) return;
  pluginCatalog.value = readPlugins(await props.data.get(CAPABILITY_PATHS.plugins));
  if (pluginInstallOpen.value) {
    await loadPluginAdvanced(false);
  }
}

async function loadPluginAdvanced(includeMarket = true) {
  const source = props.data;
  if (!source) return;
  try {
    pluginManagement.value = readPluginManagement(await source.get(CAPABILITY_PATHS.pluginStatus));
  } catch (error) {
    failWrite("plugin", message(error));
  }
  if (includeMarket && !pluginMarket.value) {
    try {
      pluginMarket.value = readPluginMarket(await source.get(CAPABILITY_PATHS.pluginMarket));
    } catch (error) {
      failWrite("plugin", message(error));
    }
  }
}

function togglePluginInstallPanel(event: Event) {
  const open = (event.currentTarget as HTMLDetailsElement | null)?.open ?? false;
  pluginInstallOpen.value = open;
  if (open && ready.value) {
    void loadPluginAdvanced(true);
  }
}

async function refreshPluginMarket() {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", "plugin:market-refresh", async () => {
    pluginMarket.value = readPluginMarket(await source.get(CAPABILITY_PATHS.pluginMarket));
  });
}

async function pickPluginLocalPath(kind: "source" | "wheel") {
  const port = props.capabilitiesPort;
  if (!port) return;
  clearWrite("plugin");
  try {
    const res = await port.pickPluginPath(kind);
    if (res?.ok && typeof res.path === "string" && res.path.trim()) {
      pluginStagePath.value = res.path.trim();
    } else if (res?.status && res.status !== "cancelled") {
      failWrite("plugin", String(res.reason || "未能选择路径"));
    }
  } catch (error) {
    failWrite("plugin", message(error));
  }
}

function stageLocalPlugin(kind: "source" | "wheel") {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", `plugin:stage-${kind}`, async () => {
    if (kind === "source") await stagePluginSource(source, pluginStagePath.value);
    else await stagePluginWheel(source, pluginStagePath.value);
    pluginStagePath.value = "";
    await loadPluginAdvanced(false);
    noted("plugin", "已构建并隔离探测候选，请在下方确认权限后安装。");
  });
}

function stageMarket(pluginId: string, digest: string) {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", `plugin:stage-market:${pluginId}`, async () => {
    await stageMarketPlugin(source, pluginId, digest);
    await loadPluginAdvanced(false);
    noted("plugin", `已下载并探测 ${pluginId}，请在下方确认权限后安装。`);
  });
}

function installStage(stageId: string, permissions: string[]) {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", `plugin:install:${stageId}`, async () => {
    await installPluginStage(source, stageId, permissions);
    await Promise.all([refreshPlugins(), loadPluginAdvanced(true)]);
    noted("plugin", "已安装并激活该插件版本。");
  });
}

function discardStage(stageId: string) {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", `plugin:discard:${stageId}`, async () => {
    await discardPluginStage(source, stageId);
    await loadPluginAdvanced(false);
    noted("plugin", "已丢弃该暂存候选。");
  });
}

function rollbackOnePlugin(pluginId: string) {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", `plugin:rollback:${pluginId}`, async () => {
    await rollbackPlugin(source, pluginId);
    await refreshPlugins();
    noted("plugin", `${pluginId} 已尝试回滚到上一有效版本。`);
  });
}

function uninstallOnePlugin(pluginId: string) {
  const source = props.data;
  if (!source) return;
  if (uninstallConfirmId.value !== pluginId) {
    uninstallConfirmId.value = pluginId;
    return;
  }
  uninstallConfirmId.value = "";
  void runWrite("plugin", `plugin:uninstall:${pluginId}`, async () => {
    await uninstallPlugin(source, pluginId);
    await refreshPlugins();
    noted("plugin", `${pluginId} 已卸载。`);
  });
}

function connectionKey(pluginId: string, name: string): string {
  return `${pluginId}:${name}`;
}

function initConnectionDraft(plugin: PluginRow, decl: PluginConnectionDeclaration, state: PluginConnectionState) {
  const key = connectionKey(plugin.id, decl.name);
  const values: Record<string, string | boolean> = {};
  for (const [fieldKey, schema] of Object.entries(decl.properties)) {
    const isPriv = decl.privateFields.includes(fieldKey);
    const rawVal = state.values[fieldKey];
    if (schema.type === "boolean") {
      values[fieldKey] = rawVal === true || (rawVal === undefined && schema.defaultValue === true);
    } else if (isPriv) {
      values[fieldKey] = "";
    } else if (rawVal !== undefined && rawVal !== null) {
      values[fieldKey] = String(rawVal);
    } else if (schema.defaultValue !== undefined && schema.defaultValue !== null) {
      values[fieldKey] = String(schema.defaultValue);
    } else {
      values[fieldKey] = "";
    }
  }
  connectionDrafts.value = {
    ...connectionDrafts.value,
    [key]: {
      enabled: state.enabled || state.status === "not_configured",
      values,
      clearFields: {},
    },
  };
}

async function loadPluginConnections(plugin: PluginRow) {
  const source = props.data;
  const profileId = props.identity?.profileUserId || "master";
  if (!source || !plugin.contributions.connections.length) return;
  for (const decl of plugin.contributions.connections) {
    const key = connectionKey(plugin.id, decl.name);
    connectionStates.value = {
      ...connectionStates.value,
      [key]: {
        ...(connectionStates.value[key] ?? { status: "not_configured", reason: "", revision: 0, enabled: false, values: {}, configuredPrivateFields: [] }),
        loading: true,
        error: "",
      },
    };
    try {
      const state = await readPluginConnection(source, plugin.id, decl.name, profileId);
      connectionStates.value = { ...connectionStates.value, [key]: { ...state, loading: false, error: "" } };
      initConnectionDraft(plugin, decl, state);
    } catch (error) {
      connectionStates.value = {
        ...connectionStates.value,
        [key]: {
          ...(connectionStates.value[key] ?? { status: "unavailable", reason: "", revision: 0, enabled: false, values: {}, configuredPrivateFields: [] }),
          loading: false,
          error: reasonLabel(message(error)),
        },
      };
    }
  }
}

function onPluginDetailsToggle(plugin: PluginRow, event: Event) {
  const open = (event.currentTarget as HTMLDetailsElement | null)?.open ?? false;
  if (open && plugin.contributions.connections.length) {
    void loadPluginConnections(plugin);
  }
}

function saveConnection(plugin: PluginRow, decl: PluginConnectionDeclaration) {
  const source = props.data;
  const profileId = props.identity?.profileUserId || "master";
  const key = connectionKey(plugin.id, decl.name);
  const state = connectionStates.value[key];
  const draft = connectionDrafts.value[key];
  if (!source || !state || !draft) return;
  void runWrite("plugin", `plugin:conn:${key}`, async () => {
    const clearFields = Object.entries(draft.clearFields)
      .filter(([, checked]) => checked)
      .map(([field]) => field);
    const values: Record<string, unknown> = {};
    for (const [fieldKey, schema] of Object.entries(decl.properties)) {
      if (draft.clearFields[fieldKey]) continue;
      const raw = draft.values[fieldKey];
      if (schema.type === "boolean") {
        values[fieldKey] = raw === true;
      } else if (schema.type === "number" || schema.type === "integer") {
        const textVal = String(raw ?? "").trim();
        if (textVal !== "") {
          const num = Number(textVal);
          if (!Number.isFinite(num)) throw new Error("connection_values_invalid");
          values[fieldKey] = schema.type === "integer" ? Math.trunc(num) : num;
        }
      } else {
        const textVal = String(raw ?? "").trim();
        if (textVal !== "") values[fieldKey] = textVal;
      }
    }
    await savePluginConnection(source, plugin.id, decl.name, profileId, {
      expectedRevision: state.revision,
      enabled: draft.enabled,
      values,
      clearFields,
    });
    await loadPluginConnections(plugin);
    noted("plugin", `${plugin.id} 的「${decl.name}」连接配置已保存。`);
  });
}

async function openSkillsDir() {
  const port = props.capabilitiesPort;
  if (!port) return;
  clearWrite("skills");
  try {
    await port.openSkillsFolder();
    noted("skills", "已打开用户 Skill 目录，放入或修改 SKILL.md 后下一次请求生效。");
  } catch (error) {
    failWrite("skills", message(error));
  }
}

async function refreshMcp() {
  const scoped = scope.value;
  if (!props.data || !scoped) return;
  mcp.value = readMcpServers(await props.data.get(CAPABILITY_PATHS.mcpServers, scoped));
  syncMcpForms();
}

function syncMcpForms() {
  const next: typeof mcpForms.value = {};
  for (const server of mcp.value?.servers ?? []) {
    next[server.serverId] = mcpForms.value[server.serverId] ?? {
      enabled: server.enabled,
      displayName: server.name,
      command: "",
      cwd: "",
      argsText: "",
    };
  }
  mcpForms.value = next;
}

/**
 * Toggle one plugin. The reload note is not guessed: it quotes what the backend
 * catalog says afterwards, including a `pending_activation` state that still
 * needs a runtime reload.
 */
function togglePlugin(pluginId: string, enabled: boolean) {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", `plugin:${pluginId}:${enabled}`, async () => {
    await setPluginEnabled(source, pluginId, enabled);
    await refreshPlugins();
    const row = pluginCatalog.value?.plugins.find((plugin) => plugin.id === pluginId);
    const state = row ? (row.enabled ? "已启用" : "已停用") : "状态读不到";
    const tail = row?.pendingActivation ? "，但标着「待激活」，需要重载插件运行时。" : "。";
    noted("plugin", `${pluginId} ${state}${tail}`);
  });
}

function reloadPlugins() {
  const source = props.data;
  if (!source) return;
  void runWrite("plugin", "plugin:restart", async () => {
    await restartPluginRuntime(source);
    await refreshPlugins();
    const status = pluginCatalog.value?.status || "未提供状态";
    const pending = pluginCatalog.value?.plugins.filter((plugin) => plugin.pendingActivation).length ?? 0;
    noted(
      "plugin",
      pending ? `插件运行时已重载，但仍有 ${pending} 个标着「待激活」。` : `插件运行时已重载（${status}）。`,
    );
  });
}

function changeMcp(serverId: string, action: "enable" | "disable" | "restart") {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  void runWrite("mcp", `mcp:${serverId}:${action}`, async () => {
    await changeMcpServer(source, scoped, serverId, action);
    await refreshMcp();
    const row = mcp.value?.servers.find((server) => server.serverId === serverId);
    const what = action === "restart" ? "已重启" : action === "enable" ? "已启用" : "已停用";
    noted("mcp", `${row?.name || serverId} ${what}${row ? `，现在报「${row.status}」` : ""}。`);
  });
}

function discoverMcp(serverId: string) {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  void runWrite("mcp", `mcp:${serverId}:discover`, async () => {
    await discoverMcpServer(source, scoped, serverId);
    await refreshMcp();
    const row = mcp.value?.servers.find((server) => server.serverId === serverId);
    noted("mcp", `${row?.name || serverId} 工具发现完成（${row?.toolCount ?? 0} 个工具）。`);
  });
}

function saveMcpConfig(serverId: string) {
  const source = props.data;
  const scoped = scope.value;
  const form = mcpForms.value[serverId];
  if (!source || !scoped || !form) return;
  void runWrite("mcp", `mcp:${serverId}:config`, async () => {
    const args = form.argsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    await saveMcpServerConfig(source, scoped, serverId, {
      enabled: form.enabled,
      displayName: form.displayName,
      command: form.command,
      cwd: form.cwd,
      args,
    });
    await refreshMcp();
    noted("mcp", `MCP 服务器 ${serverId} 配置已保存。`);
  });
}

function addMcpServer() {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  const serverId = newMcpForm.value.serverId.trim();
  void runWrite("mcp", "mcp:new:config", async () => {
    const args = newMcpForm.value.argsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    await saveMcpServerConfig(source, scoped, serverId, {
      enabled: newMcpForm.value.enabled,
      displayName: newMcpForm.value.displayName || serverId,
      command: newMcpForm.value.command,
      cwd: newMcpForm.value.cwd,
      args,
    });
    newMcpForm.value = { serverId: "", displayName: "", command: "", cwd: "", argsText: "", enabled: true };
    newMcpOpen.value = false;
    await refreshMcp();
    noted("mcp", `已添加 MCP 服务器 ${serverId}。`);
  });
}

function removeMcp(server: McpServerRow) {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  if (mcpRemoveConfirmId.value !== server.serverId) {
    mcpRemoveConfirmId.value = server.serverId;
    return;
  }
  mcpRemoveConfirmId.value = "";
  void runWrite("mcp", `mcp:${server.serverId}:remove`, async () => {
    await removeMcpServer(source, scoped, server.serverId);
    await refreshMcp();
    noted("mcp", `已移除 MCP 连接 ${server.name}。`);
  });
}

function syncProviderForms(rows: ProviderConfigRow[]) {
  const next: typeof providerForms.value = {};
  for (const row of rows) {
    next[row.id] = {
      enabled: row.enabled,
      endpoint: row.endpoint || row.defaultEndpoint,
    };
  }
  providerForms.value = next;
}

function syncWorkflowForms(rows: WorkflowConfigRow[]) {
  const next: typeof workflowForms.value = {};
  for (const row of rows) {
    next[row.workflowId] = {
      enabled: row.enabled,
      workflowPath: row.workflowPath || row.defaultWorkflowPath,
      inputImageSlot: row.inputImageSlot,
      outputImageSlot: row.outputImageSlot,
    };
  }
  workflowForms.value = next;
}

async function loadAdvancedServices() {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  try {
    const list = readCapabilityProviders(await source.get(CAPABILITY_PATHS.providers, scoped));
    providerConfigs.value = list;
    syncProviderForms(list.providers);
  } catch (error) {
    failWrite("providers", message(error));
  }
  try {
    const list = readWorkflows(await source.get(CAPABILITY_PATHS.workflows, scoped));
    workflowConfigs.value = list;
    syncWorkflowForms(list.workflows);
  } catch (error) {
    failWrite("workflows", message(error));
  }
}

function toggleAdvancedServices(event: Event) {
  const open = (event.currentTarget as HTMLDetailsElement | null)?.open ?? false;
  advancedServicesOpen.value = open;
  if (open && ready.value && scope.value) {
    void loadAdvancedServices();
  }
}

function saveOneProvider(providerId: string) {
  const source = props.data;
  const scoped = scope.value;
  const form = providerForms.value[providerId];
  if (!source || !scoped || !form) return;
  void runWrite("providers", `provider:save:${providerId}`, async () => {
    await saveProviderConfig(source, scoped, providerId, form);
    const list = readCapabilityProviders(await source.get(CAPABILITY_PATHS.providers, scoped));
    providerConfigs.value = list;
    syncProviderForms(list.providers);
    noted("providers", `已保存服务 ${providerId} 配置。`);
  });
}

function checkOneProvider(providerId: string) {
  const source = props.data;
  const scoped = scope.value;
  const form = providerForms.value[providerId];
  if (!source || !scoped) return;
  void runWrite("providers", `provider:health:${providerId}`, async () => {
    const res = await checkProviderHealth(source, scoped, providerId, form?.endpoint ?? "");
    const list = readCapabilityProviders(await source.get(CAPABILITY_PATHS.providers, scoped));
    providerConfigs.value = list;
    syncProviderForms(list.providers);
    noted("providers", `连通检查：${res.status || (res.ok ? "可用" : "不可用")}`);
  });
}

function saveOneWorkflow(workflowId: string) {
  const source = props.data;
  const scoped = scope.value;
  const form = workflowForms.value[workflowId];
  if (!source || !scoped || !form) return;
  void runWrite("workflows", `workflow:save:${workflowId}`, async () => {
    await saveWorkflowConfig(source, scoped, workflowId, form);
    const list = readWorkflows(await source.get(CAPABILITY_PATHS.workflows, scoped));
    workflowConfigs.value = list;
    syncWorkflowForms(list.workflows);
    noted("workflows", `工作流 ${workflowId} 绑定已保存。`);
  });
}

function validateOneWorkflow(workflowId: string) {
  const source = props.data;
  const scoped = scope.value;
  if (!source || !scoped) return;
  void runWrite("workflows", `workflow:validate:${workflowId}`, async () => {
    const res = await validateWorkflowConfig(source, scoped, workflowId);
    const list = readWorkflows(await source.get(CAPABILITY_PATHS.workflows, scoped));
    workflowConfigs.value = list;
    syncWorkflowForms(list.workflows);
    noted("workflows", `工作流校验：${res.status || (res.ok ? "通过" : "未通过")}`);
  });
}

async function reload() {
  const source = props.data;
  if (!source || !props.connected) return;
  const current = ++generation;
  const isCurrent = () => !disposed && current === generation;

  loading.value = true;
  errors.value = {};

  const run = async (key: string, task: () => Promise<void>) => {
    try {
      await task();
    } catch (error) {
      if (isCurrent()) errors.value = { ...errors.value, [key]: message(error) };
    }
  };

  const scoped = scope.value;
  const tools = toolScope.value;

  await Promise.all([
    run("snapshot", async () => {
      const payload = await source.get(CAPABILITY_PATHS.snapshot);
      if (!isCurrent()) return;
      backend.value = readBackendSnapshot(payload);
      inventory.value = readToolInventory(payload);
    }),
    run("model", async () => {
      const payload = await source.get(CAPABILITY_PATHS.modelService);
      if (!isCurrent()) return;
      model.value = readModelSummary(payload);
    }),
    run("plugins", async () => {
      const payload = await source.get(CAPABILITY_PATHS.plugins);
      if (!isCurrent()) return;
      pluginCatalog.value = readPlugins(payload);
    }),
    scoped
      ? run("policy", async () => {
          const payload = await source.get(CAPABILITY_PATHS.approvalPolicy, scoped);
          if (!isCurrent()) return;
          policy.value = readApprovalPolicy(payload);
        })
      : Promise.resolve(),
    scoped
      ? run("mcp", async () => {
          const payload = await source.get(CAPABILITY_PATHS.mcpServers, scoped);
          if (!isCurrent()) return;
          mcp.value = readMcpServers(payload);
          syncMcpForms();
        })
      : Promise.resolve(),
    run("skills", async () => {
      const payload = await source.get(CAPABILITY_PATHS.skills);
      if (!isCurrent()) return;
      skillsCatalog.value = readSkillsCatalog(payload);
    }),
    scoped
      ? run("approvals", async () => {
          const payload = await source.get(CAPABILITY_PATHS.approvalRequests, { ...scoped, limit: 20 });
          if (!isCurrent()) return;
          approvals.value = readApprovalRequests(payload);
        })
      : Promise.resolve(),
    tools
      ? run("exposure", async () => {
          const payload = await source.get(CAPABILITY_PATHS.toolExposure, tools);
          if (!isCurrent()) return;
          exposure.value = readExposure(payload);
        })
      : Promise.resolve(),
  ]);

  if (isCurrent() && pluginInstallOpen.value) {
    await loadPluginAdvanced(true);
  }
  if (isCurrent() && advancedServicesOpen.value && scoped) {
    await loadAdvancedServices();
  }
  if (isCurrent()) loading.value = false;
}

onMounted(() => {
  void reload();
});

onBeforeUnmount(() => {
  disposed = true;
  generation += 1;
});

watch(
  () => [props.connected, props.data, props.identity?.sessionId, props.identity?.profileUserId, props.identity?.characterPackId],
  () => {
    void reload();
  },
);
</script>

<template>
  <div class="capabilities-page">
    <p v-if="!ready" class="state-block">未连接后端，能力数据不可用。</p>

    <template v-else>
      <div class="summary">
        <div class="summary-head">
          <h2>结论</h2>
          <button type="button" class="text-button" :disabled="loading" @click="reload">
            {{ loading ? "读取中…" : "重新读取" }}
          </button>
        </div>
        <div v-if="conclusion.length" class="summary-grid">
          <div v-for="item in conclusion" :key="item.key" class="summary-cell" :data-tone="item.tone">
            <span class="summary-label">{{ item.label }}</span>
            <strong class="summary-value">{{ item.value }}</strong>
            <span v-if="item.detail" class="summary-detail">{{ item.detail }}</span>
          </div>
        </div>
        <p v-else class="note" role="status">
          {{ loading ? "正在读取后端数据……" : "还没有读到任何一项能力数据。" }}
        </p>
      </div>

      <ul v-if="errorList.length" class="error-list" role="alert">
        <li v-for="item in errorList" :key="item.key">
          <span class="error-source">{{ item.label }}</span>{{ item.message }}
        </li>
      </ul>

      <section class="block">
        <header class="block-head">
          <h2>工具与命令</h2>
          <span v-if="inventoryView" class="block-meta">{{ inventoryView.tools.length }} 个工具</span>
        </header>
        <template v-if="inventoryView">
          <details class="tech-details">
            <summary class="tech-summary">
              <span>展开技术详情</span>
              <span v-if="inventoryTechSummary" class="tech-summary-meta">{{ inventoryTechSummary }}</span>
            </summary>
            <div class="tech-body">
              <p v-if="inventoryView.modules.length" class="row">
                <span class="row-label">生效模块</span>
                <span class="row-value">{{ inventoryView.modules.join("、") }}</span>
              </p>
              <p v-if="inventoryView.layers.length" class="row">
                <span class="row-label">工具分层</span>
                <span class="row-value">{{ inventoryView.layers.join("、") }}</span>
              </p>
              <p v-if="inventoryView.declared.length" class="row">
                <span class="row-label">桌面端能力</span>
                <span class="row-value">{{ inventoryView.declared.join("、") }}</span>
              </p>
              <ul v-if="inventoryView.tools.length" class="chips">
                <li v-for="name in inventoryView.tools" :key="name" class="chip">{{ name }}</li>
              </ul>
              <p v-else class="note">后端没有返回工具名清单。</p>
            </div>
          </details>
        </template>
        <p v-else-if="loading" class="note">正在读取工具清单…</p>
        <p v-else class="note">
          工具清单未提供：{{ reasonLabel(inventory?.reason ?? "") || "诊断数据不可用" }}
        </p>

        <div class="sub">
          <h3>发布档位</h3>
          <template v-if="exposureView">
            <p class="row">
              <span class="row-label">分档</span>
              <span class="row-value">{{ exposureModeSummary || "未提供" }}</span>
            </p>
            <p v-if="exposureView.pendingCount" class="row">
              <span class="row-label">待生效</span>
              <span class="row-value">{{ exposureView.pendingCount }} 个工具在下一次请求时切换</span>
            </p>
            <p class="note">
              按来源整组调整，只作用于本会话；选完即保存，下一次请求或工具集重建时生效。
            </p>
            <ul class="rows">
              <li v-for="group in exposureGroups" :key="group.source" class="list-row group-row">
                <span class="list-main">{{ group.source }}</span>
                <span class="list-meta">{{ group.count }} 个 · {{ group.modes }}</span>
                <span v-if="group.pendingCount" class="list-tag" data-tone="warn">
                  {{ group.pendingCount }} 待生效
                </span>
                <span class="group-actions">
                  <button
                    v-for="mode in SAVED_EXPOSURE_MODES"
                    :key="mode"
                    type="button"
                    class="mode-button"
                    :disabled="Boolean(writeBusy)"
                    :data-busy="writeBusy === `exposure:${group.source}:${mode}`"
                    @click="applyGroupMode(group, mode)"
                  >
                    {{ exposureModeLabel(mode) }}
                  </button>
                  <button
                    type="button"
                    class="mode-button reset"
                    :disabled="Boolean(writeBusy)"
                    :data-busy="writeBusy === `exposure:${group.source}:reset`"
                    @click="resetGroup(group)"
                  >
                    恢复默认
                  </button>
                </span>
              </li>
            </ul>
            <p v-if="writeErrors.exposure" class="write-line error">{{ writeErrors.exposure }}</p>
            <p v-else-if="writeNotices.exposure" class="write-line">{{ writeNotices.exposure }}</p>
          </template>
          <p v-else-if="!toolScope" class="note">
            发布档位需要会话与角色包身份（session / character pack），当前设置页没有传入，因此没有发起读取。
          </p>
          <p v-else-if="loading" class="note">正在读取发布档位…</p>
          <p v-else class="note">
            发布档位未提供：{{ reasonLabel(exposure?.reason ?? "") || "后端未返回档位数据" }}
          </p>
        </div>
      </section>

      <section class="block">
        <header class="block-head">
          <h2>插件</h2>
          <span v-if="pluginView" class="block-meta">
            {{ pluginView.plugins.length }} 个插件
            <template v-if="pluginView.status"> · {{ pluginView.status }}</template>
          </span>
          <button
            v-if="pluginView && connected"
            type="button"
            class="mode-button"
            :disabled="Boolean(writeBusy)"
            :data-busy="writeBusy === 'plugin:restart'"
            title="按已保存的选择重建插件运行时，不安装、不回滚"
            @click="reloadPlugins"
          >
            {{ writeBusy === "plugin:restart" ? "重载中…" : "重载插件运行时" }}
          </button>
        </header>
        <template v-if="pluginView">
          <ul v-if="pluginView.plugins.length" class="rows">
            <li v-for="plugin in pluginView.plugins" :key="plugin.id" class="list-row">
              <span class="list-main">{{ plugin.id }}</span>
              <span v-if="plugin.version" class="list-meta">v{{ plugin.version }}</span>
              <span class="list-tag" :data-tone="plugin.enabled ? 'ok' : 'neutral'">
                {{ plugin.enabled ? "已启用" : "未启用" }}
              </span>
              <span v-if="plugin.runtimeStatus" class="list-tag" data-tone="neutral">
                {{ plugin.runtimeStatus }}
              </span>
              <span v-if="plugin.source" class="list-meta">{{ plugin.source }}</span>
              <span v-if="plugin.pendingActivation" class="list-tag" data-tone="warn">待激活</span>
              <span v-if="plugin.reason" class="list-meta">{{ reasonLabel(plugin.reason) }}</span>
              <span v-if="connected" class="group-actions">
                <button
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy)"
                  :data-busy="writeBusy === `plugin:${plugin.id}:${!plugin.enabled}`"
                  @click="togglePlugin(plugin.id, !plugin.enabled)"
                >
                  {{ plugin.enabled ? "停用" : "启用" }}
                </button>
              </span>
              <span class="list-meta plugin-contribution">
                能力 {{ plugin.contributions.capabilities.length }} · 命令 {{ plugin.contributions.commands.length }} ·
                Skill {{ plugin.contributions.skills.length }} · 钩子 {{ plugin.contributions.hooks.length }}
              </span>
              <details class="adv-details full-row" @toggle="onPluginDetailsToggle(plugin, $event)">
                <summary>
                  <span>详情、连接与版本操作</span>
                  <span v-if="plugin.contributions.connections.length" class="list-meta">
                    · {{ plugin.contributions.connections.length }} 项连接配置
                  </span>
                </summary>
                <div class="adv-body">
                  <p v-if="plugin.permissions.length" class="note">
                    申请权限：<code>{{ plugin.permissions.join("、") }}</code>
                  </p>
                  <ul v-if="plugin.dependencyErrors.length" class="adv-sublist">
                    <li v-for="(dep, idx) in plugin.dependencyErrors" :key="idx" class="note">
                      依赖未满足：{{ dep.serviceId || dep.requiredService || "服务" }}
                      <template v-if="dep.selectedProvider">（{{ dep.selectedProvider }}）</template>
                      <template v-if="dep.reason"> · {{ reasonLabel(dep.reason) }}</template>
                    </li>
                  </ul>
                  <div
                    v-for="decl in plugin.contributions.connections"
                    :key="decl.name"
                    class="adv-subcard"
                  >
                    <div class="adv-subhead">
                      <strong>{{ decl.name }}</strong>
                      <span class="list-meta">
                        v{{ decl.version }}<template v-if="decl.description"> · {{ decl.description }}</template>
                      </span>
                      <span
                        v-if="connectionStates[connectionKey(plugin.id, decl.name)]"
                        class="list-tag"
                        :data-tone="connectionStates[connectionKey(plugin.id, decl.name)].enabled ? 'ok' : 'neutral'"
                      >
                        {{ connectionStates[connectionKey(plugin.id, decl.name)].status }}
                      </span>
                    </div>
                    <p
                      v-if="connectionStates[connectionKey(plugin.id, decl.name)]?.loading"
                      class="note"
                    >
                      正在读取连接配置…
                    </p>
                    <p
                      v-else-if="connectionStates[connectionKey(plugin.id, decl.name)]?.error"
                      class="write-line error"
                    >
                      {{ connectionStates[connectionKey(plugin.id, decl.name)].error }}
                    </p>
                    <template v-else-if="connectionDrafts[connectionKey(plugin.id, decl.name)]">
                      <label class="adv-toggle">
                        <input
                          v-model="connectionDrafts[connectionKey(plugin.id, decl.name)].enabled"
                          type="checkbox"
                        />
                        <span>启用连接</span>
                      </label>
                      <div class="adv-form-grid">
                        <label
                          v-for="(schema, fieldKey) in decl.properties"
                          :key="fieldKey"
                          class="adv-field"
                        >
                          <span>
                            {{ schema.title }}
                            <template v-if="decl.required.includes(fieldKey)"> *</template>
                            <template v-if="decl.privateFields.includes(fieldKey)">（私密）</template>
                          </span>
                          <input
                            v-if="schema.type === 'boolean'"
                            v-model="connectionDrafts[connectionKey(plugin.id, decl.name)].values[fieldKey]"
                            type="checkbox"
                          />
                          <select
                            v-else-if="schema.enumOptions.length"
                            v-model="connectionDrafts[connectionKey(plugin.id, decl.name)].values[fieldKey]"
                          >
                            <option v-for="opt in schema.enumOptions" :key="opt" :value="opt">{{ opt }}</option>
                          </select>
                          <input
                            v-else
                            v-model="connectionDrafts[connectionKey(plugin.id, decl.name)].values[fieldKey]"
                            :type="decl.privateFields.includes(fieldKey) ? 'password' : schema.type === 'number' || schema.type === 'integer' ? 'number' : 'text'"
                            :placeholder="decl.privateFields.includes(fieldKey) && connectionStates[connectionKey(plugin.id, decl.name)].configuredPrivateFields.includes(fieldKey) ? '已配置，留空保持不变' : schema.description || ''"
                            autocomplete="off"
                          />
                          <label
                            v-if="decl.privateFields.includes(fieldKey) && connectionStates[connectionKey(plugin.id, decl.name)].configuredPrivateFields.includes(fieldKey)"
                            class="adv-inline-check"
                          >
                            <input
                              v-model="connectionDrafts[connectionKey(plugin.id, decl.name)].clearFields[fieldKey]"
                              type="checkbox"
                            />
                            <span>清除已存密钥</span>
                          </label>
                        </label>
                      </div>
                      <div class="adv-actions">
                        <button
                          type="button"
                          class="mode-button"
                          :disabled="Boolean(writeBusy)"
                          @click="saveConnection(plugin, decl)"
                        >
                          保存连接
                        </button>
                      </div>
                    </template>
                  </div>
                  <div v-if="plugin.rollbackAvailable || plugin.source === 'managed'" class="adv-actions">
                    <button
                      v-if="plugin.rollbackAvailable"
                      type="button"
                      class="mode-button"
                      :disabled="Boolean(writeBusy)"
                      @click="rollbackOnePlugin(plugin.id)"
                    >
                      回滚版本
                    </button>
                    <template v-if="plugin.source === 'managed'">
                      <button
                        type="button"
                        class="mode-button danger"
                        :disabled="Boolean(writeBusy)"
                        @click="uninstallOnePlugin(plugin.id)"
                      >
                        {{ uninstallConfirmId === plugin.id ? "再次点击确认卸载" : "卸载插件" }}
                      </button>
                      <button
                        v-if="uninstallConfirmId === plugin.id"
                        type="button"
                        class="mode-button reset"
                        @click="uninstallConfirmId = ''"
                      >
                        取消
                      </button>
                    </template>
                  </div>
                </div>
              </details>
            </li>
          </ul>
          <p v-else class="note">插件目录为空：后端一个插件都没有登记。</p>

          <details class="adv-details" @toggle="togglePluginInstallPanel">
            <summary>安装与市场（高级）</summary>
            <div class="adv-body">
              <div v-if="pluginManagement?.dependencySupplyKind" class="note">
                依赖供应：{{ pluginManagement.dependencySupplyKind }}（{{ pluginManagement.dependencySupplyStatus || "未知" }}）
              </div>
              <div class="adv-form-row">
                <input
                  v-model="pluginStagePath"
                  class="adv-input"
                  type="text"
                  placeholder="插件源码目录或 .whl 文件路径"
                  autocomplete="off"
                />
                <button
                  v-if="capabilitiesPort"
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy)"
                  @click="pickPluginLocalPath('source')"
                >
                  选源码目录
                </button>
                <button
                  v-if="capabilitiesPort"
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy)"
                  @click="pickPluginLocalPath('wheel')"
                >
                  选 wheel
                </button>
                <button
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy) || !pluginStagePath.trim()"
                  @click="stageLocalPlugin('wheel')"
                >
                  检查 wheel
                </button>
                <button
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy) || !pluginStagePath.trim()"
                  @click="stageLocalPlugin('source')"
                >
                  检查源码
                </button>
              </div>
              <div v-if="pluginManagement?.stages.length" class="adv-subcard">
                <div class="adv-subhead">
                  <strong>待确认的暂存候选</strong>
                  <span class="list-meta">{{ pluginManagement.stages.length }} 项</span>
                </div>
                <ul class="rows">
                  <li v-for="stage in pluginManagement.stages" :key="stage.stageId" class="list-row">
                    <span class="list-main">{{ stage.pluginId || stage.distributionName || stage.stageId }}</span>
                    <span v-if="stage.version" class="list-meta">v{{ stage.version }}</span>
                    <span class="list-tag" :data-tone="stage.ok ? 'ok' : 'err'">{{ stage.ok ? "探测通过" : "无效候选" }}</span>
                    <span v-if="stage.reason" class="list-meta">{{ reasonLabel(stage.reason) }}</span>
                    <span v-if="stage.permissions.length" class="list-meta full-row">
                      权限：<code>{{ stage.permissions.join("、") }}</code>
                    </span>
                    <span class="group-actions">
                      <button
                        type="button"
                        class="mode-button reset"
                        :disabled="Boolean(writeBusy)"
                        @click="discardStage(stage.stageId)"
                      >
                        丢弃
                      </button>
                      <button
                        v-if="stage.ok"
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy)"
                        @click="installStage(stage.stageId, stage.permissions)"
                      >
                        确认权限并安装
                      </button>
                    </span>
                  </li>
                </ul>
              </div>
              <div class="adv-subcard">
                <div class="adv-subhead">
                  <strong>插件市场</strong>
                  <button
                    type="button"
                    class="mode-button"
                    :disabled="Boolean(writeBusy)"
                    @click="refreshPluginMarket"
                  >
                    刷新市场
                  </button>
                </div>
                <ul v-if="pluginMarket?.available && pluginMarket.entries.length" class="rows">
                  <li v-for="item in pluginMarket.entries" :key="item.pluginId" class="list-row">
                    <span class="list-main">{{ item.displayName }}</span>
                    <span class="list-meta">{{ item.pluginId }} · v{{ item.version }}</span>
                    <span v-if="item.installedVersion" class="list-tag" data-tone="ok">已装 v{{ item.installedVersion }}</span>
                    <span class="group-actions">
                      <button
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy)"
                        @click="stageMarket(item.pluginId, item.digest)"
                      >
                        获取并检查
                      </button>
                    </span>
                    <span v-if="item.summary" class="list-meta full-row">{{ item.summary }}</span>
                  </li>
                </ul>
                <p v-else class="note">
                  {{ pluginMarket ? (pluginMarket.reason ? reasonLabel(pluginMarket.reason) : "市场目录为空。") : "展开时自动读取市场目录。" }}
                </p>
              </div>
            </div>
          </details>
        </template>
        <p v-else-if="loading" class="note">正在读取插件目录…</p>
        <p v-else class="note">插件目录未提供：{{ reasonLabel(pluginCatalog?.reason ?? "") || "后端未返回" }}</p>
        <p v-if="writeErrors.plugin" class="write-line error">{{ writeErrors.plugin }}</p>
        <p v-else-if="writeNotices.plugin" class="write-line">{{ writeNotices.plugin }}</p>
      </section>

      <section class="block">
        <header class="block-head">
          <h2>Skills</h2>
          <span v-if="skillsView" class="block-meta">
            共 {{ skillsView.total }} 个（内置 {{ skillsView.bundled }} · 用户 {{ skillsView.managed }}）
          </span>
          <span v-else-if="pluginSkillNames.length" class="block-meta">{{ pluginSkillNames.length }} 个来自插件</span>
          <button
            v-if="capabilitiesPort"
            type="button"
            class="mode-button"
            @click="openSkillsDir"
          >
            用户 Skill 目录
          </button>
        </header>
        <template v-if="skillsView">
          <p class="note">
            每个子目录包含合法的 SKILL.md 即可被下一次模型请求读取；Skill 不会获得额外权限。
          </p>
          <details v-if="skillsView.entries.length" class="adv-details">
            <summary>查看 {{ skillsView.entries.length }} 个已登记 Skill</summary>
            <ul class="rows">
              <li v-for="skill in skillsView.entries" :key="skill.name" class="list-row">
                <span class="list-main">{{ skill.name }}</span>
                <span class="list-tag" :data-tone="skill.source === 'managed' ? 'ok' : 'neutral'">
                  {{ skill.source === "managed" ? "用户" : "内置" }}
                </span>
                <span v-if="skill.resourceCount" class="list-meta">{{ skill.resourceCount }} 个资源</span>
                <span v-if="skill.description" class="list-meta full-row">{{ skill.description }}</span>
              </li>
            </ul>
          </details>
          <p v-else class="note">当前没有登记任何 Skill。</p>
        </template>
        <p v-else class="note">
          尚未读到完整 Skill 目录（如果刚更新了代码，重启后端后可通过 <code>/capabilities/skills</code> 读取）。
        </p>
        <template v-if="pluginSkillNames.length">
          <p class="row">
            <span class="row-label">插件提供的 Skill</span>
            <span class="row-value">{{ pluginSkillNames.join("、") }}</span>
          </p>
        </template>
        <p v-if="writeErrors.skills" class="write-line error">{{ writeErrors.skills }}</p>
        <p v-else-if="writeNotices.skills" class="write-line">{{ writeNotices.skills }}</p>
      </section>

      <section class="block">
        <header class="block-head">
          <h2>MCP</h2>
          <span v-if="mcpView" class="block-meta">{{ mcpView.servers.length }} 个服务器</span>
          <button
            v-if="scope && mcpView"
            type="button"
            class="mode-button"
            @click="newMcpOpen = !newMcpOpen"
          >
            {{ newMcpOpen ? "收起新增" : "新增本地 MCP" }}
          </button>
        </header>
        <div v-if="newMcpOpen && scope" class="adv-subcard">
          <div class="adv-form-grid">
            <label class="adv-field">
              <span>服务器 ID *</span>
              <input v-model="newMcpForm.serverId" type="text" placeholder="例如 my-mcp" autocomplete="off" />
            </label>
            <label class="adv-field">
              <span>显示名称</span>
              <input v-model="newMcpForm.displayName" type="text" placeholder="可选" autocomplete="off" />
            </label>
            <label class="adv-field">
              <span>Host 启动命令 *</span>
              <input v-model="newMcpForm.command" type="text" placeholder="例如 npx 或 python" autocomplete="off" />
            </label>
            <label class="adv-field">
              <span>工作目录</span>
              <input v-model="newMcpForm.cwd" type="text" placeholder="可选" autocomplete="off" />
            </label>
          </div>
          <label class="adv-field">
            <span>启动参数（每行一个）</span>
            <textarea v-model="newMcpForm.argsText" rows="2" placeholder="-m&#10;my_server"></textarea>
          </label>
          <div class="adv-actions">
            <button
              type="button"
              class="mode-button"
              :disabled="Boolean(writeBusy) || !newMcpForm.serverId.trim() || !newMcpForm.command.trim()"
              @click="addMcpServer"
            >
              保存新增
            </button>
          </div>
        </div>
        <template v-if="mcpView">
          <ul v-if="mcpView.servers.length" class="rows">
            <li v-for="server in mcpView.servers" :key="server.serverId" class="list-row">
              <span class="list-main">{{ server.name }}</span>
              <span class="list-tag" :data-tone="server.status === 'ready' ? 'ok' : 'neutral'">
                {{ server.status || "未提供" }}
              </span>
              <span v-if="server.transport" class="list-meta">{{ server.transport }}</span>
              <span v-if="server.toolCount !== null" class="list-meta">{{ server.toolCount }} 个工具</span>
              <span v-if="!server.enabled" class="list-meta">未启用</span>
              <span v-if="server.reason" class="list-meta">{{ reasonLabel(server.reason) }}</span>
              <span v-if="scope" class="group-actions">
                <button
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy) || !server.configured"
                  :data-busy="writeBusy === `mcp:${server.serverId}:discover`"
                  @click="discoverMcp(server.serverId)"
                >
                  发现工具
                </button>
                <button
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy)"
                  @click="changeMcp(server.serverId, server.enabled ? 'disable' : 'enable')"
                >
                  {{ server.enabled ? "停用" : "启用" }}
                </button>
                <button
                  type="button"
                  class="mode-button"
                  :disabled="Boolean(writeBusy)"
                  :data-busy="writeBusy === `mcp:${server.serverId}:restart`"
                  @click="changeMcp(server.serverId, 'restart')"
                >
                  重启
                </button>
              </span>
              <details v-if="scope && mcpForms[server.serverId]" class="adv-details full-row">
                <summary>编辑启动命令或移除连接</summary>
                <div class="adv-body">
                  <template v-if="server.executionLocation === 'remote' || server.transport === 'streamable_http'">
                    <p class="note">远程 MCP 地址与认证不在页面回显，可通过下方移除连接。</p>
                  </template>
                  <template v-else>
                    <div class="adv-form-grid">
                      <label class="adv-field">
                        <span>显示名称</span>
                        <input v-model="mcpForms[server.serverId].displayName" type="text" autocomplete="off" />
                      </label>
                      <label class="adv-field">
                        <span>Host 启动命令（填写即替换）</span>
                        <input
                          v-model="mcpForms[server.serverId].command"
                          type="text"
                          :placeholder="server.commandName || 'npx / python'"
                          autocomplete="off"
                        />
                      </label>
                      <label class="adv-field">
                        <span>工作目录</span>
                        <input v-model="mcpForms[server.serverId].cwd" type="text" placeholder="留空使用默认" autocomplete="off" />
                      </label>
                    </div>
                    <label class="adv-field">
                      <span>启动参数（每行一个）</span>
                      <textarea v-model="mcpForms[server.serverId].argsText" rows="2"></textarea>
                    </label>
                    <div class="adv-actions">
                      <button
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy) || !mcpForms[server.serverId].command.trim()"
                        @click="saveMcpConfig(server.serverId)"
                      >
                        替换配置
                      </button>
                    </div>
                  </template>
                  <div class="adv-actions">
                    <button
                      type="button"
                      class="mode-button danger"
                      :disabled="Boolean(writeBusy)"
                      @click="removeMcp(server)"
                    >
                      {{ mcpRemoveConfirmId === server.serverId ? "再次点击确认移除" : "移除连接" }}
                    </button>
                    <button
                      v-if="mcpRemoveConfirmId === server.serverId"
                      type="button"
                      class="mode-button reset"
                      @click="mcpRemoveConfirmId = ''"
                    >
                      取消
                    </button>
                  </div>
                </div>
              </details>
            </li>
          </ul>
          <p v-else class="note">后端没有登记 MCP 服务器。</p>
        </template>
        <p v-else-if="!scope" class="note">
          MCP 登记按档案存放，需要会话与档案身份；当前设置页没有传入，因此没有发起读取。
        </p>
        <p v-else-if="loading" class="note">正在读取 MCP 登记…</p>
        <p v-else class="note">MCP 未提供：{{ reasonLabel(mcp?.reason ?? "") || "后端未返回" }}</p>
        <p v-if="writeErrors.mcp" class="write-line error">{{ writeErrors.mcp }}</p>
        <p v-else-if="writeNotices.mcp" class="write-line">{{ writeNotices.mcp }}</p>
      </section>

      <section class="block">
        <header class="block-head">
          <h2>权限策略</h2>
          <span v-if="policyView?.updatedAt" class="block-meta">更新于 {{ policyView.updatedAt }}</span>
        </header>
        <template v-if="policyView">
          <ul class="rows">
            <li v-for="family in policyView.families" :key="family.id" class="list-row policy-row">
              <span class="list-main">{{ family.label }}</span>
              <span class="list-tag" :data-tone="family.mode === 'disabled' ? 'err' : family.mode === 'ask_each_time' ? 'warn' : 'ok'">
                {{ family.modeLabel }}
              </span>
              <span class="list-meta">{{ family.summary }}</span>
              <span v-if="writableFamilies.has(family.id)" class="group-actions">
                <button
                  v-for="option in family.availableModes"
                  :key="option.id"
                  type="button"
                  class="mode-button"
                  :data-active="family.mode === option.id"
                  :disabled="Boolean(writeBusy)"
                  :data-busy="writeBusy === `policy:${family.id}`"
                  :title="option.summary"
                  @click="applyFamilyMode(family.id, option.id)"
                >
                  {{ option.label || option.id }}
                </button>
              </span>
              <span v-else class="list-meta">
                可选：{{ family.availableModes.map((option) => option.label).join(" / ") || "未提供" }}
                · 这一族目前只能查看
              </span>
            </li>
          </ul>
          <p v-if="writeErrors.policy" class="write-line error">{{ writeErrors.policy }}</p>
          <p v-else-if="writeNotices.policy" class="write-line">{{ writeNotices.policy }}</p>
        </template>
        <p v-else-if="!scope" class="note">
          权限策略按档案存放，需要会话与档案身份；当前设置页没有传入，因此没有发起读取。
        </p>
        <p v-else-if="loading" class="note">正在读取权限策略…</p>
        <p v-else class="note">权限策略未提供：{{ reasonLabel(policy?.reason ?? "") || "后端未返回" }}</p>
      </section>

      <section v-if="pendingRequests.length" class="block">
        <header class="block-head">
          <h2>待确认的授权请求</h2>
          <span class="block-meta">{{ pendingRequests.length }} 条</span>
        </header>
        <ul class="rows">
          <li v-for="request in pendingRequests" :key="request.requestId" class="list-row">
            <span class="list-main">{{ request.title || request.requestId }}</span>
            <span v-if="request.risk" class="list-tag" data-tone="warn">{{ request.risk }}</span>
            <span v-if="request.capabilityId" class="list-meta">{{ request.capabilityId }}</span>
            <span v-if="request.summary" class="list-meta">{{ request.summary }}</span>
            <span v-if="request.createdAt" class="list-meta">{{ request.createdAt }}</span>
            <span class="group-actions">
              <button
                type="button"
                class="mode-button"
                :disabled="Boolean(writeBusy)"
                :data-busy="writeBusy === `approval:${request.requestId}:approved`"
                @click="decide(request.requestId, 'approved')"
              >
                批准
              </button>
              <button
                type="button"
                class="mode-button reset"
                :disabled="Boolean(writeBusy)"
                :data-busy="writeBusy === `approval:${request.requestId}:denied`"
                @click="decide(request.requestId, 'denied')"
              >
                拒绝
              </button>
            </span>
          </li>
        </ul>
        <p v-if="writeErrors.approval" class="write-line error">{{ writeErrors.approval }}</p>
        <p v-else-if="writeNotices.approval" class="write-line">{{ writeNotices.approval }}</p>
      </section>

      <details class="block adv-section" @toggle="toggleAdvancedServices">
        <summary class="adv-section-summary">
          <h2>高级配置：本地服务与 ComfyUI 工作流</h2>
          <span class="block-meta">TTS / ASR / ComfyUI 地址检查与工作流绑定（按需展开）</span>
        </summary>
        <div class="adv-body">
          <div v-if="!scope" class="note">需要会话与档案身份才能读取本地服务与工作流配置。</div>
          <template v-else>
            <div class="sub">
              <h3>本地服务</h3>
              <ul v-if="providerConfigs?.available && providerConfigs.providers.length" class="rows">
                <li v-for="item in providerConfigs.providers" :key="item.id" class="list-row">
                  <span class="list-main">{{ item.name }}</span>
                  <span class="list-tag" :data-tone="item.status === 'ready' || item.status === 'configured' ? 'ok' : 'neutral'">
                    {{ item.status || "未配置" }}
                  </span>
                  <span v-if="item.reason" class="list-meta">{{ reasonLabel(item.reason) }}</span>
                  <div v-if="providerForms[item.id]" class="adv-body full-row">
                    <label class="adv-toggle">
                      <input v-model="providerForms[item.id].enabled" type="checkbox" />
                      <span>启用服务</span>
                    </label>
                    <div class="adv-form-row">
                      <input
                        v-model="providerForms[item.id].endpoint"
                        class="adv-input"
                        type="url"
                        :placeholder="item.defaultEndpoint || 'http://127.0.0.1:...'"
                        autocomplete="off"
                      />
                      <button
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy)"
                        @click="checkOneProvider(item.id)"
                      >
                        检查连接
                      </button>
                      <button
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy)"
                        @click="saveOneProvider(item.id)"
                      >
                        保存配置
                      </button>
                    </div>
                  </div>
                </li>
              </ul>
              <p v-else class="note">展开后将读取本地服务配置。</p>
              <p v-if="writeErrors.providers" class="write-line error">{{ writeErrors.providers }}</p>
              <p v-else-if="writeNotices.providers" class="write-line">{{ writeNotices.providers }}</p>
            </div>

            <div class="sub">
              <h3>本地工作流</h3>
              <ul v-if="workflowConfigs?.available && workflowConfigs.workflows.length" class="rows">
                <li v-for="wf in workflowConfigs.workflows" :key="wf.workflowId" class="list-row">
                  <span class="list-main">{{ wf.name }}</span>
                  <span class="list-tag" :data-tone="wf.executionReady ? 'ok' : 'neutral'">
                    {{ wf.status || "未配置" }}
                  </span>
                  <span v-if="wf.reason" class="list-meta">{{ reasonLabel(wf.reason) }}</span>
                  <div v-if="workflowForms[wf.workflowId]" class="adv-body full-row">
                    <label class="adv-toggle">
                      <input v-model="workflowForms[wf.workflowId].enabled" type="checkbox" />
                      <span>启用工作流</span>
                    </label>
                    <div class="adv-form-grid">
                      <label class="adv-field">
                        <span>工作流文件路径</span>
                        <input
                          v-model="workflowForms[wf.workflowId].workflowPath"
                          type="text"
                          :placeholder="wf.defaultWorkflowPath || 'workflow.json'"
                          autocomplete="off"
                        />
                      </label>
                      <label class="adv-field">
                        <span>输入图像槽位</span>
                        <input v-model="workflowForms[wf.workflowId].inputImageSlot" type="text" placeholder="input_image" />
                      </label>
                      <label class="adv-field">
                        <span>输出图像槽位</span>
                        <input v-model="workflowForms[wf.workflowId].outputImageSlot" type="text" placeholder="output_image" />
                      </label>
                    </div>
                    <div class="adv-actions">
                      <button
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy) || !wf.configured"
                        @click="validateOneWorkflow(wf.workflowId)"
                      >
                        验证绑定
                      </button>
                      <button
                        type="button"
                        class="mode-button"
                        :disabled="Boolean(writeBusy)"
                        @click="saveOneWorkflow(wf.workflowId)"
                      >
                        保存绑定
                      </button>
                    </div>
                  </div>
                </li>
              </ul>
              <p v-else class="note">展开后将读取工作流配置。</p>
              <p v-if="writeErrors.workflows" class="write-line error">{{ writeErrors.workflows }}</p>
              <p v-else-if="writeNotices.workflows" class="write-line">{{ writeNotices.workflows }}</p>
            </div>
          </template>
        </div>
      </details>

      <p class="read-only">
        这里可调整工具档位、权限族、授权请求、插件与 MCP 生命周期，以及折叠区内的插件安装、连接与本地服务/工作流绑定；模型配置在「模型」页。
      </p>
    </template>
  </div>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette must keep showing through. */
.capabilities-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 940px;
  color: var(--text);
  font-size: 15px;
  line-height: 1.75;
}

.state-block {
  margin: 0;
  padding: 18px 20px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
  color: var(--flow-muted);
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

h3 {
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.summary {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

.summary-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(188px, 1fr));
  gap: 10px;
}

.summary-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel-strong) 62%, transparent);
}

.summary-label {
  color: var(--muted);
  font-size: 13px;
}

.summary-value {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.38;
  color: var(--text);
  overflow-wrap: anywhere;
}

.summary-detail {
  color: var(--faint);
  font-size: 13px;
  line-height: 1.6;
}

.summary-cell[data-tone="ok"] .summary-value {
  color: var(--ok);
}

.summary-cell[data-tone="warn"] .summary-value {
  color: var(--warn);
}

.summary-cell[data-tone="err"] .summary-value {
  color: var(--err);
}

.block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg-subtle, rgba(var(--panel-rgb), 0.74));
}

.block-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
}

.block-meta {
  color: var(--faint);
  font-size: 13px;
}

.tech-details {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel-strong) 44%, transparent);
  padding: 8px 12px;
}

.tech-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  cursor: pointer;
  font-size: 13px;
  font-weight: 500;
  color: var(--muted);
  user-select: none;
}

.tech-summary:hover {
  color: var(--text);
}

.tech-summary-meta {
  color: var(--faint);
  font-size: 12px;
  font-weight: 400;
}

.tech-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.sub {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 6px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.row {
  display: flex;
  gap: 10px;
  margin: 0;
  font-size: 15px;
  line-height: 1.75;
}

.row-label {
  flex: none;
  min-width: 84px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.9;
}

.row-value {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--flow-muted);
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 4px 0 0;
  padding: 0;
  list-style: none;
}

.chip {
  padding: 2px 9px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: color-mix(in srgb, var(--panel-strong) 55%, transparent);
  color: var(--flow-muted);
  font-size: 13px;
  line-height: 1.7;
}

.rows {
  display: flex;
  flex-direction: column;
  gap: 0;
  margin: 0;
  padding: 0;
  list-style: none;
}

.list-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  padding: 7px 0;
  border-bottom: 1px solid var(--line);
}

.list-row:last-child {
  border-bottom: 0;
}

.list-main {
  flex: none;
  max-width: 100%;
  font-size: 15px;
  color: var(--text);
  overflow-wrap: anywhere;
}

.list-meta {
  color: var(--faint);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.plugin-contribution {
  flex: 1 1 100%;
}

.policy-row {
  align-items: flex-start;
}

.list-tag {
  flex: none;
  align-self: center;
  padding: 1px 8px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.7;
}

.list-tag[data-tone="ok"] {
  border-color: color-mix(in srgb, var(--ok) 45%, transparent);
  color: var(--ok);
}

.list-tag[data-tone="warn"] {
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
  color: var(--warn);
}

.list-tag[data-tone="err"] {
  border-color: color-mix(in srgb, var(--err) 45%, transparent);
  color: var(--err);
}

.note {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.85;
}

code {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--code-bg);
  color: var(--text);
  font-size: 12px;
}

.error-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 10px 14px;
  border: 1px solid color-mix(in srgb, var(--err) 35%, transparent);
  border-radius: 10px;
  background: color-mix(in srgb, var(--err) 8%, transparent);
  color: var(--err);
  font-size: 13px;
  line-height: 1.7;
  list-style: none;
}

.error-source {
  margin-right: 8px;
  font-weight: 600;
}

.read-only {
  margin: 0;
  padding-top: 10px;
  border-top: 1px solid var(--line);
  color: var(--faint);
  font-size: 13px;
  line-height: 1.85;
}

/* Group controls: one row per source, one row per approval family. */
.group-row {
  align-items: center;
}

.group-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-left: auto;
}

.mode-button {
  padding: 2px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.7;
  cursor: pointer;
  transition: color 120ms ease, border-color 120ms ease, background-color 120ms ease;
}

.mode-button:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line-strong));
  color: var(--text);
}

.mode-button[data-active="true"] {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  background: color-mix(in srgb, var(--accent) 12%, transparent);
  color: var(--text);
}

.mode-button[data-busy="true"] {
  border-style: dashed;
  color: var(--text);
}

.mode-button:disabled {
  cursor: default;
  opacity: 0.55;
}

.mode-button.reset {
  color: var(--faint);
}

.write-line {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.85;
}

.write-line.error {
  color: var(--err);
}

.full-row {
  flex: 1 1 100%;
}

.adv-section-summary {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  cursor: pointer;
  list-style: none;
}

.adv-section-summary::-webkit-details-marker {
  display: none;
}

.adv-details {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--line);
}

.adv-details > summary {
  cursor: pointer;
  color: var(--muted);
  font-size: 13px;
}

.adv-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.adv-subcard {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel-strong) 45%, transparent);
}

.adv-subhead {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.adv-sublist {
  margin: 0;
  padding-left: 16px;
}

.adv-form-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.adv-form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px;
}

.adv-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}

.adv-field input[type="text"],
.adv-field input[type="url"],
.adv-field input[type="password"],
.adv-field input[type="number"],
.adv-field select,
.adv-field textarea,
.adv-input {
  flex: 1 1 220px;
  min-width: 0;
  padding: 5px 8px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.9));
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.adv-toggle,
.adv-inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--text);
}

.adv-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.mode-button.danger {
  border-color: color-mix(in srgb, var(--err) 45%, var(--line-strong));
  color: var(--err);
}
</style>
