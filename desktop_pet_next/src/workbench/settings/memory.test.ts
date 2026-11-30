import { describe, expect, it } from "vitest";
import type { SettingsData } from "./data";
import {
  MEMORY_PATHS,
  computeHistoryTrigger,
  createContextProfilesDraft,
  describeBackendRestartFailure,
  describeContextProfilesError,
  isBackendRestartAvailable,
  isContextProfilesDraftDirty,
  readContextProfiles,
  readMemory,
  readMemorySettings,
  resetMemoryContextProfiles,
  saveMemoryContextProfiles,
  saveMemoryGroup,
  saveMemorySwitch,
  validateContextProfilesDraft,
} from "./memory";

/** Shape copied from a live /control-center/memory-settings reply. */
function livePayload() {
  return {
    ok: true,
    status: "available",
    botId: "local-qq-test",
    characterPackId: "reimu",
    processId: 35012,
    settings: [
      { key: "OWNER_PRIVATE_GROUP_MEMORY_MIRROR", current: true, desired: true, pendingRestart: false },
      { key: "OWNER_PRIVATE_SESSION_SHARED", current: true, desired: true, pendingRestart: false },
    ],
    groups: [
      { groupId: "900040004", name: "示例读书群", enabled: false, hasCharacterMemory: true },
      { groupId: "900010001", name: "示例测试交流群", enabled: true, hasCharacterMemory: true },
      { groupId: "900050005", name: "", enabled: false, hasCharacterMemory: false },
    ],
    groupNamesAvailable: true,
    qqAvailable: true,
    privateMemoryReady: true,
    groupMemoryRunning: true,
  };
}

function fakeData() {
  const calls: { method: string; path: string; body?: unknown; query?: unknown }[] = [];
  const data: SettingsData = {
    async get<T>(path: string, query?: Record<string, string | number | boolean>) {
      calls.push({ method: "GET", path, query });
      return livePayload() as unknown as T;
    },
    async read<T>(): Promise<T> {
      throw new Error("unexpected open read");
    },
    async post<T>(path: string, body: Record<string, unknown>) {
      calls.push({ method: "POST", path, body });
      return { ok: true, pendingRestart: false } as unknown as T;
    },
  };
  return { data, calls };
}

describe("memory settings shaping", () => {
  it("reads the live payload into switches, groups and one conclusion", () => {
    const view = readMemory(livePayload());
    expect(view.available).toBe(true);
    expect(view.tone).toBe("ok");
    expect(view.switches.map((item) => item.label)).toEqual(["私聊记忆带进群", "桌宠与私聊共用记忆"]);
    expect(view.groups).toHaveLength(3);
    expect(view.groups.filter((group) => group.enabled).map((group) => group.groupId)).toEqual(["900010001"]);
    expect(view.summary).toContain("私聊记忆正在带进 1 个群");
  });

  it("keeps a nameless group usable instead of dropping it", () => {
    const view = readMemory(livePayload());
    const unnamed = view.groups.find((group) => group.groupId === "900050005");
    expect(unnamed?.label).toBe("群 900050005");
    expect(unnamed?.enabled).toBe(false);
  });

  it("counts groups that hold her memory but never receive private memory", () => {
    const view = readMemory(livePayload());
    expect(view.memoryWithoutMirror).toBe(1);
  });

  it("says so when the QQ gateway is offline instead of claiming healthy", () => {
    const payload = livePayload();
    payload.qqAvailable = false;
    const view = readMemory(payload);
    expect(view.tone).toBe("warn");
    expect(view.summary).toContain("QQ 网关没有连上");
  });

  it("separates a missing private memory from a stopped mirror", () => {
    const noPrivate = { ...livePayload(), privateMemoryReady: false };
    expect(readMemory(noPrivate).summary).toContain("私人记忆没就绪");
    const noMirror = { ...livePayload(), groupMemoryRunning: false };
    expect(readMemory(noMirror).summary).toContain("「私聊记忆带进群」没开");
  });

  it("keeps the private->group direction in the copy, not the reverse", () => {
    const view = readMemory(livePayload());
    const mirror = view.switches.find((item) => item.key === "OWNER_PRIVATE_GROUP_MEMORY_MIRROR");
    expect(mirror?.detail).toContain("私聊里新发生的事");
    expect(mirror?.detail).toContain("写进");
    expect(mirror?.detail).not.toContain("群聊里她的记忆同步进");
  });

  it("flags mirroring as ineffective while its prerequisite switch is off", () => {
    const payload = livePayload();
    payload.settings = [
      { key: "OWNER_PRIVATE_GROUP_MEMORY_MIRROR", current: true, desired: true, pendingRestart: false },
      { key: "OWNER_PRIVATE_SESSION_SHARED", current: false, desired: false, pendingRestart: false },
    ];
    const view = readMemory(payload);
    expect(view.mirrorNeedsShared).toBe(true);

    payload.settings[1].current = true;
    payload.settings[1].desired = true;
    expect(readMemory(payload).mirrorNeedsShared).toBe(false);
  });

  it("reports a read failure instead of an empty healthy page", () => {
    const view = readMemory({ ok: false, reason: "memory_settings_read_failed" });
    expect(view.available).toBe(false);
    expect(view.message).toBe("memory_settings_read_failed");
    expect(readMemory(null).available).toBe(false);
  });
});

describe("memory settings writes", () => {
  it("asks the backend whether a restart is owed", async () => {
    const { data, calls } = fakeData();
    const result = await saveMemorySwitch(data, "OWNER_PRIVATE_SESSION_SHARED", false);
    expect(calls[0]).toMatchObject({
      method: "POST",
      path: "/control-center/settings-catalog/OWNER_PRIVATE_SESSION_SHARED",
      body: { value: false },
    });
    expect(result.pendingRestart).toBe(false);
  });

  it("sends the character pack with a group consent so the backend scopes it", async () => {
    const { data, calls } = fakeData();
    await saveMemoryGroup(data, "900010001", true, { characterPackId: "akane_v1" });
    expect(calls[0]?.path).toBe(MEMORY_PATHS.group("900010001"));
    expect(calls[0]?.body).toEqual({ enabled: true, characterPackId: "akane_v1" });
  });

  it("omits the character pack when the identity has none", async () => {
    const { data, calls } = fakeData();
    await saveMemoryGroup(data, "900010001", false);
    expect(calls[0]?.body).toEqual({ enabled: false });
  });

  it("carries the profile query on the read so the backend scopes correctly", async () => {
    const { data, calls } = fakeData();
    await readMemorySettings(data, {
      profileUserId: "master",
      sessionId: "desktop",
      characterPackId: "akane_v1",
    });
    expect(calls[0]?.query).toEqual({
      user_id: "desktop",
      real_user_id: "master",
      character_pack_id: "akane_v1",
    });
  });
});

describe("backend restart helpers", () => {
  it("recognizes available managed-launcher detect replies", () => {
    expect(isBackendRestartAvailable({ ok: true, status: "available" })).toBe(true);
    expect(isBackendRestartAvailable({ ok: false, status: "failed", reason: "managed_launcher_unavailable" })).toBe(false);
    expect(isBackendRestartAvailable(null)).toBe(false);
  });

  it("maps known restart error codes to clear Chinese explanations", () => {
    expect(describeBackendRestartFailure({ ok: false, reason: "managed_launcher_unavailable" })).toContain("启动入口");
    expect(describeBackendRestartFailure({ ok: false, reason: "backend_restart_wait_timeout" })).toContain("未强制中断");
    expect(describeBackendRestartFailure({ ok: false, reason: "unexpected_code" })).toContain("unexpected_code");
  });
});

function sampleContextProfilesPayload(overrides: Record<string, unknown> = {}) {
  const work = {
    toolCardInputTokenTrigger: 200000,
    historyCompactionRatio: 0.9,
    historyCompactionTokenTrigger: 180000,
    episodicVisibleMax: 10,
    episodicCompactTriggerCount: 15,
    episodicCompactBatchSize: 5,
    semanticVisibleLimit: 3,
  };
  return {
    schemaVersion: 1,
    loadStatus: "ok",
    pendingRestart: false,
    current: {
      work,
      character: { ...work, inheritWork: true },
    },
    desired: {
      work,
      character: { ...work, inheritWork: true },
    },
    defaults: {
      work,
      character: { ...work, inheritWork: true },
    },
    bounds: {
      toolCardInputTokenTrigger: { min: 10000, max: 2000000 },
      historyCompactionRatio: { min: 0.1, max: 0.99 },
      episodicVisibleMax: { min: 1, max: 50 },
      episodicCompactTriggerCount: { min: 2, max: 100 },
      episodicCompactBatchSize: { min: 1, max: 50 },
      semanticVisibleLimit: { min: 1, max: 30 },
    },
    ...overrides,
  };
}

describe("memcore context profiles shaping, validation and writes", () => {
  it("gracefully returns null when an older backend omits contextProfiles", () => {
    const view = readMemory(livePayload());
    expect(view.available).toBe(true);
    expect(view.contextProfiles).toBeNull();
    expect(readContextProfiles(undefined)).toBeNull();
  });

  it("parses contextProfiles from /control-center/memory-settings", () => {
    const payload = {
      ...livePayload(),
      contextProfiles: sampleContextProfilesPayload({ pendingRestart: true, loadStatus: "invalid_config" }),
    };
    const view = readMemory(payload);
    expect(view.contextProfiles?.pendingRestart).toBe(true);
    expect(view.contextProfiles?.loadStatus).toBe("invalid_config");
    expect(view.contextProfiles?.desired.work.toolCardInputTokenTrigger).toBe(200000);
    expect(view.contextProfiles?.desired.character.inheritWork).toBe(true);
    expect(computeHistoryTrigger(100000, 0.85)).toBe(85000);
  });

  it("tracks dirty state accurately and ignores character fields while inheritWork is enabled", () => {
    const profiles = readContextProfiles(sampleContextProfilesPayload())!;
    const draft = createContextProfilesDraft(profiles);
    expect(isContextProfilesDraftDirty(draft, profiles.desired)).toBe(false);

    draft.character.toolCardInputTokenTrigger = 80000;
    expect(isContextProfilesDraftDirty(draft, profiles.desired)).toBe(false);

    draft.character.inheritWork = false;
    expect(isContextProfilesDraftDirty(draft, profiles.desired)).toBe(true);
  });

  it("validates bounds and batch <= trigger before posting", () => {
    const profiles = readContextProfiles(sampleContextProfilesPayload())!;
    const draft = createContextProfilesDraft(profiles);
    expect(validateContextProfilesDraft(draft, profiles.bounds)).toBe("");

    draft.work.episodicCompactBatchSize = 20;
    draft.work.episodicCompactTriggerCount = 15;
    expect(validateContextProfilesDraft(draft, profiles.bounds)).toContain("单次合并条数");

    draft.work.episodicCompactBatchSize = 5;
    draft.character.inheritWork = false;
    draft.character.toolCardInputTokenTrigger = 5000;
    expect(validateContextProfilesDraft(draft, profiles.bounds)).toContain("一级整理触发");

    draft.character.toolCardInputTokenTrigger = 80000;
    draft.character.historyCompactionRatio = 1.2;
    expect(validateContextProfilesDraft(draft, profiles.bounds)).toContain("二级历史压缩比例");
  });

  it("posts character/work payload and reset payload to the dedicated endpoint", async () => {
    const calls: { path: string; body: Record<string, unknown> }[] = [];
    const data: SettingsData = {
      async get<T>(): Promise<T> {
        throw new Error("unexpected get");
      },
      async read<T>(): Promise<T> {
        throw new Error("unexpected read");
      },
      async post<T>(path: string, body: Record<string, unknown>) {
        calls.push({ path, body });
        return {
          ok: true,
          status: "saved",
          pendingRestart: !body.reset,
          contextProfiles: sampleContextProfilesPayload({ pendingRestart: !body.reset }),
        } as unknown as T;
      },
    };

    const profiles = readContextProfiles(sampleContextProfilesPayload())!;
    const draft = createContextProfilesDraft(profiles);
    draft.character.inheritWork = false;
    draft.character.toolCardInputTokenTrigger = 80000;
    draft.character.historyCompactionRatio = 0.8;

    const saved = await saveMemoryContextProfiles(data, draft);
    expect(saved.pendingRestart).toBe(true);
    expect(calls[0]?.path).toBe(MEMORY_PATHS.contextProfiles);
    expect(calls[0]?.body).toMatchObject({
      work: { toolCardInputTokenTrigger: 200000 },
      character: { inheritWork: false, toolCardInputTokenTrigger: 80000, historyCompactionRatio: 0.8 },
    });

    const reset = await resetMemoryContextProfiles(data);
    expect(reset.pendingRestart).toBe(false);
    expect(calls[1]?.body).toEqual({ reset: true });
    expect(describeContextProfilesError({ reason: "invalid_episodic_batch_exceeds_trigger" })).toContain("单次合并条数");
  });
});
