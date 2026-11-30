import { describe, expect, it } from "vitest";
import type { SettingsData } from "./data";
import type { VoiceBindingPort } from "../transport/api";
import {
  VOICE_PATHS,
  base64AudioToBlob,
  bindCharacterVoice,
  clearCharacterVoice,
  readCurrentCharacterVoice,
  readVoice,
  readVoiceSettings,
  runProviderTtsTest,
} from "./voice";

/** Shapes copied from live /capabilities/providers and /capabilities/voice-profiles. */
function liveProviders() {
  return {
    ok: true,
    status: "available",
    providers: [
      {
        id: "provider.comfyui.local",
        type: "asset_processor",
        name: "本地 ComfyUI",
        status: "configured",
        reason: "status_configured",
        endpoint: "http://127.0.0.1:8188",
        usedBy: ["workshop", "image", "desktop_pet"],
      },
      {
        id: "provider.tts.gpt_sovits.local",
        type: "tts_provider",
        name: "本地 GPT-SoVITS",
        status: "ready",
        reason: "",
        endpoint: "http://127.0.0.1:9880",
        usedBy: ["voice", "desktop_pet"],
      },
      {
        id: "provider.tts.irodori.local",
        type: "tts_provider",
        name: "本地 Irodori-TTS",
        status: "ready",
        reason: "",
        endpoint: "http://127.0.0.1:9890",
        usedBy: ["voice", "desktop_pet", "qq"],
      },
      {
        id: "provider.asr.openai_compat.local",
        type: "asr_provider",
        name: "本地 OpenAI 兼容 ASR",
        status: "missing_config",
        reason: "provider_endpoint_missing",
        endpoint: "",
        usedBy: ["voice", "desktop_pet"],
      },
    ],
  };
}

function liveProfiles() {
  return {
    ok: true,
    status: "available",
    voiceProfiles: [
      {
        id: "akane",
        voiceProfileId: "akane",
        providerId: "provider.tts.gpt_sovits.local",
        name: "阿卡娜",
        referenceAudioName: "ep12__ep12_031.wav",
        emotionSampleCount: 0,
      },
      {
        id: "cecilia_irodori_calm",
        voiceProfileId: "cecilia_irodori_calm",
        providerId: "provider.tts.irodori.local",
        name: "塞西莉亚 · Irodori",
        referenceAudioName: "",
        irodoriVoiceId: "cecilia",
        emotionSampleCount: 2,
      },
    ],
  };
}

function fakeData(overrides: { providers?: unknown; profiles?: unknown } = {}) {
  const calls: { path: string }[] = [];
  const data: SettingsData = {
    async get<T>(path: string) {
      calls.push({ path });
      if (path === VOICE_PATHS.providers) {
        if (overrides.providers instanceof Error) throw overrides.providers;
        return (overrides.providers ?? liveProviders()) as unknown as T;
      }
      if (overrides.profiles instanceof Error) throw overrides.profiles;
      return (overrides.profiles ?? liveProfiles()) as unknown as T;
    },
    async read<T>(): Promise<T> {
      throw new Error("unexpected open read");
    },
    async post<T>() {
      void (null as unknown as T);
      throw new Error("the voice page must not write");
    },
  };
  return { data, calls };
}

describe("voice settings shaping", () => {
  it("splits speech services into synthesis and recognition", () => {
    const view = readVoice(liveProviders(), liveProfiles());
    expect(view.tts.map((item) => item.name)).toEqual(["本地 GPT-SoVITS", "本地 Irodori-TTS"]);
    expect(view.asr.map((item) => item.name)).toEqual(["本地 OpenAI 兼容 ASR"]);
    // The asset processor is neither, and must not be counted as speech.
    expect(view.readyCount).toBe(2);
    expect(view.unfinished).toBe(1);
    expect(view.tone).toBe("warn");
    expect(view.summary).toContain("2 个语音服务就绪");
  });

  it("words a known failure reason and keeps an unknown one as-is", () => {
    const view = readVoice(liveProviders(), liveProfiles());
    expect(view.asr[0]?.reason).toBe("还没填服务地址");
    const odd = liveProviders();
    odd.providers[3].reason = "something_new";
    expect(readVoice(odd, liveProfiles()).asr[0]?.reason).toBe("something_new");
  });

  it("keeps profiles under their own provider and reads both reference styles", () => {
    const view = readVoice(liveProviders(), liveProfiles());
    expect(view.groups.map((group) => group.providerId)).toEqual([
      "provider.tts.gpt_sovits.local",
      "provider.tts.irodori.local",
    ]);
    expect(view.groups[1]?.providerName).toBe("本地 Irodori-TTS");
    expect(view.groups[0]?.profiles[0]?.detail).toBe("ep12__ep12_031.wav");
    expect(view.groups[1]?.profiles[0]?.detail).toBe("声线 cecilia");
  });

  it("counts profiles that cannot follow an emotion", () => {
    const view = readVoice(liveProviders(), liveProfiles());
    expect(view.emotionless).toBe(1);
    expect(view.notes.some((note) => note.includes("情绪样本"))).toBe(true);
  });

  it("says nothing is usable when no speech service is ready", () => {
    const broken = liveProviders();
    for (const item of broken.providers) item.status = "missing_config";
    const view = readVoice(broken, liveProfiles());
    expect(view.tone).toBe("err");
    expect(view.summary).toContain("只能用文字回复");
  });

  it("keeps a half-failed read instead of blanking the whole page", async () => {
    const { data } = fakeData({ profiles: new Error("voice profiles unavailable") });
    const result = await readVoiceSettings(data);
    expect(result.view.available).toBe(true);
    expect(result.view.tts).toHaveLength(2);
    expect(result.view.groups).toEqual([]);
    expect(result.failures[0]).toContain("声线列表");
  });

  it("fails honestly when neither read works", async () => {
    const { data } = fakeData({
      providers: new Error("providers down"),
      profiles: new Error("profiles down"),
    });
    await expect(readVoiceSettings(data)).rejects.toThrow("providers down");
  });

  it("reads both routes and never posts", async () => {
    const { data, calls } = fakeData();
    await readVoiceSettings(data);
    expect(calls.map((call) => call.path)).toEqual([VOICE_PATHS.providers, VOICE_PATHS.profiles]);
  });

  it("posts provider tts-test preview and decodes returned base64 audio", async () => {
    const posted: { path: string; body: Record<string, unknown>; query?: Record<string, unknown> }[] = [];
    const data: SettingsData = {
      async get<T>(): Promise<T> {
        throw new Error("unexpected get");
      },
      async read<T>(): Promise<T> {
        throw new Error("unexpected read");
      },
      async post<T>(path: string, body: Record<string, unknown>, query?: Record<string, string | number | boolean>) {
        posted.push({ path, body, query });
        return {
          ok: true,
          status: "tts-test-ready",
          providerId: "provider.tts.gpt_sovits.local",
          mediaType: "audio/wav",
          audioBase64: "UklGRg==",
          audioBytes: 4,
          voiceProfileId: "akane",
          voiceProfileName: "阿卡娜",
          profileApplied: true,
        } as unknown as T;
      },
    };

    const res = await runProviderTtsTest(
      data,
      { providerId: "provider.tts.gpt_sovits.local", voiceProfileId: "akane", characterPackId: "akane_v1" },
      { sessionId: "desktop", profileUserId: "master", characterPackId: "akane_v1" },
    );
    expect(posted).toEqual([
      {
        path: "/capabilities/providers/provider.tts.gpt_sovits.local/tts-test",
        body: { voiceProfileId: "akane", characterPackId: "akane_v1" },
        query: { user_id: "desktop", real_user_id: "master" },
      },
    ]);
    expect(res.audioBytes).toBe(4);
    expect(res.profileApplied).toBe(true);
    const blob = base64AudioToBlob(res.audioBase64, res.mediaType);
    expect(blob.size).toBe(4);
    expect(blob.type).toBe("audio/wav");
  });

  it("reads, binds, and clears current character voice profile through VoiceBindingPort", async () => {
    const calls: { action: string; payload?: unknown }[] = [];
    let currentVoice: Record<string, string> | null = {
      provider: "provider.tts.gpt_sovits.local",
      profileId: "akane",
      notes: "由桌面设置。",
    };
    const port: VoiceBindingPort = {
      async listPacks() {
        calls.push({ action: "listPacks" });
        return [
          {
            id: "cecilia",
            profile: { name: "塞西莉亚", voice: currentVoice },
          },
        ];
      },
      async assign(request) {
        calls.push({ action: "assign", payload: request });
        currentVoice = {
          provider: request.provider,
          profileId: request.profileId,
          notes: request.notes || "",
        };
        return { id: request.packId, profile: { name: "塞西莉亚", voice: currentVoice } };
      },
      async clear(packId) {
        calls.push({ action: "clear", payload: packId });
        currentVoice = null;
        return { id: packId, profile: { name: "塞西莉亚" } };
      },
    };

    const initial = await readCurrentCharacterVoice(port, "cecilia");
    expect(initial?.provider).toBe("provider.tts.gpt_sovits.local");
    expect(initial?.profileId).toBe("akane");

    const bound = await bindCharacterVoice(port, "cecilia", "provider.tts.irodori.local", "cecilia_irodori_calm");
    expect(bound?.profileId).toBe("cecilia_irodori_calm");
    expect(bound?.provider).toBe("provider.tts.irodori.local");

    const cleared = await clearCharacterVoice(port, "cecilia");
    expect(cleared?.profileId).toBe("");
    expect(calls.map((c) => c.action)).toEqual(["listPacks", "assign", "clear"]);
  });
});
