/**
 * Shaping and decisions for the 能力 settings page.
 *
 * Everything here comes from a real backend payload read through
 * `SettingsData.get`; a missing field stays missing instead of being defaulted
 * into a plausible-looking number. Route shapes were read from the backend:
 *
 * - `companion_v01/routes/control_center.py`
 *   `/control-center/snapshot` (`runtime.health`, `runtime.diagnostics.capabilities`)
 *   and `/control-center/model-service` (`chatModel`, `providerId`, `status`).
 * - `companion_v01/routes/capabilities_runtime/{approval,mcp,catalog}.py`
 *   `/capabilities/approval-policy` (`approvalPolicy.families[]`),
 *   `/capabilities/approval-requests` (`pendingCount`, `approvalRequests[]`),
 *   `/capabilities/mcp-servers` (`mcpServers[]`), and
 *   `/capabilities/tool-exposure` (`tools[].{targetMode,currentMode,pending}`).
 * - `companion_v01/plugins/management/inventory.py::public_snapshot`
 *   `/plugins/catalog` (`plugins[].{plugin_id,version,source,runtime_status,…}`).
 *
 * Note: `GET /capabilities` (no trailing slash) is still blocked by `policy.rs`
 * `capabilities/` prefix; Skills are read via `GET /capabilities/skills`, while
 * local providers, workflows, plugin staging/market/connections and MCP advanced
 * operations all live under `/capabilities/`, `/plugins/`, or `/admin/`.
 */

import type { SettingsData } from "./data";

export interface SettingsIdentity {
  profileUserId?: string;
  sessionId?: string;
  characterPackId?: string;
}

type UnknownRecord = Record<string, unknown>;

function record(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as UnknownRecord) : {};
}

function text(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : [];
}

function uniqueStrings(value: unknown): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of strings(value)) {
    if (seen.has(item)) continue;
    seen.add(item);
    out.push(item);
  }
  return out;
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function flag(value: unknown): boolean {
  return value === true;
}

/* ------------------------------------------------------------------ *
 * Endpoint paths and scope queries
 * ------------------------------------------------------------------ */

export const CAPABILITY_PATHS = {
  snapshot: "/control-center/snapshot",
  modelService: "/control-center/model-service",
  plugins: "/plugins/catalog",
  approvalPolicy: "/capabilities/approval-policy",
  approvalRequests: "/capabilities/approval-requests",
  mcpServers: "/capabilities/mcp-servers",
  toolExposure: "/capabilities/tool-exposure",
  skills: "/capabilities/skills",
  providers: "/capabilities/providers",
  workflows: "/capabilities/workflows",
  /** Plugin lifecycle lives under the management `admin/` prefix, not `/plugins/`. */
  pluginEnabled: "/admin/plugins",
  pluginRestart: "/admin/plugins/restart",
  pluginStatus: "/admin/plugins/status",
  pluginMarket: "/plugins/market",
  pluginStages: "/admin/plugins/stages",
  pluginStageSource: "/admin/plugins/stages/source",
  pluginMarketStage: "/admin/plugins/market",
} as const;

/**
 * Profile-scoped reads need the live session/profile identity; without it the
 * backend silently answers for `default_session`, which would be *someone
 * else's* answer. Returning null keeps the client from asking at all.
 */
export function profileQuery(identity?: SettingsIdentity): Record<string, string> | null {
  const sessionId = text(identity?.sessionId);
  const profileUserId = text(identity?.profileUserId);
  if (!sessionId || !profileUserId) return null;
  return { user_id: sessionId, real_user_id: profileUserId };
}

/** Tool exposure additionally requires the character pack it was read for. */
export function exposureQuery(identity?: SettingsIdentity): Record<string, string> | null {
  const base = profileQuery(identity);
  const characterPackId = text(identity?.characterPackId);
  if (!base || !characterPackId) return null;
  return { ...base, character_pack_id: characterPackId, client_mode: "desktop_pet" };
}

/* ------------------------------------------------------------------ *
 * Labels
 * ------------------------------------------------------------------ */

const APPROVAL_MODE_LABELS: Record<string, string> = {
  trusted_auto_allow: "直接允许",
  ask_each_time: "每次询问",
  disabled: "关闭",
};

/** Known mode → Chinese label; unknown raw values are shown verbatim, never guessed. */
export function approvalModeLabel(mode: string): string {
  const value = text(mode);
  if (!value) return "未提供";
  return APPROVAL_MODE_LABELS[value] ?? value;
}

const EXPOSURE_MODE_LABELS: Record<string, string> = {
  resident: "常驻",
  on_demand: "按需",
  catalog_only: "仅目录",
  not_published: "未发布",
};

/** `resident` / `on_demand` / `catalog_only` are the only saved modes. */
export function exposureModeLabel(mode: string): string {
  const value = text(mode);
  if (!value) return "未提供";
  return EXPOSURE_MODE_LABELS[value] ?? value;
}

const REASON_LABELS: Record<string, string> = {
  tool_exposure_scope_required: "缺少会话或角色包身份，未发起读取",
  tool_exposure_catalog_unavailable: "后端能力目录当前不可用",
  tool_exposure_client_mode_invalid: "客户端模式不被后端接受",
  tool_exposure_revision_conflict: "档位已被别处改动，刷新后再改",
  tool_exposure_change_invalid: "没有可保存的档位值",
  tool_exposure_session_args_invalid: "后端不接受这组档位参数",
  tool_exposure_ids_invalid: "工具标识格式不对",
  tool_exposure_unknown_ids: "这些工具不在当前能力目录里",
  approval_policy_family_read_only: "这一族权限当前只能查看",
  approval_policy_mode_unknown: "后端不认这个权限模式",
  approval_request_id_required: "缺少授权请求编号",
  approval_request_already_resolved: "这条授权请求已经有结论了",
  approval_request_not_found: "找不到这条授权请求",
  memcore_authority_required: "记忆后端不是 memcore，发布态不可读",
  memcore_projection_unavailable: "记忆投影不可用，发布态未生成",
  local_request_required: "这条数据只对后端本机请求开放",
  plugin_source_unavailable: "找不到这个宿主目录",
  plugin_source_project_required: "目录中缺少可构建的 pyproject.toml",
  plugin_source_build_failed: "插件源码构建失败，请先修正项目",
  plugin_source_tests_required: "插件源码项目需要提供可运行的测试",
  plugin_source_test_failed: "插件项目测试没有通过",
  plugin_probe_failed: "插件未通过隔离激活探测",
  plugin_wheel_unavailable: "找不到这个 wheel 文件",
  plugin_wheel_required: "请选择有效的 .whl 文件",
  plugin_permissions_not_approved: "候选权限已经变化，请重新审查后再安装",
  market_selection_changed: "市场版本已经变化，请刷新并重新审查条目",
  market_wheel_digest_mismatch: "下载文件校验不一致，未执行插件代码",
  market_wheel_size_mismatch: "下载文件大小不一致，未执行插件代码",
  market_manifest_mismatch: "插件实际声明与市场条目不一致，候选已丢弃",
  market_wheel_unavailable: "市场制品暂时不可获取，请重试或联系目录维护者",
  market_index_unavailable: "当前还没有可读取的市场目录",
  connection_revision_conflict: "插件连接配置已被其他窗口修改，刷新后再试",
  connection_values_invalid: "连接配置不符合插件声明，请检查字段",
  connection_clear_update_conflict: "同一个字段不能同时填写和清除",
  settings_transport_method_unavailable: "当前测试替身或客户端未实现该请求方法",
};

/** Translate the bounded reason codes we do know; anything else is passed through. */
export function reasonLabel(reason: string): string {
  const value = text(reason);
  if (!value) return "";
  return REASON_LABELS[value] ?? value;
}

/* ------------------------------------------------------------------ *
 * /control-center/snapshot
 * ------------------------------------------------------------------ */

export interface BackendSummary {
  available: boolean;
  status: string;
  reason: string;
  pid: number | null;
  streamingTts: boolean | null;
}

export function readBackendSnapshot(raw: unknown): BackendSummary {
  const runtime = record(record(raw).runtime);
  const health = record(runtime.health);
  const status = text(health.status);
  const available = health.ok !== false && status === "ok";
  const streaming = record(record(health.contracts).desktop_pet).streaming_tts;
  return {
    available,
    status,
    reason: available ? "" : text(health.error) || text(health.reason) || text(health.status),
    pid: finite(health.pid),
    streamingTts: typeof streaming === "boolean" ? streaming : null,
  };
}

export interface ToolInventory {
  available: boolean;
  reason: string;
  declared: string[];
  modules: string[];
  layers: string[];
  tools: string[];
}

/** Real desktop-pet tool selection, as the backend resolved it for this profile. */
export function readToolInventory(raw: unknown): ToolInventory {
  const runtime = record(record(raw).runtime);
  const diagnostics = record(runtime.diagnostics);
  const capabilities = record(diagnostics.capabilities);
  const declared = uniqueStrings(capabilities.declared);
  const modules = uniqueStrings(capabilities.effective_modules);
  const layers = uniqueStrings(capabilities.tool_layers);
  const tools = uniqueStrings(capabilities.tool_names);
  const present = declared.length + modules.length + layers.length + tools.length > 0;
  const available = diagnostics.ok !== false && present;
  return {
    available,
    reason: available
      ? ""
      : text(diagnostics.error) || text(diagnostics.reason) || "diagnostics_capabilities_missing",
    declared,
    modules,
    layers,
    tools,
  };
}

/* ------------------------------------------------------------------ *
 * /control-center/model-service
 * ------------------------------------------------------------------ */

export interface ModelSummary {
  available: boolean;
  status: string;
  reason: string;
  providerId: string;
  chatModel: string;
  protocol: string;
}

export function readModelSummary(raw: unknown): ModelSummary {
  const root = record(raw);
  const status = text(root.status);
  const chatModel = text(root.chatModel);
  const available = root.ok !== false && (status === "configured" || chatModel !== "");
  return {
    available,
    status,
    reason: available ? "" : text(root.reason) || text(root.loadStatus) || "model_service_unavailable",
    providerId: text(root.providerId),
    chatModel,
    protocol: text(root.protocol),
  };
}

/* ------------------------------------------------------------------ *
 * /plugins/catalog
 * ------------------------------------------------------------------ */

export interface PluginConnectionFieldSchema {
  type: "string" | "number" | "integer" | "boolean";
  title: string;
  description: string;
  defaultValue?: unknown;
  enumOptions: string[];
  format: string;
  minimum?: number;
  maximum?: number;
  step?: number;
  pattern: string;
}

export interface PluginConnectionDeclaration {
  name: string;
  version: number;
  description: string;
  required: string[];
  privateFields: string[];
  properties: Record<string, PluginConnectionFieldSchema>;
}

export interface PluginDependencyError {
  reason: string;
  serviceId: string;
  selectedProvider: string;
  requiredService: string;
}

export interface PluginContributions {
  capabilities: string[];
  commands: string[];
  skills: string[];
  promptBlocks: string[];
  hooks: string[];
  backgroundServices: string[];
  connections: PluginConnectionDeclaration[];
}

export interface PluginRow {
  id: string;
  version: string;
  source: string;
  enabled: boolean;
  runtimeStatus: string;
  reason: string;
  surfaces: string[];
  contributions: PluginContributions;
  pendingActivation: boolean;
  declaredOnly: boolean;
  rollbackAvailable: boolean;
  generation: number;
  permissions: string[];
  dependencyErrors: PluginDependencyError[];
}

export interface PluginSummary {
  available: boolean;
  status: string;
  reason: string;
  plugins: PluginRow[];
}

function readConnectionDeclarations(raw: unknown): PluginConnectionDeclaration[] {
  if (!Array.isArray(raw)) return [];
  const out: PluginConnectionDeclaration[] = [];
  for (const item of raw) {
    const entry = record(item);
    const name = text(entry.name);
    const schema = record(entry.schema);
    if (!name || text(schema.type) !== "object") continue;
    const rawProps = record(schema.properties);
    const properties: Record<string, PluginConnectionFieldSchema> = {};
    for (const [key, rawField] of Object.entries(rawProps)) {
      const field = record(rawField);
      const rawType = text(field.type);
      const type = (["string", "number", "integer", "boolean"].includes(rawType)
        ? rawType
        : "string") as PluginConnectionFieldSchema["type"];
      properties[key] = {
        type,
        title: text(field.title) || key,
        description: text(field.description),
        ...(field.default !== undefined && field.default !== null ? { defaultValue: field.default } : {}),
        enumOptions: Array.isArray(field.enum) ? field.enum.map(text).filter(Boolean) : [],
        format: text(field.format),
        ...(finite(field.minimum) !== null ? { minimum: finite(field.minimum) ?? undefined } : {}),
        ...(finite(field.maximum) !== null ? { maximum: finite(field.maximum) ?? undefined } : {}),
        ...(finite(field.step) !== null ? { step: finite(field.step) ?? undefined } : {}),
        pattern: text(field.pattern),
      };
    }
    const privateFields = strings(entry.private_fields).filter((field) => Object.hasOwn(properties, field));
    const required = strings(schema.required).filter((field) => Object.hasOwn(properties, field));
    out.push({
      name,
      version: Math.max(1, finite(entry.version) ?? 1),
      description: text(entry.description),
      required,
      privateFields,
      properties,
    });
  }
  return out;
}

function readPluginDependencyErrors(raw: unknown): PluginDependencyError[] {
  if (!Array.isArray(raw)) return [];
  const out: PluginDependencyError[] = [];
  for (const item of raw.slice(0, 8)) {
    const entry = record(item);
    const row: PluginDependencyError = {
      reason: text(entry.reason),
      serviceId: text(entry.service_id),
      selectedProvider: text(entry.selected_provider),
      requiredService: text(entry.required_service),
    };
    if (row.reason || row.serviceId || row.selectedProvider || row.requiredService) out.push(row);
  }
  return out;
}

export function readPlugins(raw: unknown): PluginSummary {
  const root = record(raw);
  const rows = Array.isArray(root.plugins) ? root.plugins : [];
  const plugins: PluginRow[] = [];
  for (const item of rows) {
    const entry = record(item);
    const id = text(entry.plugin_id);
    if (!id) continue;
    const contribution = record(entry.contributions);
    plugins.push({
      id,
      version: text(entry.version),
      source: text(entry.source),
      enabled: flag(entry.enabled),
      runtimeStatus: text(entry.runtime_status),
      reason: text(entry.reason),
      surfaces: strings(entry.surfaces),
      contributions: {
        capabilities: strings(contribution.capabilities),
        commands: strings(contribution.commands),
        skills: strings(contribution.skills),
        promptBlocks: strings(contribution.prompt_blocks),
        hooks: strings(contribution.hooks),
        backgroundServices: strings(contribution.background_services),
        connections: readConnectionDeclarations(contribution.connections),
      },
      pendingActivation: flag(entry.pending_activation),
      declaredOnly: flag(entry.declared_only),
      rollbackAvailable: flag(entry.rollback_available),
      generation: finite(entry.generation) ?? 0,
      permissions: strings(entry.permissions),
      dependencyErrors: readPluginDependencyErrors(entry.dependency_errors),
    });
  }
  const available = root.ok !== false;
  return {
    available,
    status: text(root.status),
    reason: available ? "" : text(root.reason) || "plugin_catalog_unavailable",
    plugins,
  };
}

/** Skills contributed by live plugins, de-duplicated across plugins. */
export function pluginSkills(plugins: PluginRow[]): string[] {
  const seen = new Set<string>();
  for (const plugin of plugins) for (const skill of plugin.contributions.skills) seen.add(skill);
  return [...seen].sort((left, right) => left.localeCompare(right));
}

/* ------------------------------------------------------------------ *
 * /capabilities/mcp-servers
 * ------------------------------------------------------------------ */

export interface McpServerRow {
  serverId: string;
  name: string;
  status: string;
  reason: string;
  transport: string;
  toolCount: number | null;
  enabled: boolean;
  configured: boolean;
  discoveryStatus: string;
  commandName: string;
  executionLocation: string;
}

export interface McpSummary {
  available: boolean;
  reason: string;
  servers: McpServerRow[];
}

export function readMcpServers(raw: unknown): McpSummary {
  const root = record(raw);
  const rows = Array.isArray(root.mcpServers) ? root.mcpServers : [];
  const servers: McpServerRow[] = [];
  for (const item of rows) {
    const entry = record(item);
    const serverId = text(entry.serverId);
    if (!serverId) continue;
    servers.push({
      serverId,
      name: text(entry.name) || serverId,
      status: text(entry.status),
      reason: text(entry.reason),
      transport: text(entry.transport),
      toolCount: finite(entry.toolCount),
      enabled: flag(entry.enabled),
      configured: flag(entry.configured),
      discoveryStatus: text(record(entry.lastDiscovery).status),
      commandName: text(entry.commandName),
      executionLocation: text(entry.executionLocation),
    });
  }
  const available = root.ok !== false;
  return {
    available,
    reason: available ? "" : text(root.reason) || "mcp_catalog_unavailable",
    servers,
  };
}

/* ------------------------------------------------------------------ *
 * /capabilities/approval-policy
 * ------------------------------------------------------------------ */

export interface ApprovalModeOption {
  id: string;
  label: string;
  summary: string;
}

export interface ApprovalFamily {
  id: string;
  label: string;
  summary: string;
  mode: string;
  modeLabel: string;
  availableModes: ApprovalModeOption[];
}

export interface ApprovalPolicy {
  available: boolean;
  reason: string;
  families: ApprovalFamily[];
  updatedAt: string;
}

export function readApprovalPolicy(raw: unknown): ApprovalPolicy {
  const root = record(raw);
  const policy = record(root.approvalPolicy);
  const rows = Array.isArray(policy.families) ? policy.families : [];
  const families: ApprovalFamily[] = [];
  for (const item of rows) {
    const entry = record(item);
    const id = text(entry.id);
    if (!id) continue;
    const modes = Array.isArray(entry.availableModes) ? entry.availableModes : [];
    families.push({
      id,
      label: text(entry.label) || id,
      summary: text(entry.summary),
      mode: text(entry.mode),
      modeLabel: approvalModeLabel(text(entry.mode)),
      availableModes: modes
        .map((option) => {
          const detail = record(option);
          const optionId = text(detail.id);
          return optionId ? { id: optionId, label: text(detail.label), summary: text(detail.summary) } : null;
        })
        .filter((option): option is ApprovalModeOption => option !== null),
    });
  }
  const available = root.ok !== false && families.length > 0;
  return {
    available,
    reason: available ? "" : text(root.reason) || "approval_policy_unavailable",
    families,
    updatedAt: text(policy.updatedAt),
  };
}

/* ------------------------------------------------------------------ *
 * /capabilities/approval-requests
 * ------------------------------------------------------------------ */

export interface ApprovalRequestRow {
  requestId: string;
  title: string;
  summary: string;
  risk: string;
  capabilityId: string;
  createdAt: string;
}

export interface ApprovalSummary {
  available: boolean;
  reason: string;
  pendingCount: number | null;
  requests: ApprovalRequestRow[];
}

export function readApprovalRequests(raw: unknown): ApprovalSummary {
  const root = record(raw);
  const rows = Array.isArray(root.approvalRequests) ? root.approvalRequests : [];
  const requests: ApprovalRequestRow[] = [];
  for (const item of rows) {
    const entry = record(item);
    const requestId = text(entry.requestId);
    if (!requestId) continue;
    requests.push({
      requestId,
      title: text(entry.title),
      summary: text(entry.summary) || text(entry.approvalReason),
      risk: text(entry.risk),
      capabilityId: text(entry.capabilityId),
      createdAt: text(entry.createdAt),
    });
  }
  const available = root.ok !== false;
  return {
    available,
    reason: available ? "" : text(root.reason) || "approval_requests_unavailable",
    pendingCount: finite(root.pendingCount) ?? finite(record(root.summary).pending),
    requests,
  };
}

/* ------------------------------------------------------------------ *
 * /capabilities/tool-exposure
 * ------------------------------------------------------------------ */

export interface ExposureToolRow {
  id: string;
  name: string;
  source: string;
  targetMode: string;
  currentMode: string;
  pending: boolean;
  pendingReason: string;
}

export interface ExposureSummary {
  available: boolean;
  status: string;
  reason: string;
  backend: string;
  /**
   * CAS token from `preferences.revision`. A write must echo it back, so a
   * concurrent change from another window turns into a visible conflict
   * instead of silently overwriting the newer choice.
   */
  revision: string;
  tools: ExposureToolRow[];
  counts: Record<string, number>;
  pendingCount: number;
}

export function readExposure(raw: unknown): ExposureSummary {
  const root = record(raw);
  const preferences = record(root.preferences);
  const rows = Array.isArray(root.tools) ? root.tools : [];
  const tools: ExposureToolRow[] = [];
  for (const item of rows) {
    const entry = record(item);
    const id = text(entry.id);
    if (!id) continue;
    tools.push({
      id,
      name: text(entry.name) || id,
      source: text(entry.source),
      targetMode: text(entry.targetMode),
      currentMode: text(entry.currentMode),
      pending: flag(entry.pending),
      pendingReason: text(entry.pendingReason),
    });
  }
  const counts: Record<string, number> = {};
  for (const tool of tools) {
    const key = tool.currentMode || "unknown";
    counts[key] = (counts[key] ?? 0) + 1;
  }
  const available = root.ok !== false && tools.length > 0;
  return {
    available,
    status: text(root.status),
    reason: available ? "" : text(root.reason) || "tool_exposure_unavailable",
    backend: text(root.backend),
    revision: text(preferences.revision),
    tools,
    counts,
    pendingCount: tools.filter((tool) => tool.pending).length,
  };
}

/** Count for one exposure mode (`resident` / `on_demand` / `catalog_only` / `not_published`). */
export function modeCount(exposure: ExposureSummary | null, mode: string): number {
  if (!exposure) return 0;
  return exposure.counts[mode] ?? 0;
}

/* ------------------------------------------------------------------ *
 * Writes
 *
 * The backend already accepts these three; they are the only settings writes
 * the desk performs. Nothing here invents a success: a rejected or conflicting
 * answer is thrown with the backend's own reason code.
 * ------------------------------------------------------------------ */

/** Modes the backend accepts when saving an override (`not_published` is a state, not a choice). */
export const SAVED_EXPOSURE_MODES = ["resident", "on_demand", "catalog_only"] as const;

/** Approval families the backend actually persists; others are read-only by contract. */
export const WRITABLE_APPROVAL_FAMILIES = ["ops", "extensions"] as const;

export interface ToolExposureChange {
  /** Explicit capability ids, or every id of one `source` group. */
  capabilityIds?: string[];
  mode?: string;
  reset?: boolean;
}

export interface WriteResult {
  ok: boolean;
  status: string;
  /** Freshly read exposure state after a successful save, when the backend returned one. */
  exposure?: ExposureSummary;
}

export async function saveToolExposure(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  revision: string,
  change: ToolExposureChange,
): Promise<WriteResult> {
  const ids = change.capabilityIds ?? [];
  if (!change.reset && (!ids.length || !(SAVED_EXPOSURE_MODES as readonly string[]).includes(change.mode ?? ""))) {
    throw new Error("tool_exposure_change_invalid");
  }
  const payload: Record<string, unknown> = {
    revision,
    action: change.reset ? "reset" : "set",
  };
  if (ids.length) payload.capability_ids = ids;
  if (!change.reset) payload.mode = change.mode;

  const result = record(await data.post(CAPABILITY_PATHS.toolExposure, payload, query));
  const state = result.state;
  return {
    ok: result.ok !== false,
    status: text(result.status),
    exposure: state && typeof state === "object" ? readExposure(state) : undefined,
  };
}

export async function saveApprovalFamilyMode(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  familyId: string,
  mode: string,
): Promise<WriteResult> {
  if (!(WRITABLE_APPROVAL_FAMILIES as readonly string[]).includes(familyId)) {
    throw new Error("approval_policy_family_read_only");
  }
  if (!APPROVAL_MODE_LABELS[mode]) throw new Error("approval_policy_mode_unknown");
  const result = record(
    await data.post(CAPABILITY_PATHS.approvalPolicy, { familyId, mode }, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function decideApprovalRequest(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  requestId: string,
  decision: "approved" | "denied",
): Promise<WriteResult> {
  if (!requestId) throw new Error("approval_request_id_required");
  const result = record(
    await data.post(
      `${CAPABILITY_PATHS.approvalRequests}/${encodeURIComponent(requestId)}/decision`,
      { decision },
      query,
    ),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

/* ------------------------------------------------------------------ *
 * Plugin and MCP lifecycle
 *
 * Both are real state changes in the running backend, so each function takes
 * an explicit id and refuses to build a request without one — a blank id would
 * otherwise hit a list route and look like success. Only enable/disable and the
 * runtime reload are here; installing, rolling back and removing a plugin stay
 * in the control center, which is where the goal keeps low-frequency,
 * high-risk operations.
 * ------------------------------------------------------------------ */

/** Turn one installed plugin on or off. The backend re-reads its own catalog. */
export async function setPluginEnabled(
  data: SettingsData,
  pluginId: string,
  enabled: boolean,
): Promise<WriteResult> {
  const id = text(pluginId);
  if (!id) throw new Error("plugin_id_required");
  const result = record(
    await data.post(`${CAPABILITY_PATHS.pluginEnabled}/${encodeURIComponent(id)}/enabled`, {
      enabled: Boolean(enabled),
    }),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

/**
 * Rebuild the plugin runtime from the persisted selection.
 *
 * Used after a toggle when a plugin reports `pending_activation`, and as the
 * one action that re-reads every plugin's code without installing anything.
 */
export async function restartPluginRuntime(data: SettingsData): Promise<WriteResult> {
  const result = record(await data.post(CAPABILITY_PATHS.pluginRestart, {}));
  return { ok: result.ok !== false, status: text(result.status) };
}

export const MCP_LIFECYCLE_ACTIONS = ["enable", "disable", "restart"] as const;
export type McpLifecycleAction = (typeof MCP_LIFECYCLE_ACTIONS)[number];

export async function changeMcpServer(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  serverId: string,
  action: McpLifecycleAction,
): Promise<WriteResult> {
  const id = text(serverId);
  if (!id) throw new Error("mcp_server_id_required");
  if (!(MCP_LIFECYCLE_ACTIONS as readonly string[]).includes(action)) {
    throw new Error("mcp_lifecycle_action_unknown");
  }
  const result = record(
    await data.post(`${CAPABILITY_PATHS.mcpServers}/${encodeURIComponent(id)}/${action}`, {}, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

/* ------------------------------------------------------------------ *
 * Advanced configuration (Slice F: collapsible section)
 * ------------------------------------------------------------------ */

function requirePut(data: SettingsData) {
  if (typeof data.put !== "function") throw new Error("settings_transport_method_unavailable");
  return data.put.bind(data);
}

function requireDelete(data: SettingsData) {
  if (typeof data.delete !== "function") throw new Error("settings_transport_method_unavailable");
  return data.delete.bind(data);
}

export interface SkillEntry {
  name: string;
  description: string;
  source: string;
  requiredTools: string[];
  resourceCount: number;
}

export interface SkillDiagnostic {
  name: string;
  reason: string;
  fallback: string;
}

export interface SkillsCatalog {
  available: boolean;
  status: string;
  reason: string;
  catalogRevision: string;
  total: number;
  bundled: number;
  managed: number;
  entries: SkillEntry[];
  diagnostics: SkillDiagnostic[];
}

export function readSkillsCatalog(raw: unknown): SkillsCatalog {
  const root = record(raw);
  const summary = record(root.summary);
  const status = text(root.status);
  const available = root.ok !== false && status !== "unavailable";
  const entries = (Array.isArray(root.entries) ? root.entries : [])
    .map((item) => {
      const entry = record(item);
      const name = text(entry.name);
      if (!name) return null;
      return {
        name,
        description: text(entry.description),
        source: text(entry.source) || "bundled",
        requiredTools: strings(entry.requiredTools),
        resourceCount: finite(entry.resourceCount) ?? 0,
      };
    })
    .filter((item): item is SkillEntry => item !== null);
  const diagnostics = (Array.isArray(root.diagnostics) ? root.diagnostics : [])
    .map((item) => {
      const entry = record(item);
      const name = text(entry.name);
      const reason = text(entry.reason);
      if (!name && !reason) return null;
      return { name, reason, fallback: text(entry.fallback) };
    })
    .filter((item): item is SkillDiagnostic => item !== null);
  return {
    available,
    status,
    reason: available ? "" : text(root.reason) || "skills_unavailable",
    catalogRevision: text(root.catalogRevision),
    total: finite(summary.total) ?? entries.length,
    bundled: finite(summary.bundled) ?? 0,
    managed: finite(summary.managed) ?? 0,
    entries,
    diagnostics,
  };
}

export interface ProviderConfigRow {
  id: string;
  name: string;
  type: string;
  status: string;
  reason: string;
  enabled: boolean;
  configured: boolean;
  endpoint: string;
  defaultEndpoint: string;
  usedBy: string[];
}

export interface ProviderConfigList {
  available: boolean;
  reason: string;
  providers: ProviderConfigRow[];
}

export function readCapabilityProviders(raw: unknown): ProviderConfigList {
  const root = record(raw);
  const rows = Array.isArray(root.providers) ? root.providers : [];
  const providers: ProviderConfigRow[] = [];
  for (const item of rows) {
    const entry = record(item);
    const id = text(entry.id);
    if (!id) continue;
    providers.push({
      id,
      name: text(entry.name) || text(entry.title) || id,
      type: text(entry.type),
      status: text(entry.status),
      reason: text(entry.reason),
      enabled: flag(entry.enabled),
      configured: flag(entry.configured),
      endpoint: text(entry.endpoint),
      defaultEndpoint: text(entry.defaultEndpoint),
      usedBy: strings(entry.usedBy),
    });
  }
  const available = root.ok !== false;
  return {
    available,
    reason: available ? "" : text(root.reason) || "providers_unavailable",
    providers,
  };
}

export async function saveProviderConfig(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  providerId: string,
  input: { enabled: boolean; endpoint: string },
): Promise<WriteResult> {
  const id = text(providerId);
  if (!id) throw new Error("provider_id_required");
  const endpoint = text(input.endpoint);
  const body: Record<string, unknown> = { enabled: Boolean(input.enabled) };
  if (endpoint) body.endpoint = endpoint;
  const result = record(
    await data.post(`${CAPABILITY_PATHS.providers}/${encodeURIComponent(id)}/config`, body, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function checkProviderHealth(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  providerId: string,
  endpoint = "",
): Promise<WriteResult> {
  const id = text(providerId);
  if (!id) throw new Error("provider_id_required");
  const cleanEndpoint = text(endpoint);
  const body: Record<string, unknown> = cleanEndpoint ? { endpoint: cleanEndpoint } : {};
  const result = record(
    await data.post(`${CAPABILITY_PATHS.providers}/${encodeURIComponent(id)}/health-check`, body, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export interface WorkflowConfigRow {
  id: string;
  workflowId: string;
  name: string;
  description: string;
  status: string;
  reason: string;
  enabled: boolean;
  configured: boolean;
  executionReady: boolean;
  workflowPath: string;
  defaultWorkflowPath: string;
  inputImageSlot: string;
  outputImageSlot: string;
}

export interface WorkflowConfigList {
  available: boolean;
  reason: string;
  workflows: WorkflowConfigRow[];
}

export function readWorkflows(raw: unknown): WorkflowConfigList {
  const root = record(raw);
  const rows = Array.isArray(root.workflows) ? root.workflows : [];
  const workflows: WorkflowConfigRow[] = [];
  for (const item of rows) {
    const entry = record(item);
    const workflowId = text(entry.workflowId) || text(entry.id);
    if (!workflowId) continue;
    const slots = record(entry.slotMapping);
    workflows.push({
      id: text(entry.id) || workflowId,
      workflowId,
      name: text(entry.name) || text(entry.title) || workflowId,
      description: text(entry.description),
      status: text(entry.status),
      reason: text(entry.reason),
      enabled: flag(entry.enabled),
      configured: flag(entry.configured),
      executionReady: flag(entry.executionReady),
      workflowPath: text(entry.workflowPath),
      defaultWorkflowPath: text(entry.defaultWorkflowPath),
      inputImageSlot: text(slots.input_image_handle) || text(entry.inputImageSlot),
      outputImageSlot: text(slots.output_image_handle) || text(entry.outputImageSlot),
    });
  }
  const available = root.ok !== false;
  return {
    available,
    reason: available ? "" : text(root.reason) || "workflows_unavailable",
    workflows,
  };
}

export async function saveWorkflowConfig(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  workflowId: string,
  input: { enabled: boolean; workflowPath: string; inputImageSlot: string; outputImageSlot: string },
): Promise<WriteResult> {
  const id = text(workflowId);
  if (!id) throw new Error("workflow_id_required");
  const result = record(
    await data.post(
      `${CAPABILITY_PATHS.workflows}/${encodeURIComponent(id)}/config`,
      {
        enabled: Boolean(input.enabled),
        workflowPath: text(input.workflowPath),
        slotMapping: {
          input_image_handle: text(input.inputImageSlot),
          output_image_handle: text(input.outputImageSlot),
        },
      },
      query,
    ),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function validateWorkflowConfig(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  workflowId: string,
): Promise<WriteResult> {
  const id = text(workflowId);
  if (!id) throw new Error("workflow_id_required");
  const result = record(
    await data.post(`${CAPABILITY_PATHS.workflows}/${encodeURIComponent(id)}/validate`, {}, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function discoverMcpServer(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  serverId: string,
): Promise<WriteResult> {
  const id = text(serverId);
  if (!id) throw new Error("mcp_server_id_required");
  const result = record(
    await data.post(`${CAPABILITY_PATHS.mcpServers}/${encodeURIComponent(id)}/discover`, {}, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function saveMcpServerConfig(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  serverId: string,
  input: { enabled: boolean; displayName?: string; command: string; cwd?: string; args?: string[] },
): Promise<WriteResult> {
  const id = text(serverId);
  if (!id) throw new Error("mcp_server_id_required");
  const body: Record<string, unknown> = {
    enabled: Boolean(input.enabled),
    transport: "stdio",
    command: text(input.command),
  };
  const displayName = text(input.displayName);
  if (displayName) body.displayName = displayName;
  const cwd = text(input.cwd);
  if (cwd) body.cwd = cwd;
  const args = (input.args ?? []).map(text).filter(Boolean);
  if (args.length) body.args = args;
  const result = record(
    await data.post(`${CAPABILITY_PATHS.mcpServers}/${encodeURIComponent(id)}/config`, body, query),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function removeMcpServer(
  data: SettingsData,
  query: Record<string, string | number | boolean>,
  serverId: string,
): Promise<WriteResult> {
  const id = text(serverId);
  if (!id) throw new Error("mcp_server_id_required");
  const del = requireDelete(data);
  const result = record(await del(`${CAPABILITY_PATHS.mcpServers}/${encodeURIComponent(id)}`, query));
  return { ok: result.ok !== false, status: text(result.status) };
}

export interface PluginStageRow {
  ok: boolean;
  stageId: string;
  pluginId: string;
  version: string;
  distributionName: string;
  status: string;
  reason: string;
  permissions: string[];
  contributionCount: number;
}

export interface PluginManagementState {
  available: boolean;
  reason: string;
  supports: string[];
  dependencySupplyKind: string;
  dependencySupplyStatus: string;
  stages: PluginStageRow[];
}

export function readPluginManagement(raw: unknown): PluginManagementState {
  const root = record(raw);
  const management = record(root.management);
  const artifacts = record(root.artifacts);
  const supply = record(artifacts.dependency_supply);
  const rawStages = Array.isArray(artifacts.stages) ? artifacts.stages : [];
  const stages: PluginStageRow[] = [];
  for (const item of rawStages) {
    const entry = record(item);
    const stageId = text(entry.stage_id);
    if (!stageId) continue;
    const contrib = record(entry.contribution_snapshot);
    const contributionCount = [
      "capabilities",
      "commands",
      "event_handlers",
      "hooks",
      "background_services",
      "prompt_blocks",
      "skills",
      "connections",
    ].reduce((total, key) => total + (Array.isArray(contrib[key]) ? contrib[key].length : 0), 0);
    stages.push({
      ok: entry.ok === true,
      stageId,
      pluginId: text(entry.plugin_id),
      version: text(entry.version),
      distributionName: text(entry.distribution_name),
      status: text(entry.status),
      reason: text(entry.reason),
      permissions: strings(entry.permissions),
      contributionCount,
    });
  }
  const available = root.ok !== false && text(management.status) === "ready";
  return {
    available,
    reason: available ? "" : text(root.reason) || "plugin_management_unavailable",
    supports: strings(management.supports),
    dependencySupplyKind: text(supply.kind),
    dependencySupplyStatus: text(supply.status),
    stages,
  };
}

export interface PluginMarketEntry {
  pluginId: string;
  version: string;
  displayName: string;
  summary: string;
  digest: string;
  sizeBytes: number;
  installedVersion: string;
  permissions: string[];
  requirements: string[];
}

export interface PluginMarketState {
  available: boolean;
  reason: string;
  sourceKind: string;
  entries: PluginMarketEntry[];
}

export function readPluginMarket(raw: unknown): PluginMarketState {
  const root = record(raw);
  const rows = Array.isArray(root.plugins) ? root.plugins : [];
  const entries: PluginMarketEntry[] = [];
  for (const item of rows) {
    const entry = record(item);
    const pluginId = text(entry.plugin_id);
    const digest = text(entry.sha256);
    if (!pluginId || !/^[a-f0-9]{64}$/.test(digest)) continue;
    entries.push({
      pluginId,
      version: text(entry.version),
      displayName: text(entry.display_name) || pluginId,
      summary: text(entry.summary),
      digest,
      sizeBytes: finite(entry.size_bytes) ?? 0,
      installedVersion: text(entry.installed_version),
      permissions: strings(entry.permissions),
      requirements: strings(entry.requirements),
    });
  }
  const available = root.ok !== false;
  return {
    available,
    reason: available ? "" : text(root.reason) || "market_index_unavailable",
    sourceKind: text(root.source_kind),
    entries,
  };
}

export async function stagePluginWheel(data: SettingsData, wheelPath: string): Promise<WriteResult> {
  const path = text(wheelPath);
  if (!path) throw new Error("plugin_wheel_path_required");
  const result = record(await data.post(CAPABILITY_PATHS.pluginStages, { wheel_path: path }));
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function stagePluginSource(data: SettingsData, sourcePath: string): Promise<WriteResult> {
  const path = text(sourcePath);
  if (!path) throw new Error("plugin_source_path_required");
  const result = record(await data.post(CAPABILITY_PATHS.pluginStageSource, { source_path: path }));
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function stageMarketPlugin(
  data: SettingsData,
  pluginId: string,
  digest: string,
): Promise<WriteResult> {
  const id = text(pluginId);
  if (!id || !/^[a-f0-9]{64}$/.test(digest)) throw new Error("market_selection_changed");
  const result = record(
    await data.post(`${CAPABILITY_PATHS.pluginMarketStage}/${encodeURIComponent(id)}/stage`, { digest }),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function installPluginStage(
  data: SettingsData,
  stageId: string,
  approvedPermissions: string[],
): Promise<WriteResult> {
  const id = text(stageId);
  if (!id) throw new Error("stage_id_required");
  const result = record(
    await data.post(`${CAPABILITY_PATHS.pluginStages}/${encodeURIComponent(id)}/install`, {
      approved_permissions: approvedPermissions.map(text).filter(Boolean),
    }),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function discardPluginStage(data: SettingsData, stageId: string): Promise<WriteResult> {
  const id = text(stageId);
  if (!id) throw new Error("stage_id_required");
  const del = requireDelete(data);
  const result = record(await del(`${CAPABILITY_PATHS.pluginStages}/${encodeURIComponent(id)}`));
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function rollbackPlugin(data: SettingsData, pluginId: string): Promise<WriteResult> {
  const id = text(pluginId);
  if (!id) throw new Error("plugin_id_required");
  const result = record(await data.post(`${CAPABILITY_PATHS.pluginEnabled}/${encodeURIComponent(id)}/rollback`, {}));
  return { ok: result.ok !== false, status: text(result.status) };
}

export async function uninstallPlugin(data: SettingsData, pluginId: string): Promise<WriteResult> {
  const id = text(pluginId);
  if (!id) throw new Error("plugin_id_required");
  const del = requireDelete(data);
  const result = record(await del(`${CAPABILITY_PATHS.pluginEnabled}/${encodeURIComponent(id)}`));
  return { ok: result.ok !== false, status: text(result.status) };
}

export interface PluginConnectionState {
  status: string;
  reason: string;
  revision: number;
  enabled: boolean;
  values: Record<string, unknown>;
  configuredPrivateFields: string[];
}

export async function readPluginConnection(
  data: SettingsData,
  pluginId: string,
  connectionName: string,
  profileUserId: string,
): Promise<PluginConnectionState> {
  const id = text(pluginId);
  const name = text(connectionName);
  if (!id || !name) throw new Error("plugin_connection_required");
  const raw = record(
    await data.get(
      `${CAPABILITY_PATHS.pluginEnabled}/${encodeURIComponent(id)}/connections/${encodeURIComponent(name)}`,
      { profile_user_id: text(profileUserId) || "master" },
    ),
  );
  return {
    status: text(raw.status) || "not_configured",
    reason: text(raw.reason),
    revision: Math.max(0, finite(raw.revision) ?? 0),
    enabled: raw.enabled === true,
    values: record(raw.values),
    configuredPrivateFields: strings(raw.configured_private_fields),
  };
}

export async function savePluginConnection(
  data: SettingsData,
  pluginId: string,
  connectionName: string,
  profileUserId: string,
  input: {
    expectedRevision: number;
    enabled: boolean;
    values: Record<string, unknown>;
    clearFields?: string[];
  },
): Promise<WriteResult> {
  const id = text(pluginId);
  const name = text(connectionName);
  if (!id || !name) throw new Error("plugin_connection_required");
  const put = requirePut(data);
  const result = record(
    await put(
      `${CAPABILITY_PATHS.pluginEnabled}/${encodeURIComponent(id)}/connections/${encodeURIComponent(name)}`,
      {
        expected_revision: input.expectedRevision,
        enabled: Boolean(input.enabled),
        values: input.values,
        clear_fields: (input.clearFields ?? []).map(text).filter(Boolean),
      },
      { profile_user_id: text(profileUserId) || "master" },
    ),
  );
  return { ok: result.ok !== false, status: text(result.status) };
}

/* ------------------------------------------------------------------ *
 * Conclusion strip
 * ------------------------------------------------------------------ */

export type Tone = "ok" | "warn" | "err" | "neutral";

export interface ConclusionItem {
  key: string;
  label: string;
  value: string;
  detail: string;
  tone: Tone;
}

export interface ConclusionInput {
  backend: BackendSummary | null;
  inventory: ToolInventory | null;
  model: ModelSummary | null;
  exposure: ExposureSummary | null;
  approvals: ApprovalSummary | null;
}

/**
 * Only sources that actually answered contribute a tile. No percentages and no
 * derived "availability rate": each value is a fact read from one route.
 */
export function buildConclusion(input: ConclusionInput): ConclusionItem[] {
  const items: ConclusionItem[] = [];

  if (input.backend) {
    const backend = input.backend;
    items.push({
      key: "backend",
      label: "后端",
      value: backend.available ? "连通" : "不可用",
      detail: backend.available
        ? backend.pid === null
          ? ""
          : `PID ${backend.pid}`
        : reasonLabel(backend.reason),
      tone: backend.available ? "ok" : "err",
    });
  }

  if (input.model) {
    const model = input.model;
    items.push({
      key: "model",
      label: "当前模型",
      value: model.chatModel || "未提供",
      detail: model.providerId,
      tone: model.chatModel ? "ok" : "warn",
    });
  }

  if (input.exposure && input.exposure.available) {
    const resident = modeCount(input.exposure, "resident");
    const onDemand = modeCount(input.exposure, "on_demand");
    const catalogOnly = modeCount(input.exposure, "catalog_only");
    const notPublished = modeCount(input.exposure, "not_published");
    const published = resident + onDemand + catalogOnly;
    let detail: string;
    if (notPublished > 0 && published === 0) {
      detail = `未发布 ${notPublished} · 待下次请求生成`;
    } else {
      const parts = [
        `常驻 ${resident}`,
        `按需 ${onDemand}`,
        `仅目录 ${catalogOnly}`,
      ];
      if (notPublished > 0) parts.push(`未发布 ${notPublished}`);
      detail = parts.join(" · ");
    }
    items.push({
      key: "exposure",
      label: "工具发布",
      value: String(input.exposure.tools.length),
      detail,
      tone: "neutral",
    });
  } else if (input.inventory && input.inventory.available) {
    items.push({
      key: "tools",
      label: "已登记工具",
      value: String(input.inventory.tools.length),
      detail: input.inventory.modules.length ? `${input.inventory.modules.length} 个模块` : "",
      tone: input.inventory.tools.length ? "ok" : "warn",
    });
  }

  if (input.exposure && input.exposure.available && input.exposure.pendingCount > 0) {
    items.push({
      key: "exposure-pending",
      label: "待生效档位",
      value: String(input.exposure.pendingCount),
      detail: "下一次请求生效",
      tone: "warn",
    });
  }

  if (input.approvals && input.approvals.available) {
    const pending = input.approvals.pendingCount;
    items.push({
      key: "approvals",
      label: "待确认",
      value: pending === null ? "未提供" : String(pending),
      detail: pending === null ? "" : pending > 0 ? "有授权请求等你决定" : "没有待处理的授权请求",
      tone: pending === null ? "neutral" : pending > 0 ? "warn" : "ok",
    });
  }

  return items;
}
