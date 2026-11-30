import { describe, expect, it } from "vitest";
import type { SettingsData } from "./data";
import {
  RHYTHM_PATHS,
  clearExecutionRhythmEvents,
  cloneRhythmConfig,
  describeRhythmReason,
  describeTriggerOrigin,
  parseExecutionRhythm,
  readExecutionRhythm,
  restoreExecutionRhythmDefaults,
  rhythmConfigDiffers,
  saveExecutionRhythm,
} from "./rhythm";

function liveSnapshot() {
  return {
    ok: true,
    status: "available",
    revision: "rev_abc123",
    defaultRevision: "rev_def000",
    config: {
      enabled: true,
      rules: [
        {
          id: "context_pressure",
          title: "逼近工作压缩水位",
          description: "接近压缩线时提醒收拢结论。",
          enabled: true,
          injectionMode: "append_event",
          thresholdPct: 85,
          hysteresisPct: 70,
          cooldownRounds: 0,
          maxTriggersPerTurn: 0,
          scopes: ["parent_chat", "human_working_session", "delegated_by_agent"],
          suppressIfActiveGoal: false,
          suppressIfRunningSubagent: false,
          promptTemplate: "当前 {pressure_pct}%",
          placeholders: ["pressure_pct", "current_tokens"],
        },
        {
          id: "subagent_guidance",
          title: "可拆分任务建议子代理",
          description: "独立分支建议子代理。",
          enabled: true,
          injectionMode: "append_event",
          streakThreshold: 8,
          cooldownRounds: 6,
          maxTriggersPerTurn: 2,
          scopes: ["parent_chat", "human_working_session"],
          suppressIfActiveGoal: false,
          suppressIfRunningSubagent: true,
          promptTemplate: "已推进 {tool_rounds} 轮",
          placeholders: ["tool_rounds"],
        },
      ],
    },
    defaults: {
      enabled: true,
      rules: [],
    },
    recentEvents: [
      {
        timestamp: 1700000100,
        sessionId: "master",
        triggerOrigin: "human_working_session",
        ruleId: "subagent_guidance",
        ruleTitle: "可拆分任务建议子代理",
        outcome: "suppressed",
        reason: "running_subagent_present",
        injectionMode: "append_event",
        deliveryChannel: "none",
        detail: { toolRounds: 8 },
      },
    ],
    runtimeInfo: {
      botId: "local-qq-test",
      processId: 46152,
      toolRoundHardLimit: 0,
      toolCardInputTokenTrigger: 200000,
      historyInputTokenTrigger: 180000,
    },
  };
}

describe("execution rhythm settings shaping and transport", () => {
  it("parses snapshot, runtime info and human labels", () => {
    const view = parseExecutionRhythm(liveSnapshot());
    expect(view.available).toBe(true);
    expect(view.revision).toBe("rev_abc123");
    expect(view.config?.rules).toHaveLength(2);
    expect(view.config?.rules[0].maxTriggersPerTurn).toBe(0);
    expect(view.config?.rules[1].maxTriggersPerTurn).toBe(2);
    expect(view.runtimeInfo?.toolRoundHardLimit).toBe(0);
    expect(view.runtimeInfo?.toolCardInputTokenTrigger).toBe(200000);
    expect(view.runtimeInfo?.historyInputTokenTrigger).toBe(180000);
    expect(view.recentEvents).toHaveLength(1);
    expect(describeTriggerOrigin(view.recentEvents[0].triggerOrigin)).toBe("人工工作会话");
    expect(describeRhythmReason(view.recentEvents[0].reason)).toBe("已有运行中子代理，跳过");
  });

  it("does not invent thresholds when the runtime omits its two-stage contract", () => {
    const source = liveSnapshot();
    const view = parseExecutionRhythm({ ...source, runtimeInfo: { botId: "fixture" } });
    expect(view.available).toBe(true);
    expect(view.runtimeInfo?.toolCardInputTokenTrigger).toBe(0);
    expect(view.runtimeInfo?.historyInputTokenTrigger).toBe(0);
    expect(view.runtimeInfo?.characterToolCardInputTokenTrigger).toBeUndefined();
    expect(view.runtimeInfo?.characterInheritWork).toBeUndefined();
  });

  it("parses independent character trigger thresholds when present", () => {
    const source = liveSnapshot();
    const view = parseExecutionRhythm({
      ...source,
      runtimeInfo: {
        ...source.runtimeInfo,
        characterToolCardInputTokenTrigger: 80000,
        characterHistoryInputTokenTrigger: 64000,
        characterInheritWork: false,
      },
    });
    expect(view.runtimeInfo?.characterInheritWork).toBe(false);
    expect(view.runtimeInfo?.characterToolCardInputTokenTrigger).toBe(80000);
    expect(view.runtimeInfo?.characterHistoryInputTokenTrigger).toBe(64000);
  });

  it("clones and compares config drafts cleanly", () => {
    const view = parseExecutionRhythm(liveSnapshot());
    const draft = cloneRhythmConfig(view.config!);
    expect(rhythmConfigDiffers(view.config, draft)).toBe(false);
    draft.rules[0].thresholdPct = 90;
    expect(rhythmConfigDiffers(view.config, draft)).toBe(true);
  });

  it("reads, saves, handles CAS conflicts, restores defaults and clears logs", async () => {
    const calls: { method: string; path: string; body?: unknown }[] = [];
    const data: SettingsData = {
      async get<T>(path: string) {
        calls.push({ method: "GET", path });
        return liveSnapshot() as unknown as T;
      },
      async read<T>(): Promise<T> {
        throw new Error("unexpected read");
      },
      async post<T>(path: string, body: Record<string, unknown>) {
        calls.push({ method: "POST", path, body });
        if (body.action === "save" && body.revision === "stale") {
          return {
            ...liveSnapshot(),
            ok: false,
            status: "conflict",
            reason: "execution_rhythm_revision_conflict",
          } as unknown as T;
        }
        return {
          ...liveSnapshot(),
          revision: "rev_next",
          recentEvents: body.action === "clear_events" ? [] : liveSnapshot().recentEvents,
        } as unknown as T;
      },
    };

    const view = await readExecutionRhythm(data);
    expect(calls[0]).toEqual({ method: "GET", path: RHYTHM_PATHS.read });

    const saved = await saveExecutionRhythm(data, view.config!, view.revision);
    expect(saved.ok).toBe(true);
    expect(saved.view.revision).toBe("rev_next");

    const conflict = await saveExecutionRhythm(data, view.config!, "stale");
    expect(conflict.ok).toBe(false);
    expect(conflict.conflict).toBe(true);
    expect(conflict.view.available).toBe(true);

    const restored = await restoreExecutionRhythmDefaults(data, "rev_next", "context_pressure");
    expect(restored.ok).toBe(true);
    expect(calls.at(-1)?.body).toEqual({
      action: "restore_defaults",
      revision: "rev_next",
      ruleId: "context_pressure",
    });

    const cleared = await clearExecutionRhythmEvents(data);
    expect(cleared.ok).toBe(true);
    expect(cleared.view.recentEvents).toEqual([]);
  });

  it("handles thrown execution_rhythm_revision_conflict from SettingsData by refreshing", async () => {
    const data: SettingsData = {
      async get<T>() {
        return { ...liveSnapshot(), revision: "rev_fresh" } as unknown as T;
      },
      async read<T>(): Promise<T> {
        throw new Error("unexpected read");
      },
      async post() {
        throw new Error("execution_rhythm_revision_conflict");
      },
    };
    const view = parseExecutionRhythm(liveSnapshot());
    const conflict = await saveExecutionRhythm(data, view.config!, "rev_old");
    expect(conflict.ok).toBe(false);
    expect(conflict.conflict).toBe(true);
    expect(conflict.view.available).toBe(true);
    expect(conflict.view.revision).toBe("rev_fresh");
  });
});
