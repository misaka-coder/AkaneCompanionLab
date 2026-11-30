import { describe, expect, it } from "vitest";
import { readSystemHealth } from "./system";

/** Trimmed real payload: only the fields the page reads are kept. */
function healthySnapshot() {
  return {
    ok: true,
    status: "available",
    generatedAt: "2026-11-11T00:24:15.696028+08:00",
    runtime: {
      health: {
        status: "ok",
        pid: 35012,
        python: "C:/secret/path/python.exe",
        yt_dlp: true,
        contracts: { desktop_pet: { version: "desktop_pet.v0.1", streaming_tts: true } },
      },
      diagnostics: {
        status: "ok",
        capabilities: {
          declared: ["screen_vision", "tts", "asr"],
          effective_modules: ["base", "execution"],
        },
        resources: { character_pack_id: "akane_v1", emotion_count: 19 },
      },
      workspace: { ok: true, counts: { files: 0, outputs: 0 } },
      resourceManifest: { schema_version: 2, defaults: { outfit: "default" } },
      metrics: "# TYPE akane_runtime gauge\nakane_llm_cache_hit_calls 36\n",
      executionPolicy: { ok: true, status: "available" },
      resourcePolicy: { ok: true, status: "available" },
    },
  };
}

describe("readSystemHealth", () => {
  it("reports a healthy backend as 运行正常 and lists every reachable service", () => {
    const view = readSystemHealth(healthySnapshot());
    expect(view.available).toBe(true);
    expect(view.tone).toBe("ok");
    expect(view.label).toBe("运行正常");
    expect(view.failing).toEqual([]);
    expect(view.issues).toEqual([]);
    expect(view.services.map((service) => service.id)).toEqual([
      "health",
      "diagnostics",
      "workspace",
      "manifest",
      "execution",
      "resources",
      "metrics",
    ]);
    expect(view.services.every((service) => service.ready)).toBe(true);
  });

  it("keeps technical detail to real values and never leaks the python path", () => {
    const view = readSystemHealth(healthySnapshot());
    const labels = view.details.map((row) => row.label);
    expect(labels).toEqual(["进程号", "契约版本", "角色包", "可用表情", "默认服装", "视频下载", "已声明能力"]);
    const serialized = JSON.stringify(view.details);
    expect(serialized).not.toContain("secret");
    expect(view.details.find((row) => row.label === "进程号")?.value).toBe("35012");
    expect(view.details.find((row) => row.label === "可用表情")?.value).toBe("19");
  });

  it("drops a detail row instead of printing an empty value", () => {
    const payload = healthySnapshot();
    payload.runtime.health.yt_dlp = undefined as never;
    const view = readSystemHealth(payload);
    expect(view.details.some((row) => row.label === "视频下载")).toBe(false);
  });

  it("downgrades to 需要留意 when a required service is not ready", () => {
    const payload = healthySnapshot();
    payload.runtime.diagnostics.status = "degraded";
    const view = readSystemHealth(payload);
    expect(view.tone).toBe("warn");
    expect(view.label).toBe("需要留意");
    expect(view.failing.map((service) => service.id)).toEqual(["diagnostics"]);
    expect(view.issues[0]?.title).toBe("诊断接口没有就绪");
    expect(view.issues[0]?.detail).toBe("degraded");
  });

  it("marks 连接异常 only when the core service itself is down", () => {
    const payload = healthySnapshot();
    payload.runtime.health.status = "error";
    (payload.runtime.health as Record<string, unknown>).ok = false;
    const view = readSystemHealth(payload);
    expect(view.tone).toBe("err");
    expect(view.label).toBe("连接异常");
    expect(view.issues[0]?.tone).toBe("err");
  });

  it("does not fail the page for an optional service being unavailable", () => {
    const payload = healthySnapshot();
    payload.runtime.metrics = "";
    const view = readSystemHealth(payload);
    expect(view.failing).toEqual([]);
    expect(view.tone).toBe("warn");
    expect(view.issues[0]?.detail).toContain("可选");
  });

  it("returns an honest unavailable state for an unusable payload", () => {
    const view = readSystemHealth({ ok: false, reason: "admin_auth_required" });
    expect(view.available).toBe(false);
    expect(view.reason).toBe("admin_auth_required");
    expect(view.services).toEqual([]);
    expect(view.label).toBe("连接异常");
  });

  it("treats a snapshot without a runtime block as unavailable instead of empty success", () => {
    const view = readSystemHealth({ ok: true, status: "available" });
    expect(view.available).toBe(false);
    expect(view.issues[0]?.title).toBe("读不到运行状态");
  });
});
