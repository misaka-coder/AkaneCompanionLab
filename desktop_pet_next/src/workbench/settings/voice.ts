/**
 * Service and voice-profile shaping for the 声音 settings page.
 *
 * Scope split: every TTS_* key in the settings catalog is declared
 * managed_in=MANAGED_CAPABILITIES, and set_override() only accepts runtime keys
 * that are neither sensitive nor owned by another surface, so a saved value
 * comes back as not_editable. Service parameters therefore stay with the 能力
 * page, while this module also handles lightweight TTS preview tests and
 * binding/clearing the current character pack's voice profile.
 *
 * The pet's own speech switch, microphone and volume are a different thing:
 * they belong to the pet window's runtime and arrive over the live channel,
 * shaped by live.ts. The page renders those as real controls.
 *
 * Both reads are independent: a failing voice-profile read must not blank out
 * the provider list, and the page says which half failed.
 */
import type { SettingsData } from "./data";
import { profileQuery, type SettingsIdentity } from "./capabilities";
import type { VoiceBindingPort } from "../transport/api";

export const VOICE_PATHS = {
  providers: "/capabilities/providers",
  profiles: "/capabilities/voice-profiles",
  ttsTest: (providerId: string) =>
    `/capabilities/providers/${encodeURIComponent(providerId)}/tts-test`,
} as const;

export type VoiceTone = "ok" | "warn" | "err" | "neutral";

type UnknownRecord = Record<string, unknown>;

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
const count = (value: unknown) => (typeof value === "number" && Number.isFinite(value) ? value : 0);

export interface SpeechService {
  id: string;
  name: string;
  kind: "tts" | "asr" | "other";
  kindLabel: string;
  statusLabel: string;
  tone: VoiceTone;
  endpoint: string;
  /** Backend reason code, worded when known and passed through otherwise. */
  reason: string;
  usedBy: string;
}

export interface VoiceProfile {
  id: string;
  name: string;
  providerId: string;
  detail: string;
  emotionSamples: number;
}

export interface VoiceProviderGroup {
  providerId: string;
  providerName: string;
  profiles: VoiceProfile[];
}

export interface VoiceView {
  available: boolean;
  message: string;
  tone: VoiceTone;
  summary: string;
  tts: SpeechService[];
  asr: SpeechService[];
  groups: VoiceProviderGroup[];
  profileTotal: number;
  /** Ready speech services, counted the way the page words its conclusion. */
  readyCount: number;
  /** Services that are configured but not ready, or not configured at all. */
  unfinished: number;
  /** Profiles with no emotion samples: she cannot switch tone per emotion. */
  emotionless: number;
  notes: string[];
}

const STATUS_COPY: Record<string, { label: string; tone: VoiceTone }> = {
  ready: { label: "就绪", tone: "ok" },
  configured: { label: "已配置", tone: "neutral" },
  missing_config: { label: "未配置", tone: "err" },
  disabled: { label: "已关闭", tone: "neutral" },
  error: { label: "异常", tone: "err" },
  unreachable: { label: "连不上", tone: "err" },
};

const REASON_COPY: Record<string, string> = {
  provider_endpoint_missing: "还没填服务地址",
  provider_disabled: "这个服务被关掉了",
  provider_unreachable: "服务暂时连不上",
  status_configured: "填好了配置，还没试过连通",
  requested_voice_profile_missing: "角色声线档案没配，会退回默认声线",
  requested_provider_missing_config: "请求的语音服务还没配置",
  requested_provider_missing_executor: "本地执行器没装或没发现",
  requested_provider_missing_model: "声线模型缺了",
};

const USED_BY_COPY: Record<string, string> = {
  voice: "语音",
  desktop_pet: "桌宠",
  qq: "QQ",
  workshop: "工坊",
  image: "出图",
};

const KIND_COPY: Record<string, { kind: SpeechService["kind"]; label: string }> = {
  tts_provider: { kind: "tts", label: "语音合成" },
  asr_provider: { kind: "asr", label: "语音识别" },
  asset_processor: { kind: "other", label: "其他" },
};

function statusOf(raw: UnknownRecord): { label: string; tone: VoiceTone } {
  const code = text(raw.status);
  return STATUS_COPY[code] ?? { label: code || "状态未知", tone: "neutral" };
}

function readServices(raw: unknown): SpeechService[] {
  if (!isRecord(raw)) return [];
  const rows = Array.isArray(raw.providers) ? raw.providers : [];
  const services: SpeechService[] = [];
  for (const item of rows) {
    if (!isRecord(item)) continue;
    const id = text(item.id);
    if (!id) continue;
    const kindInfo = KIND_COPY[text(item.type)] ?? { kind: "other" as const, label: text(item.type) || "其他" };
    const status = statusOf(item);
    const reasonCode = text(item.reason);
    const usedBy = (Array.isArray(item.usedBy) ? item.usedBy : [])
      .map((value) => USED_BY_COPY[text(value)] ?? text(value))
      .filter(Boolean)
      .join("、");
    services.push({
      id,
      name: text(item.name) || id,
      kind: kindInfo.kind,
      kindLabel: kindInfo.label,
      statusLabel: status.label,
      tone: status.tone,
      endpoint: text(item.endpoint),
      reason: REASON_COPY[reasonCode] ?? reasonCode,
      usedBy,
    });
  }
  return services;
}

function readProfiles(raw: unknown): VoiceProfile[] {
  if (!isRecord(raw)) return [];
  const rows = Array.isArray(raw.voiceProfiles) ? raw.voiceProfiles : [];
  const profiles: VoiceProfile[] = [];
  for (const item of rows) {
    if (!isRecord(item)) continue;
    const id = text(item.voiceProfileId) || text(item.id);
    if (!id) continue;
    // gpt-sovits profiles carry a reference clip; irodori ones carry a voice id.
    const reference = text(item.referenceAudioName);
    const irodori = text(item.irodoriVoiceId);
    profiles.push({
      id,
      name: text(item.name) || id,
      providerId: text(item.providerId),
      detail: reference || (irodori ? `声线 ${irodori}` : ""),
      emotionSamples: count(item.emotionSampleCount),
    });
  }
  return profiles;
}

function groupProfiles(profiles: VoiceProfile[], services: SpeechService[]): VoiceProviderGroup[] {
  const names = new Map(services.map((service) => [service.id, service.name]));
  const buckets = new Map<string, VoiceProfile[]>();
  for (const profile of profiles) {
    const key = profile.providerId || "unknown";
    buckets.set(key, [...(buckets.get(key) ?? []), profile]);
  }
  return [...buckets.entries()].map(([providerId, items]) => ({
    providerId,
    providerName: names.get(providerId) ?? providerId,
    profiles: items,
  }));
}

export interface VoiceReadResult {
  view: VoiceView;
  /** Half-payload failures, kept separate from a fully unavailable page. */
  failures: string[];
}

export function readVoice(providers: unknown, profiles: unknown): VoiceView {
  const services = readServices(providers);
  const allProfiles = readProfiles(profiles);
  const tts = services.filter((service) => service.kind === "tts");
  const asr = services.filter((service) => service.kind === "asr");
  const speech = [...tts, ...asr];
  const readyCount = speech.filter((service) => service.tone === "ok").length;
  const unfinished = speech.filter((service) => service.tone !== "ok").length;
  const emotionless = allProfiles.filter((profile) => profile.emotionSamples === 0).length;
  const groups = groupProfiles(allProfiles, services);

  const notes = [
    "总开关、麦克风和音量在本页顶部，改的是桌宠窗口的实时状态。",
    "服务与声线的连接参数由能力页管理；这里可直接试听服务/声线，并把声线绑定到当前角色。",
  ];
  if (emotionless > 0 && allProfiles.length > 0) {
    notes.push(
      `${emotionless} 个声线还没有情绪样本，她按情绪换语气时只能退回默认声线。`,
    );
  }

  let summary: string;
  let tone: VoiceTone;
  if (!isRecord(providers)) {
    summary = "语音服务列表没读到，这一页现在只能确认它不可用。";
    tone = "err";
  } else if (speech.length === 0) {
    summary = "没有发现任何语音服务。";
    tone = "warn";
  } else if (readyCount === 0) {
    summary = "语音服务一个都没就绪，她只能用文字回复。";
    tone = "err";
  } else if (unfinished > 0) {
    summary = `${readyCount} 个语音服务就绪，${unfinished} 个还没配好；可用声线 ${allProfiles.length} 个。`;
    tone = "warn";
  } else {
    summary = `语音服务全部就绪，可用声线 ${allProfiles.length} 个。`;
    tone = "ok";
  }

  return {
    available: isRecord(providers),
    message: "",
    tone,
    summary,
    tts,
    asr,
    groups,
    profileTotal: allProfiles.length,
    readyCount,
    unfinished,
    emotionless,
    notes,
  };
}

function reasonOf(failure: unknown): string {
  return failure instanceof Error ? failure.message : String(failure ?? "");
}

export async function readVoiceSettings(
  data: SettingsData,
  identity?: SettingsIdentity,
): Promise<VoiceReadResult> {
  const query = profileQuery(identity) ?? {};
  const [providers, profiles] = await Promise.allSettled([
    data.get<unknown>(VOICE_PATHS.providers, query),
    data.get<unknown>(VOICE_PATHS.profiles, query),
  ]);
  if (providers.status === "rejected" && profiles.status === "rejected") {
    throw new Error(reasonOf(providers.reason));
  }
  const view = readVoice(
    providers.status === "fulfilled" ? providers.value : null,
    profiles.status === "fulfilled" ? profiles.value : null,
  );
  const failures: string[] = [];
  if (providers.status === "rejected") failures.push(`语音服务列表：${reasonOf(providers.reason)}`);
  if (profiles.status === "rejected") failures.push(`声线列表：${reasonOf(profiles.reason)}`);
  return { view, failures };
}

export interface TtsTestRequest {
  providerId: string;
  voiceProfileId?: string;
  characterPackId?: string;
  text?: string;
  emotion?: string;
}

export interface TtsTestResult {
  ok: boolean;
  status: string;
  providerId: string;
  mediaType: string;
  audioBase64: string;
  audioBytes: number;
  voiceProfileId: string;
  voiceProfileName: string;
  profileApplied: boolean;
  emotion: string;
  emotionApplied: boolean;
}

export async function runProviderTtsTest(
  data: SettingsData,
  request: TtsTestRequest,
  identity?: SettingsIdentity,
): Promise<TtsTestResult> {
  const providerId = request.providerId.trim();
  if (!providerId) throw new Error("缺少语音服务 ID。");
  const body: Record<string, unknown> = {};
  if (request.voiceProfileId?.trim()) body.voiceProfileId = request.voiceProfileId.trim();
  if (request.characterPackId?.trim()) body.characterPackId = request.characterPackId.trim();
  if (request.text?.trim()) body.text = request.text.trim();
  if (request.emotion?.trim()) body.emotion = request.emotion.trim();
  const raw = await data.post<UnknownRecord>(
    VOICE_PATHS.ttsTest(providerId),
    body,
    profileQuery(identity) ?? {},
  );
  const audioBase64 = text(raw?.audioBase64);
  if (!audioBase64) throw new Error("试听返回里没有音频数据。");
  return {
    ok: raw?.ok !== false,
    status: text(raw?.status),
    providerId: text(raw?.providerId) || providerId,
    mediaType: text(raw?.mediaType) || "audio/wav",
    audioBase64,
    audioBytes: count(raw?.audioBytes),
    voiceProfileId: text(raw?.voiceProfileId),
    voiceProfileName: text(raw?.voiceProfileName),
    profileApplied: raw?.profileApplied === true,
    emotion: text(raw?.emotion),
    emotionApplied: raw?.emotionApplied === true,
  };
}

export function base64AudioToBlob(audioBase64: string, mediaType = "audio/wav"): Blob {
  const binary = atob(audioBase64.trim());
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new Blob([bytes], { type: mediaType || "audio/wav" });
}

export interface CharacterVoiceBinding {
  packId: string;
  packName: string;
  provider: string;
  profileId: string;
  notes: string;
}

function shapePackVoice(item: unknown): CharacterVoiceBinding | null {
  if (!isRecord(item)) return null;
  const packId = text(item.id);
  if (!packId) return null;
  const profile = isRecord(item.profile) ? item.profile : {};
  const voice = isRecord(profile.voice) ? profile.voice : {};
  return {
    packId,
    packName: text(profile.name) || packId,
    provider: text(voice.provider),
    profileId: text(voice.profileId) || text(voice.profile_id),
    notes: text(voice.notes),
  };
}

export async function readCurrentCharacterVoice(
  port: VoiceBindingPort,
  packId: string,
): Promise<CharacterVoiceBinding | null> {
  const wanted = packId.trim();
  if (!wanted) return null;
  const raw = await port.listPacks();
  if (!Array.isArray(raw)) return null;
  for (const item of raw) {
    const shaped = shapePackVoice(item);
    if (shaped && shaped.packId === wanted) return shaped;
  }
  return null;
}

export async function bindCharacterVoice(
  port: VoiceBindingPort,
  packId: string,
  provider: string,
  profileId: string,
  notes = "由她的书桌设置。",
): Promise<CharacterVoiceBinding | null> {
  const cleanPack = packId.trim();
  const cleanProvider = provider.trim();
  const cleanProfile = profileId.trim();
  if (!cleanPack) throw new Error("缺少当前角色包 ID。");
  if (!cleanProvider || !cleanProfile) throw new Error("缺少语音服务或声线 ID。");
  const updated = await port.assign({
    packId: cleanPack,
    provider: cleanProvider,
    profileId: cleanProfile,
    notes,
  });
  return shapePackVoice(updated);
}

export async function clearCharacterVoice(
  port: VoiceBindingPort,
  packId: string,
): Promise<CharacterVoiceBinding | null> {
  const cleanPack = packId.trim();
  if (!cleanPack) throw new Error("缺少当前角色包 ID。");
  const updated = await port.clear(cleanPack);
  return shapePackVoice(updated);
}

