/**
 * Shaping for the 系统 settings page: one conclusion, what needs attention, one
 * service line, and collapsible technical detail.
 *
 * Everything comes from a real `/control-center/snapshot` read; a field that is
 * absent stays absent instead of being defaulted into a plausible status. The
 * page deliberately drops the old control-centre monitoring cards (CPU / memory
 * / network) — "运行正常" already answers the only question they were answering.
 *
 * Device-level controls (电脑操作输入 / 个人 Chrome) live in `device-control.ts`
 * and are controlled directly on the 系统 page when a native desktop port is
 * present; 看屏幕 / 适度主动 live on the 感知 page.
 */

import type { SettingsData } from "./data";
import { profileQuery, type SettingsIdentity } from "./capabilities";

export type Tone = "ok" | "warn" | "err" | "neutral";

export const SYSTEM_PATHS = {
  snapshot: "/control-center/snapshot",
} as const;

type UnknownRecord = Record<string, unknown>;

function record(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as UnknownRecord) : {};
}

function text(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export interface SystemService {
  id: string;
  label: string;
  ready: boolean;
  optional: boolean;
  /** Raw status from the payload, shown as-is so a failure is never softened. */
  status: string;
  detail: string;
}

export interface SystemIssue {
  tone: Tone;
  title: string;
  detail: string;
}

export interface SystemDetailRow {
  label: string;
  value: string;
}

export interface SystemHealth {
  available: boolean;
  reason: string;
  tone: Tone;
  /** 运行正常 / 需要留意 / 连接异常 */
  label: string;
  detail: string;
  services: SystemService[];
  /** Only the services that are not ready; empty means the one-line summary. */
  failing: SystemService[];
  issues: SystemIssue[];
  details: SystemDetailRow[];
  observedAt: string;
}

function serviceStatus(block: UnknownRecord): string {
  return text(block.status) || text(block.error) || text(block.reason);
}

function readServices(runtime: UnknownRecord): SystemService[] {
  const health = record(runtime.health);
  const diagnostics = record(runtime.diagnostics);
  const workspace = record(runtime.workspace);
  const manifest = record(runtime.resourceManifest);
  const execution = record(runtime.executionPolicy);
  const resources = record(runtime.resourcePolicy);
  const metrics = runtime.metrics;

  const definitions: Array<{
    id: string;
    label: string;
    optional: boolean;
    block: UnknownRecord;
    ready: boolean;
  }> = [
    {
      id: "health",
      label: "核心服务",
      optional: false,
      block: health,
      ready: health.ok !== false && (text(health.status) === "ok" || finite(health.pid) !== null),
    },
    {
      id: "diagnostics",
      label: "诊断接口",
      optional: false,
      block: diagnostics,
      ready: diagnostics.ok !== false && text(diagnostics.status) === "ok",
    },
    {
      id: "workspace",
      label: "工作区",
      optional: false,
      block: workspace,
      ready: workspace.ok === true,
    },
    {
      id: "manifest",
      label: "角色资源",
      optional: false,
      block: manifest,
      // Presence of a schema version is the only readiness signal this block has.
      ready: finite(manifest.schema_version) !== null || Object.keys(record(manifest.defaults)).length > 0,
    },
    {
      id: "execution",
      label: "执行策略",
      optional: true,
      block: execution,
      ready: execution.ok === true,
    },
    {
      id: "resources",
      label: "资源策略",
      optional: true,
      block: resources,
      ready: resources.ok === true,
    },
    {
      id: "metrics",
      label: "运行指标",
      optional: true,
      block: {},
      ready: typeof metrics === "string" && metrics.trim() !== "",
    },
  ];

  return definitions.map((definition) => ({
    id: definition.id,
    label: definition.label,
    ready: definition.ready,
    optional: definition.optional,
    status: serviceStatus(definition.block),
    detail: definition.ready
      ? "最近一次读取成功"
      : serviceStatus(definition.block) || "没有返回状态",
  }));
}

function readDetails(runtime: UnknownRecord, diagnostics: UnknownRecord): SystemDetailRow[] {
  const health = record(runtime.health);
  const contract = record(record(health.contracts).desktop_pet);
  const resources = record(diagnostics.resources);
  const manifest = record(runtime.resourceManifest);
  const defaults = record(manifest.defaults);
  const rows: SystemDetailRow[] = [
    { label: "进程号", value: text(health.pid) },
    { label: "契约版本", value: text(contract.version) },
    { label: "角色包", value: text(resources.character_pack_id) || text(manifest.character_pack_id) },
    { label: "可用表情", value: finite(resources.emotion_count) !== null ? String(finite(resources.emotion_count)) : "" },
    { label: "默认服装", value: text(defaults.desktop_pet_outfit) || text(defaults.outfit) },
    { label: "视频下载", value: health.yt_dlp === true ? "可用" : health.yt_dlp === false ? "不可用" : "" },
    { label: "已声明能力", value: String(Array.isArray(record(diagnostics.capabilities).declared) ? (record(diagnostics.capabilities).declared as unknown[]).length : "") },
  ];
  return rows.filter((row) => row.value !== "");
}

function formatMoment(value: unknown): string {
  const raw = text(value);
  if (!raw) return "";
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw;
  return date.toLocaleString("zh-CN", { hour12: false });
}

/**
 * Reads one snapshot payload. `available` is false only when the payload itself
 * is unusable, so the page can say "读不到" instead of showing empty successes.
 */
export function readSystemHealth(raw: unknown): SystemHealth {
  const root = record(raw);
  const runtime = record(root.runtime);
  if (root.ok === false || Object.keys(runtime).length === 0) {
    const reason = text(root.reason) || text(root.detail) || "snapshot_unavailable";
    return {
      available: false,
      reason,
      tone: "err",
      label: "连接异常",
      detail: reason,
      services: [],
      failing: [],
      issues: [{ tone: "err", title: "读不到运行状态", detail: reason }],
      details: [],
      observedAt: formatMoment(root.generatedAt),
    };
  }

  const diagnostics = record(runtime.diagnostics);
  const services = readServices(runtime);
  const failing = services.filter((service) => !service.ready && !service.optional);
  const optionalFailing = services.filter((service) => !service.ready && service.optional);

  const issues: SystemIssue[] = failing.map((service) => ({
    tone: service.id === "health" ? "err" : "warn",
    title: `${service.label}没有就绪`,
    detail: service.detail,
  }));
  for (const service of optionalFailing) {
    issues.push({
      tone: "warn",
      title: `${service.label}不可用`,
      detail: `${service.detail}（可选，不影响对话）`,
    });
  }
  const optionalFailingBlock = record(runtime.workspace);
  if (optionalFailingBlock.ok === false && text(optionalFailingBlock.reason)) {
    issues.push({ tone: "warn", title: "工作区读取失败", detail: text(optionalFailingBlock.reason) });
  }

  const seen = new Set<string>();
  const deduped = issues.filter((issue) => {
    if (seen.has(issue.title)) return false;
    seen.add(issue.title);
    return true;
  });

  const tone: Tone = failing.length ? (failing.some((s) => s.id === "health") ? "err" : "warn") : deduped.length ? "warn" : "ok";
  const label = tone === "ok" ? "运行正常" : tone === "warn" ? "需要留意" : "连接异常";

  return {
    available: true,
    reason: "",
    tone,
    label,
    detail:
      tone === "ok"
        ? "核心服务与诊断接口都已就绪"
        : deduped[0]?.detail || deduped[0]?.title || "部分状态暂不可用",
    services,
    failing,
    issues: deduped.slice(0, 8),
    details: readDetails(runtime, diagnostics),
    observedAt: formatMoment(root.generatedAt),
  };
}

export interface SystemReadResult extends SystemHealth {}

/** One real read; throws with the backend reason instead of returning a fake state. */
export async function readSystem(data: SettingsData, identity?: SettingsIdentity): Promise<SystemHealth> {
  const query = profileQuery(identity);
  const raw = await data.get<unknown>(SYSTEM_PATHS.snapshot, query ?? {});
  return readSystemHealth(raw);
}
