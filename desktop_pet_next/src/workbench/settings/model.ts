/**
 * Shaping and writes for the 模型 settings page.
 *
 * One concept, one way to change it: this page owns the *default* configuration
 * and the saved combinations; per-session overrides stay on the composer's model
 * control. Route shapes were read from the backend:
 *
 * - `companion_v01/routes/model_services.py`
 *   `GET/POST /control-center/model-service` (public snapshot + `presets` +
 *   `activePresetId`), `POST …/models` (live candidate probe).
 * - `companion_v01/configuration/models/presets.py::prepare_preset_edit`
 *   A POST carrying only `presetId` re-applies that preset: every field and the
 *   stored secret come from the preset, so the desk never has to echo values it
 *   did not edit.
 * - `companion_v01/configuration/models/editing.py::_preserve_unedited_fields`
 *   A partial POST (only `chatModel`, say) keeps the connection and key of the
 *   configuration being edited, which is why the small bodies below are honest.
 */

import type { SettingsData } from "./data";

type UnknownRecord = Record<string, unknown>;

function record(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as UnknownRecord) : {};
}

function text(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
}

function flag(value: unknown): boolean {
  return value === true;
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export const MODEL_PATHS = {
  service: "/control-center/model-service",
  candidates: "/control-center/model-service/models",
  test: "/control-center/model-service/test",
  presetsSave: "/control-center/model-service/presets-save",
  presetsDelete: "/control-center/model-service/presets-delete",
} as const;

/** Protocols accepted by `companion_v01/configuration/models/parsing.py::validate_model_service_settings`. */
export const PROTOCOL_CHOICES = ["openai", "responses", "anthropic", "gemini", "ollama"] as const;

/* ------------------------------------------------------------------ *
 * Shaping
 * ------------------------------------------------------------------ */

export interface SubagentView {
  mode: string;
  modeLabel: string;
  providerId: string;
  protocol: string;
  baseUrl: string;
  model: string;
  thinkingMode: string;
  reasoningEffort: string;
  maxOutputTokens: number | null;
  timeoutSeconds: number | null;
  configured: boolean;
  hasApiKey: boolean;
}

export interface PresetView {
  id: string;
  name: string;
  scope: string;
  providerId: string;
  protocol: string;
  baseUrl: string;
  chatModel: string;
  chatThinkingMode: string;
  chatReasoningEffort: string;
  chatMaxOutputTokens: number | null;
  timeoutSeconds: number | null;
  hasApiKey: boolean;
  useForVision: boolean;
  visionModel: string;
  standaloneVision: boolean;
  visionBaseUrl: string;
  visionApiProtocol: string;
  hasVisionApiKey: boolean;
  subagent: SubagentView | null;
  active: boolean;
}

/**
 * One provider from `provider_presets_payload()`
 * (companion_v01/configuration/models/providers.py). The list is the backend's
 * own; the desk never keeps a second copy of the addresses or protocols.
 */
export interface ProviderView {
  id: string;
  label: string;
  protocol: string;
  baseUrl: string;
  apiKeyRequired: boolean;
  description: string;
}

export interface ModelSummary {
  available: boolean;
  reason: string;
  status: string;
  source: string;
  providerId: string;
  providerLabel: string;
  protocol: string;
  baseUrl: string;
  hasApiKey: boolean;
  chatModel: string;
  useForVision: boolean;
  visionModel: string;
  standaloneVision: boolean;
  visionConfigured: boolean;
  hasVisionApiKey: boolean;
  visionBaseUrl: string;
  visionApiProtocol: string;
  timeoutSeconds: number | null;
  chatThinkingMode: string;
  chatReasoningEffort: string;
  chatMaxOutputTokens: number | null;
  subagent: SubagentView | null;
  providers: ProviderView[];
  presets: PresetView[];
  activePresetId: string;
  presetsLoadStatus: string;
}

const SUBAGENT_MODE_LABELS: Record<string, string> = {
  inherit: "跟随主模型",
  shared_service: "共用主模型服务",
  independent: "独立配置",
};

/** Unknown raw values are shown verbatim instead of guessed into a label. */
export function subagentModeLabel(mode: string): string {
  const value = text(mode);
  if (!value) return "未提供";
  return SUBAGENT_MODE_LABELS[value] ?? value;
}

/**
 * One subagent block from the backend snapshot (`views.py`).
 *
 * The three modes are not cosmetics: `inherit` stores nothing of its own,
 * `shared_service` keeps the main provider/address/key but carries its own model
 * and generation knobs, and `independent` carries a whole separate connection
 * including its own secret. An absent block stays null rather than being
 * invented as "inherit".
 */
function shapeSubagent(raw: unknown): SubagentView | null {
  const item = record(raw);
  if (!Object.keys(item).length) return null;
  return {
    mode: text(item.mode),
    modeLabel: subagentModeLabel(text(item.mode)),
    providerId: text(item.providerId),
    protocol: text(item.protocol),
    baseUrl: text(item.baseUrl),
    model: text(item.model),
    thinkingMode: text(item.thinkingMode),
    reasoningEffort: text(item.reasoningEffort),
    maxOutputTokens: finite(item.maxOutputTokens),
    timeoutSeconds: finite(item.timeoutSeconds),
    configured: flag(item.configured),
    hasApiKey: flag(item.hasApiKey),
  };
}

export function shapeModelService(payload: unknown): ModelSummary {
  const raw = record(payload);
  const providers = Array.isArray(raw.providers) ? raw.providers.map(record) : [];
  const shapedProviders = providers.map((item) => ({
    id: text(item.id),
    label: text(item.label) || text(item.id),
    protocol: text(item.protocol),
    baseUrl: text(item.baseUrl),
    apiKeyRequired: item.apiKeyRequired !== false,
    description: text(item.description),
  })).filter((item) => item.id);
  const providerId = text(raw.providerId);
  const provider = providers.find((item) => text(item.id) === providerId);
  const activePresetId = text(raw.activePresetId);
  const presets = Array.isArray(raw.presets)
    ? raw.presets.map(record).map((item) => {
        const id = text(item.id);
        return {
          id,
          name: text(item.name) || id,
          scope: text(item.scope),
          providerId: text(item.providerId),
          protocol: text(item.protocol),
          baseUrl: text(item.baseUrl),
          chatModel: text(item.chatModel),
          chatThinkingMode: text(item.chatThinkingMode),
          chatReasoningEffort: text(item.chatReasoningEffort),
          chatMaxOutputTokens: finite(item.chatMaxOutputTokens),
          timeoutSeconds: finite(item.timeoutSeconds),
          hasApiKey: flag(item.hasApiKey),
          useForVision: item.useForVision !== false,
          visionModel: text(item.visionModel),
          standaloneVision: flag(item.standaloneVision),
          visionBaseUrl: text(item.visionBaseUrl),
          visionApiProtocol: text(item.visionApiProtocol),
          hasVisionApiKey: flag(item.hasVisionApiKey),
          subagent: shapeSubagent(item.subagent),
          active: Boolean(id) && id === activePresetId,
        } satisfies PresetView;
      })
    : [];
  return {
    available: true,
    reason: "",
    status: text(raw.status),
    source: text(raw.source),
    providerId,
    providerLabel: text(provider?.label) || providerId,
    protocol: text(raw.protocol),
    baseUrl: text(raw.baseUrl),
    hasApiKey: flag(raw.hasApiKey),
    chatModel: text(raw.chatModel),
    useForVision: raw.useForVision !== false,
    visionModel: text(raw.visionModel),
    standaloneVision: flag(raw.standaloneVision),
    visionConfigured: flag(raw.visionConfigured),
    hasVisionApiKey: flag(raw.hasVisionApiKey),
    visionBaseUrl: text(raw.visionBaseUrl),
    visionApiProtocol: text(raw.visionApiProtocol),
    timeoutSeconds: finite(raw.timeoutSeconds),
    chatThinkingMode: text(raw.chatThinkingMode),
    chatReasoningEffort: text(raw.chatReasoningEffort),
    chatMaxOutputTokens: finite(raw.chatMaxOutputTokens),
    subagent: shapeSubagent(raw.subagent),
    providers: shapedProviders,
    presets,
    activePresetId,
    presetsLoadStatus: text(raw.presetsLoadStatus),
  };
}

/** A failed read stays a failed read: no fixture numbers fill the gap. */
export function unavailableModel(reason: string): ModelSummary {
  return {
    available: false,
    reason,
    status: "",
    source: "",
    providerId: "",
    providerLabel: "",
    protocol: "",
    baseUrl: "",
    hasApiKey: false,
    chatModel: "",
    useForVision: false,
    visionModel: "",
    standaloneVision: false,
    visionConfigured: false,
    hasVisionApiKey: false,
    visionBaseUrl: "",
    visionApiProtocol: "",
    timeoutSeconds: null,
    chatThinkingMode: "",
    chatReasoningEffort: "",
    chatMaxOutputTokens: null,
    subagent: null,
    providers: [],
    presets: [],
    activePresetId: "",
    presetsLoadStatus: "",
  };
}

/* ------------------------------------------------------------------ *
 * The three default-configuration rows
 * ------------------------------------------------------------------ */

export type RowTone = "ok" | "warn" | "neutral";

/* ------------------------------------------------------------------ *
 * Generation knobs
 *
 * The accepted values are the backend's own lists
 * (companion_v01/configuration/values.py). The two fields differ in how they
 * treat bad input, and the difference is visible to the owner: an unknown mode
 * or effort is rejected outright — the whole save comes back invalid_config
 * and nothing changes — while the two numbers are only clamped into range and
 * never rejected. The empty string means "follow the system setting", which is
 * what an unset stored value already reads as, so it is offered as its own
 * choice.
 * ------------------------------------------------------------------ */

export interface GenerationChoice {
  value: string;
  label: string;
}

export const THINKING_MODE_CHOICES: GenerationChoice[] = [
  { value: "", label: "跟默认（系统设置）" },
  { value: "auto", label: "自动" },
  { value: "enabled", label: "启用" },
  { value: "disabled", label: "关闭" },
  { value: "default", label: "default（原样交给服务商）" },
];

export const REASONING_EFFORT_CHOICES: GenerationChoice[] = [
  { value: "", label: "跟默认（系统设置）" },
  { value: "none", label: "none" },
  { value: "minimal", label: "minimal" },
  { value: "low", label: "low" },
  { value: "medium", label: "medium" },
  { value: "high", label: "high" },
  { value: "xhigh", label: "xhigh" },
  { value: "max", label: "max" },
];

/** Backend bounds, read from parsing.py `_bounded_int`; values outside are clamped, not rejected. */
export const MAX_OUTPUT_TOKEN_LIMIT = 131072;
export const TIMEOUT_SECONDS_LIMIT = { min: 5, max: 600 };

export interface GenerationDraft {
  chatThinkingMode: string;
  chatReasoningEffort: string;
  chatMaxOutputTokens: number;
  timeoutSeconds: number;
}

function choiceLabel(choices: GenerationChoice[], value: string): string {
  const found = choices.find((choice) => choice.value === value);
  return found ? found.label : value;
}

export function thinkingModeLabel(value: string): string {
  return choiceLabel(THINKING_MODE_CHOICES, text(value));
}

export function reasoningEffortLabel(value: string): string {
  return choiceLabel(REASONING_EFFORT_CHOICES, text(value));
}

/** Clamp the same way the backend does, so the page never sends an impossible number. */
export function clampGeneration(draft: GenerationDraft): GenerationDraft {
  const maxTokens = Number.isFinite(draft.chatMaxOutputTokens) ? Math.trunc(draft.chatMaxOutputTokens) : 0;
  const timeout = Number.isFinite(draft.timeoutSeconds) ? Math.trunc(draft.timeoutSeconds) : TIMEOUT_SECONDS_LIMIT.max;
  return {
    chatThinkingMode: text(draft.chatThinkingMode),
    chatReasoningEffort: text(draft.chatReasoningEffort),
    chatMaxOutputTokens: Math.min(MAX_OUTPUT_TOKEN_LIMIT, Math.max(0, maxTokens)),
    timeoutSeconds: Math.min(
      TIMEOUT_SECONDS_LIMIT.max,
      Math.max(TIMEOUT_SECONDS_LIMIT.min, timeout),
    ),
  };
}

/** True when the draft would change something the backend actually stores. */
export function generationDiffers(summary: ModelSummary, draft: GenerationDraft): boolean {
  const next = clampGeneration(draft);
  return (
    next.chatThinkingMode !== text(summary.chatThinkingMode) ||
    next.chatReasoningEffort !== text(summary.chatReasoningEffort) ||
    next.chatMaxOutputTokens !== (summary.chatMaxOutputTokens ?? 0) ||
    next.timeoutSeconds !== (summary.timeoutSeconds ?? TIMEOUT_SECONDS_LIMIT.max)
  );
}

export interface ConfigRow {
  key: "main" | "vision" | "subagent" | "generation";
  label: string;
  value: string;
  detail: string;
  tone: RowTone;
}

function keyState(has: boolean): string {
  return has ? "已保存密钥" : "没有密钥";
}

export function defaultConfigRows(summary: ModelSummary): ConfigRow[] {
  const rows: ConfigRow[] = [];
  rows.push({
    key: "main",
    label: "主模型",
    value: summary.chatModel || "未配置",
    detail: [summary.providerLabel || "服务商未填", summary.baseUrl || "地址未填", keyState(summary.hasApiKey)]
      .filter(Boolean)
      .join(" · "),
    tone: summary.chatModel && summary.hasApiKey ? "ok" : "warn",
  });

  const vision = (() => {
    if (!summary.useForVision) {
      return {
        value: "不用于看图",
        detail: "该配置没有开启视觉模型。",
        tone: "neutral" as RowTone,
      };
    }
    if (summary.standaloneVision) {
      return {
        value: summary.visionModel || "未配置",
        detail: ["独立服务", summary.visionBaseUrl || "地址未填", keyState(summary.hasVisionApiKey)]
          .filter(Boolean)
          .join(" · "),
        tone: (summary.visionModel && summary.hasVisionApiKey ? "ok" : "warn") as RowTone,
      };
    }
    return {
      value: summary.visionModel || summary.chatModel || "未配置",
      detail: "与主模型共用同一服务与密钥。",
      tone: (summary.visionModel ? "ok" : "warn") as RowTone,
    };
  })();
  rows.push({ key: "vision", label: "视觉模型", ...vision });

  const sub = summary.subagent;
  if (!sub) {
    rows.push({
      key: "subagent",
      label: "子代理",
      value: "后端未提供",
      detail: "模型服务没有返回子代理配置。",
      tone: "neutral",
    });
  } else if (sub.mode === "independent") {
    rows.push({
      key: "subagent",
      label: "子代理",
      value: sub.model || "未配置",
      detail: [sub.modeLabel, sub.providerId || "服务商未填", keyState(sub.hasApiKey)]
        .filter(Boolean)
        .join(" · "),
      tone: sub.model && sub.hasApiKey ? "ok" : "warn",
    });
  } else {
    rows.push({
      key: "subagent",
      label: "子代理",
      value: sub.mode === "shared_service" ? sub.model || "未配置" : sub.modeLabel,
      detail:
        sub.mode === "shared_service"
          ? "子代理借用主模型的服务与密钥，模型名可不同。"
          : `子代理完全跟随主模型配置 · ${sub.model || summary.chatModel || "未配置"}`,
      tone: sub.configured ? "ok" : "warn",
    });
  }

  rows.push({
    key: "generation",
    label: "生成参数",
    value: `${thinkingModeLabel(summary.chatThinkingMode)} · 强度 ${reasoningEffortLabel(summary.chatReasoningEffort)}`,
    detail: [
      (summary.chatMaxOutputTokens ?? 0) > 0
        ? `最多 ${summary.chatMaxOutputTokens} token 输出`
        : "输出预算用默认值",
      summary.timeoutSeconds ? `超时 ${summary.timeoutSeconds} 秒` : "超时未设置",
    ].join(" · "),
    tone: "neutral",
  });
  return rows;
}

/* ------------------------------------------------------------------ *
 * Writes
 * ------------------------------------------------------------------ */

export interface ModelWriteReceipt {
  ok: boolean;
  status: string;
  message: string;
}

const WRITE_REASON_LABELS: Record<string, string> = {
  forbidden: "桌面端没有获得写入授权，配置未改动。",
  invalid_config: "后端拒绝了这组配置。",
  model_service_api_key_non_ascii: "API Key 包含中文或其他非 ASCII 字符。",
  model_service_api_key_invalid_characters: "API Key 包含空白或控制字符。",
  model_service_protocol_invalid: "不支持的接口协议。",
  model_service_base_url_invalid: "接口地址必须以 http:// 或 https:// 开头。",
  model_service_api_key_missing: "当前协议必须填写 API Key（若换了新的接口地址，旧密钥不会跟着迁过去）。",
  model_service_model_missing: "请先填写模型名。",
  model_service_vision_disabled: "当前配置没有开启视觉模型。",
  model_service_vision_api_protocol_invalid: "不支持的视觉接口协议。",
  model_service_vision_base_url_invalid: "独立视觉服务的接口地址必须以 http:// 或 https:// 开头。",
  model_service_vision_api_key_missing: "独立视觉服务需要填写视觉 API Key（若换了新的接口地址，请重填）。",
  model_service_vision_model_missing: "独立视觉服务需要填写视觉模型名。",
  model_service_preset_not_found: "这个预设已经不存在了，刷新后再试。",
  model_service_presets_write_failed: "预设文件写入失败。",
};

export function modelReasonLabel(reason: string): string {
  const value = text(reason);
  if (!value) return "";
  return WRITE_REASON_LABELS[value] ?? value;
}

/** Turn a raw receipt into one line that never claims more than the backend said. */
export function receiptMessage(payload: unknown, fallback: string): string {
  const raw = record(payload);
  const status = text(raw.status);
  const reason = modelReasonLabel(text(raw.reason));
  const message = text(raw.message);
  if (raw.ok === true) return message || (status ? `${fallback}（${status}）` : fallback);
  return reason || message || (status ? `${fallback}失败（${status}）` : `${fallback}失败`);
}

export async function applyPreset(data: SettingsData, presetId: string): Promise<ModelWriteReceipt> {
  const receipt = await data.post(MODEL_PATHS.service, { presetId });
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已套用预设") };
}

export async function saveChatModel(data: SettingsData, chatModel: string): Promise<ModelWriteReceipt> {
  const receipt = await data.post(MODEL_PATHS.service, { chatModel: text(chatModel) });
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存主模型") };
}

export async function saveVisionModel(data: SettingsData, visionModel: string): Promise<ModelWriteReceipt> {
  const receipt = await data.post(MODEL_PATHS.service, { visionModel: text(visionModel) });
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存视觉模型") };
}

export interface ModelPatchDraft {
  chatModel?: string;
  visionModel?: string;
  generation?: GenerationDraft;
  mainConnection?: MainConnectionDraft;
  visionSettings?: VisionDraft;
  subagent?: SubagentDraft;
}

/** Save all submitted sections atomically; validate before sending any of them. */
export async function saveModelPatch(
  data: SettingsData,
  patch: ModelPatchDraft,
  visionRules: VisionDraftRules = {},
  subagentRules: PresetDraftRules = {},
  subagentProvider: ProviderView | null = null,
): Promise<ModelWriteReceipt> {
  const body: Record<string, unknown> = {};
  if (patch.mainConnection) Object.assign(body, mainConnectionBody(patch.mainConnection));
  if (patch.visionSettings) {
    const problem = visionDraftProblem(patch.visionSettings, visionRules);
    if (problem) throw new Error(problem);
    Object.assign(body, visionBody(patch.visionSettings));
  }
  if (patch.chatModel !== undefined) body.chatModel = text(patch.chatModel);
  if (patch.visionModel !== undefined) body.visionModel = text(patch.visionModel);
  if (patch.generation) {
    const next = clampGeneration(patch.generation);
    body.chatThinkingMode = next.chatThinkingMode;
    body.chatReasoningEffort = next.chatReasoningEffort;
    body.chatMaxOutputTokens = next.chatMaxOutputTokens;
    body.timeoutSeconds = next.timeoutSeconds;
  }
  if (patch.subagent) {
    const problem = subagentDraftProblem(patch.subagent, subagentProvider, subagentRules);
    if (problem) throw new Error(problem);
    body.subagent = subagentBody(patch.subagent);
  }
  const receipt = await data.post(MODEL_PATHS.service, body);
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存未提交的改动") };
}

/** Align endpoint comparison with `providers.py::_normalize_configured_base_url`. */
export function normalizeEndpointUrl(value: string, protocol = ""): string {
  let normalized = text(value).replace(/\/+$/, "");
  const explicit = text(protocol).toLowerCase();
  // Only Anthropic changes configured terminal-path normalization. Match the
  // backend's normalize_api_protocol inference for auto/unset/unknown labels.
  const inferProtocol = !PROTOCOL_CHOICES.some((choice) => choice === explicit);
  const inferredAnthropic = inferProtocol && (normalized.toLowerCase().includes("anthropic") || normalized.toLowerCase().includes("/claude"));
  for (const suffix of ["/chat/completions", "/models"]) {
    if (normalized.endsWith(suffix)) {
      normalized = normalized.slice(0, -suffix.length).replace(/\/+$/, "");
    }
  }
  if ((explicit === "anthropic" || inferredAnthropic) && normalized.endsWith("/v1/messages")) {
    normalized = normalized.slice(0, -"/messages".length);
  }
  return normalized;
}

/** Mirrors providers.same_credential_endpoint, including unchanged environment URLs. */
export function sameCredentialEndpoint(baseUrl: string, protocol: string, original: string, originalProtocol = ""): boolean {
  const requested = text(baseUrl).replace(/\/+$/, "");
  const current = text(original).replace(/\/+$/, "");
  return Boolean(requested && current) && (
    requested === current || normalizeEndpointUrl(requested, protocol) === normalizeEndpointUrl(current, originalProtocol)
  );
}

export interface ProviderPickState {
  autoBaseUrl: string;
  protocolTouched: boolean;
}

/**
 * Switch provider without clearing existing/custom URLs or overwriting a chosen protocol.
 * An empty provider template URL (e.g. `openai_compatible`) never clears a filled address.
 */
export function pickProviderConnectionDraft(
  current: { providerId: string; protocol: string; baseUrl: string },
  nextProvider: ProviderView | null,
  nextProviderId: string,
  state: ProviderPickState,
): { providerId: string; protocol: string; baseUrl: string; autoBaseUrl: string; protocolTouched: boolean } {
  const nextUrl = text(nextProvider?.baseUrl);
  const curUrl = text(current.baseUrl);
  const autoUrl = text(state.autoBaseUrl);
  const shouldAutofillUrl = Boolean(nextUrl) && (!curUrl || (Boolean(autoUrl) && curUrl === autoUrl));
  const baseUrl = shouldAutofillUrl ? nextUrl : current.baseUrl;
  const nextAutoBaseUrl = shouldAutofillUrl ? nextUrl : (curUrl && curUrl === autoUrl ? autoUrl : "");
  const shouldFollowProtocol =
    !state.protocolTouched &&
    Boolean(nextProvider?.protocol) &&
    nextProvider?.id !== "openai_compatible";
  const protocol = shouldFollowProtocol ? nextProvider!.protocol : (text(current.protocol) || nextProvider?.protocol || "openai");
  return {
    providerId: nextProviderId,
    protocol,
    baseUrl,
    autoBaseUrl: nextAutoBaseUrl,
    protocolTouched: state.protocolTouched,
  };
}

export interface MainConnectionDraft {
  providerId: string;
  protocol: string;
  baseUrl: string;
  chatModel: string;
  apiKey: string;
  clearApiKey: boolean;
}

export function mainConnectionBody(draft: MainConnectionDraft): Record<string, unknown> {
  const providerId = text(draft.providerId);
  const protocol = text(draft.protocol) || "openai";
  const baseUrl = text(draft.baseUrl);
  const chatModel = text(draft.chatModel);
  if (!providerId) throw new Error("选一个服务商。");
  if (!baseUrl) throw new Error("填上接口地址。");
  if (!chatModel) throw new Error("填上主模型名。");
  const body: Record<string, unknown> = {
    providerId,
    protocol,
    baseUrl,
    chatModel,
  };
  const key = text(draft.apiKey);
  if (key) body.apiKey = key;
  if (draft.clearApiKey) body.clearApiKey = true;
  return body;
}

/** Update main connection fields on the active config; omitted fields stay preserved by the backend. */
export async function saveMainConnection(
  data: SettingsData,
  draft: MainConnectionDraft,
): Promise<ModelWriteReceipt> {
  const body = mainConnectionBody(draft);
  const receipt = await data.post(MODEL_PATHS.service, body);
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存主模型连接") };
}

export interface VisionDraft {
  useForVision: boolean;
  standaloneVision: boolean;
  visionModel: string;
  visionApiProtocol: string;
  visionBaseUrl: string;
  visionApiKey: string;
  clearVisionApiKey: boolean;
}

export function blankVisionDraft(
  source?: Partial<{
    useForVision: boolean;
    standaloneVision: boolean;
    visionModel: string;
    visionApiProtocol: string;
    visionBaseUrl: string;
  }>,
): VisionDraft {
  return {
    useForVision: source?.useForVision !== false,
    standaloneVision: source?.standaloneVision === true,
    visionModel: text(source?.visionModel),
    visionApiProtocol: text(source?.visionApiProtocol) || "openai",
    visionBaseUrl: text(source?.visionBaseUrl),
    visionApiKey: "",
    clearVisionApiKey: false,
  };
}

export interface VisionDraftRules {
  visionKeyStored?: boolean;
  originalVisionBaseUrl?: string;
  originalVisionProtocol?: string;
}

export function visionDraftProblem(draft: VisionDraft, rules: VisionDraftRules = {}): string {
  if (!draft.useForVision || !draft.standaloneVision) return "";
  const protocol = text(draft.visionApiProtocol) || "openai";
  const baseUrl = text(draft.visionBaseUrl);
  if (!baseUrl) return "填上独立视觉服务的接口地址。";
  if (!text(draft.visionModel)) return "独立视觉服务需要填写视觉模型名。";
  if (protocol !== "ollama" && !text(draft.visionApiKey)) {
    if (draft.clearVisionApiKey || !rules.visionKeyStored) {
      return "独立视觉服务需要填写视觉 API Key。";
    }
    const origUrl = text(rules.originalVisionBaseUrl);
    if (origUrl && !sameCredentialEndpoint(baseUrl, protocol, origUrl, rules.originalVisionProtocol)) {
      return "换了独立视觉服务的接口地址，已保存的视觉密钥不会跟着走，请重新填一次。";
    }
  }
  return "";
}

export function visionBody(draft: VisionDraft): Record<string, unknown> {
  const body: Record<string, unknown> = {
    useForVision: draft.useForVision,
    standaloneVision: draft.useForVision ? draft.standaloneVision : false,
    visionModel: text(draft.visionModel),
  };
  if (draft.useForVision && draft.standaloneVision) {
    body.visionApiProtocol = text(draft.visionApiProtocol) || "openai";
    body.visionBaseUrl = text(draft.visionBaseUrl);
    const key = text(draft.visionApiKey);
    if (key) body.visionApiKey = key;
  }
  if (draft.clearVisionApiKey) body.clearVisionApiKey = true;
  return body;
}

/** Update vision settings on the active config without touching main/subagent connections. */
export async function saveVisionSettings(
  data: SettingsData,
  draft: VisionDraft,
  rules: VisionDraftRules = {},
): Promise<ModelWriteReceipt> {
  const problem = visionDraftProblem(draft, rules);
  if (problem) throw new Error(problem);
  const receipt = await data.post(MODEL_PATHS.service, visionBody(draft));
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存视觉模型配置") };
}

export type ModelTestTarget = "main" | "vision" | "subagent";

/**
 * Run `POST /control-center/model-service/test` against either the active
 * configuration (`draft` omitted) or an unsaved draft / edited preset.
 */
export async function testModelConnection(
  data: SettingsData,
  target: ModelTestTarget,
  options: { presetId?: string; payload?: Record<string, unknown> } = {},
): Promise<ModelWriteReceipt> {
  const body: Record<string, unknown> = {
    ...(options.payload ?? {}),
    target,
  };
  const presetId = text(options.presetId);
  if (presetId) body.presetId = presetId;
  const receipt = await data.post(MODEL_PATHS.test, body);
  const label = target === "vision" ? "视觉模型连接正常" : target === "subagent" ? "子代理连接正常" : "主模型连接正常";
  return {
    ok: record(receipt).ok === true,
    status: text(record(receipt).status),
    message: receiptMessage(receipt, label),
  };
}

/**
 * Send only the generation knobs. The backend backfills every other edited
 * field from the configuration in effect (`_preserve_unedited_fields`), so a
 * partial body never rewrites the connection or the key.
 */
export async function saveGeneration(data: SettingsData, draft: GenerationDraft): Promise<ModelWriteReceipt> {
  const next = clampGeneration(draft);
  const receipt = await data.post(MODEL_PATHS.service, {
    chatThinkingMode: next.chatThinkingMode,
    chatReasoningEffort: next.chatReasoningEffort,
    chatMaxOutputTokens: next.chatMaxOutputTokens,
    timeoutSeconds: next.timeoutSeconds,
  });
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存生成参数") };
}

/* ------------------------------------------------------------------ *
 * Preset writes
 *
 * presets-save snapshots whatever the body describes: a bare name copies the
 * configuration in effect, `presetSource: "new"` starts from a blank connection,
 * and `presetId` rewrites that preset (name included, which is why there is no
 * separate rename call). Nothing here switches the running model — only
 * presets-apply does that.
 * ------------------------------------------------------------------ */

export interface PresetWriteReceipt extends ModelWriteReceipt {
  presetId: string;
}

export async function savePresetFromCurrent(data: SettingsData, name: string): Promise<PresetWriteReceipt> {
  const presetName = text(name);
  if (!presetName) throw new Error("给这份预设起个名字。");
  const raw = record(await data.post(MODEL_PATHS.presetsSave, { presetName }));
  return {
    ok: raw.ok === true,
    status: text(raw.status),
    message: receiptMessage(raw, "已把当前配置存成预设"),
    presetId: text(raw.presetId),
  };
}

/**
 * A preset built from scratch: name, provider, address, key, model and the
 * generation knobs, all typed in the dialog.
 *
 * `presetSource: "new"` is what makes this a real new preset. Without it
 * `prepare_preset_edit` falls back to `existing`, so the body silently becomes
 * a copy of the configuration in effect — the same connection, the same stored
 * secret — and only the name is new. With it the edit source is a blank
 * connection and `reusable_main_secret` refuses to hand over the current key,
 * so nothing is inherited behind the owner's back.
 */
export interface PresetDraft extends GenerationDraft {
  name: string;
  providerId: string;
  protocol: string;
  baseUrl: string;
  apiKey: string;
  chatModel: string;
  vision: VisionDraft;
  subagent: SubagentDraft;
}

export type SubagentMode = "inherit" | "shared_service" | "independent";

export const SUBAGENT_MODE_CHOICES: { value: SubagentMode; label: string; hint: string }[] = [
  {
    value: "inherit",
    label: "跟随主模型",
    hint: "子代理用主模型的地址、密钥、模型和思考参数，这里不用填任何东西。",
  },
  {
    value: "shared_service",
    label: "复用主服务",
    hint: "沿用主模型的地址与密钥，但可以给子代理指定另一个模型和思考预算。",
  },
  {
    value: "independent",
    label: "独立服务商",
    hint: "子代理走自己的服务商、地址和密钥，与主模型完全分开。",
  },
];

/**
 * The subagent half of a preset. Only the fields the chosen mode actually reads
 * are sent (see `subagentBody`): `inherit` ignores all of them, so a preset that
 * follows the main model never stores a second copy of it.
 */
export interface SubagentDraft extends GenerationDraft {
  mode: SubagentMode;
  providerId: string;
  protocol: string;
  baseUrl: string;
  apiKey: string;
  clearApiKey: boolean;
  model: string;
}

/** A stored subagent block, or a clean "follow the main model" when there is none. */
export function blankSubagentDraft(view: SubagentView | null, providers: ProviderView[] = []): SubagentDraft {
  const mode = (["inherit", "shared_service", "independent"] as const).find((item) => item === view?.mode) ?? "inherit";
  const preferred = providers.find((item) => item.id === "openai_compatible") ?? providers[0] ?? null;
  return {
    mode,
    providerId: text(view?.providerId) || preferred?.id || "",
    protocol: text(view?.protocol) || preferred?.protocol || "openai",
    baseUrl: text(view?.baseUrl) || "",
    apiKey: "",
    clearApiKey: false,
    model: view?.mode === "inherit" ? "" : text(view?.model),
    chatThinkingMode: view?.mode === "inherit" ? "" : text(view?.thinkingMode),
    chatReasoningEffort: view?.mode === "inherit" ? "" : text(view?.reasoningEffort),
    chatMaxOutputTokens: view?.mode === "inherit" ? 0 : view?.maxOutputTokens ?? 0,
    timeoutSeconds: view?.mode === "inherit" ? TIMEOUT_SECONDS_LIMIT.max : view?.timeoutSeconds ?? TIMEOUT_SECONDS_LIMIT.max,
  };
}

/** A candidate belongs to the active service, never to an unsaved connection. */
export function subagentModelDraft(summary: ModelSummary, model: string): SubagentDraft {
  const draft = blankSubagentDraft(summary.subagent, summary.providers);
  if (draft.mode === "inherit") {
    draft.mode = "shared_service";
    draft.chatThinkingMode = summary.chatThinkingMode;
    draft.chatReasoningEffort = summary.chatReasoningEffort;
    draft.chatMaxOutputTokens = summary.chatMaxOutputTokens ?? 0;
    draft.timeoutSeconds = summary.timeoutSeconds ?? TIMEOUT_SECONDS_LIMIT.max;
  }
  draft.model = text(model);
  return draft;
}

/** The nested subagent block replaces its knobs; send the active ones in full. */
export async function saveSubagentModel(data: SettingsData, summary: ModelSummary, model: string): Promise<ModelWriteReceipt> {
  const receipt = await data.post(MODEL_PATHS.service, { subagent: subagentBody(subagentModelDraft(summary, model)) });
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已保存子代理模型") };
}

/**
 * The `subagent` object the backend expects (`parsing.py`). `inherit` is sent
 * explicitly so the backend does not fall back to whatever the previous
 * configuration happened to store.
 */
export function subagentBody(draft: SubagentDraft): Record<string, unknown> {
  if (draft.mode === "inherit") return { mode: "inherit" };
  const generation = clampGeneration(draft);
  const body: Record<string, unknown> = {
    mode: draft.mode,
    model: text(draft.model),
    thinkingMode: generation.chatThinkingMode,
    reasoningEffort: generation.chatReasoningEffort,
    maxOutputTokens: generation.chatMaxOutputTokens,
    timeoutSeconds: generation.timeoutSeconds,
  };
  if (draft.mode === "independent") {
    body.providerId = text(draft.providerId);
    body.protocol = text(draft.protocol) || "openai";
    body.baseUrl = text(draft.baseUrl);
    const key = text(draft.apiKey);
    if (key) body.apiKey = key;
    // Only meaningful when there is a stored secret to drop.
    if (draft.clearApiKey) body.clearApiKey = true;
  }
  return body;
}

export interface PresetDraftRules {
  /** The preset being edited already holds a key, so an empty field keeps it. */
  keyStored?: boolean;
  /** The address the edited preset was saved with; a different one cannot reuse that key. */
  originalBaseUrl?: string;
  originalProtocol?: string;
  /** Standalone vision secret rules for editing presets. */
  visionKeyStored?: boolean;
  originalVisionBaseUrl?: string;
  originalVisionProtocol?: string;
  /** Same question for the subagent connection, which keeps its own secret. */
  subagentKeyStored?: boolean;
  subagentOriginalBaseUrl?: string;
  subagentOriginalProtocol?: string;
}

/** One reason the dialog cannot be saved yet, or "" when it can. */
export function presetDraftProblem(
  draft: PresetDraft,
  provider: ProviderView | null,
  rules: PresetDraftRules = {},
  subagentProvider: ProviderView | null = null,
): string {
  if (!text(draft.name)) return "给这份预设起个名字。";
  if (!text(draft.providerId)) return "选一个服务商。";
  if (!text(draft.baseUrl)) return "填上接口地址。";
  if (!text(draft.chatModel)) return "填上模型名。";
  if (provider && provider.apiKeyRequired && !text(draft.apiKey)) {
    if (!rules.keyStored) {
      return `${provider.label} 需要 API Key，新预设不会沿用当前配置里已保存的密钥。`;
    }
    // The backend reuses the stored secret while the normalized endpoint URL is unchanged.
    const original = text(rules.originalBaseUrl);
    if (original && !sameCredentialEndpoint(draft.baseUrl, draft.protocol, original, rules.originalProtocol)) {
      return "换了接口地址，已保存的密钥不能跟着走，请重新填一次 API Key。";
    }
  }
  const visionProblem = visionDraftProblem(draft.vision, rules);
  if (visionProblem) return visionProblem;
  return subagentDraftProblem(draft.subagent, subagentProvider, rules);
}

/**
 * Build the request payload representing a preset draft. Used both when saving
 * and when testing an unsaved draft (`presetSource: "new"` prevents `/test` from
 * borrowing secrets out of the currently active configuration).
 */
export function presetDraftPayload(draft: PresetDraft, editingPresetId = ""): Record<string, unknown> {
  const generation = clampGeneration(draft);
  const id = text(editingPresetId);
  const body: Record<string, unknown> = {
    ...(id ? { presetId: id } : { presetSource: "new" }),
    presetName: text(draft.name),
    providerId: text(draft.providerId),
    protocol: text(draft.protocol) || "openai",
    baseUrl: text(draft.baseUrl),
    chatModel: text(draft.chatModel),
    chatThinkingMode: generation.chatThinkingMode,
    chatReasoningEffort: generation.chatReasoningEffort,
    chatMaxOutputTokens: generation.chatMaxOutputTokens,
    timeoutSeconds: generation.timeoutSeconds,
    ...visionBody(draft.vision),
    subagent: subagentBody(draft.subagent),
  };
  const apiKey = text(draft.apiKey);
  if (apiKey) body.apiKey = apiKey;
  return body;
}

/** The subagent half of `presetDraftProblem`; each mode needs a different minimum. */
export function subagentDraftProblem(
  draft: SubagentDraft,
  provider: ProviderView | null,
  rules: PresetDraftRules = {},
): string {
  if (draft.mode === "inherit") return "";
  if (!text(draft.model)) {
    return draft.mode === "independent"
      ? "独立服务商模式下，子代理要有自己的模型名。"
      : "复用主服务时也要给子代理指定模型名。";
  }
  if (draft.mode !== "independent") return "";
  if (!text(draft.providerId)) return "给子代理选一个服务商。";
  if (!text(draft.baseUrl)) return "填上子代理的接口地址。";
  if (provider && provider.apiKeyRequired && !text(draft.apiKey) && !draft.clearApiKey) {
    if (!rules.subagentKeyStored) {
      return `${provider.label} 需要 API Key，新建预设不会沿用别处的子代理密钥。`;
    }
    const original = text(rules.subagentOriginalBaseUrl);
    if (original && !sameCredentialEndpoint(draft.baseUrl, draft.protocol, original, rules.subagentOriginalProtocol)) {
      return "换了子代理的接口地址，已保存的密钥不能跟着走，请重新填一次。";
    }
  }
  return "";
}

export async function createPreset(
  data: SettingsData,
  draft: PresetDraft,
  provider: ProviderView | null,
  subagentProvider: ProviderView | null = null,
): Promise<PresetWriteReceipt> {
  const problem = presetDraftProblem(draft, provider, {}, subagentProvider);
  if (problem) throw new Error(problem);
  const body = presetDraftPayload(draft);
  const raw = record(await data.post(MODEL_PATHS.presetsSave, body));
  return {
    ok: raw.ok === true,
    status: text(raw.status),
    message: receiptMessage(raw, "已保存预设"),
    presetId: text(raw.presetId),
  };
}

/**
 * Edit a saved preset in place: the same body as `createPreset`, keyed by
 * `presetId` instead of `presetSource`, so `prepare_preset_edit` uses that preset
 * as the edit source. A blank key keeps the preset's own
 * secret as long as the connection did not change. The subagent block is always
 * sent, because "follow the main model" has to overwrite a previous independent
 * connection rather than inherit it.
 */
export async function updatePreset(
  data: SettingsData,
  presetId: string,
  draft: PresetDraft,
  provider: ProviderView | null,
  rules: PresetDraftRules = {},
  subagentProvider: ProviderView | null = null,
): Promise<PresetWriteReceipt> {
  const id = text(presetId);
  if (!id) throw new Error("缺少预设编号，刷新后再试。");
  const problem = presetDraftProblem(draft, provider, rules, subagentProvider);
  if (problem) throw new Error(problem);
  const body = presetDraftPayload(draft, id);
  const raw = record(await data.post(MODEL_PATHS.presetsSave, body));
  return {
    ok: raw.ok === true,
    status: text(raw.status),
    message: receiptMessage(raw, "预设已更新"),
    presetId: text(raw.presetId),
  };
}

export async function deletePreset(data: SettingsData, presetId: string): Promise<ModelWriteReceipt> {
  if (!text(presetId)) throw new Error("缺少要删除的预设编号。");
  const receipt = await data.post(MODEL_PATHS.presetsDelete, { presetId });
  return { ok: record(receipt).ok === true, status: text(record(receipt).status), message: receiptMessage(receipt, "已删除预设") };
}

/* ------------------------------------------------------------------ *
 * Candidate probe
 * ------------------------------------------------------------------ */

export interface CandidateResult {
  available: boolean;
  models: string[];
  reason: string;
}

/** Live probe of the provider's model list; failure keeps the current value. */
export async function readCandidates(
  data: SettingsData,
  target: ModelTestTarget = "main",
  options: { payload?: Record<string, unknown>; presetId?: string } = {},
): Promise<CandidateResult> {
  try {
    const body: Record<string, unknown> = { ...(options.payload ?? {}) };
    if (target !== "main" || options.payload) body.target = target;
    const presetId = text(options.presetId);
    if (presetId) body.presetId = presetId;
    const payload = await data.post(MODEL_PATHS.candidates, body);
    const raw = record(payload);
    if (raw.ok === false) return { available: false, models: [], reason: receiptMessage(raw, "候选模型读取失败。") };
    const models = Array.isArray(raw.models) ? raw.models.map(text).filter(Boolean) : [];
    if (!models.length) return { available: false, models: [], reason: "后端没有返回任何模型名。" };
    return { available: true, models, reason: "" };
  } catch (error) {
    return {
      available: false,
      models: [],
      reason: modelReasonLabel(error instanceof Error ? error.message : String(error ?? "")) || "候选模型读取失败。",
    };
  }
}

/* ------------------------------------------------------------------ *
 * Reads
 * ------------------------------------------------------------------ */

export async function readModelService(data: SettingsData): Promise<ModelSummary> {
  try {
    return shapeModelService(await data.get(MODEL_PATHS.service));
  } catch (error) {
    const reason = modelReasonLabel(error instanceof Error ? error.message : String(error ?? ""));
    return unavailableModel(reason || "模型服务配置读取失败。");
  }
}
