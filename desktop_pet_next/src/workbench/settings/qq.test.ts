import { describe, expect, it } from "vitest";
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";
import MessagesPage from "./pages/MessagesPage.vue";
import type { SettingsData } from "./data";
import {
  QQ_SETUP_ACTIONS,
  describeQqFailure,
  qqActionNotice,
  qqLoginEnabled,
  qqSetupHeadline,
  qqSetupSteps,
  qqSetupTone,
  readQqNative,
  readQqSetup,
  type QqNativeState,
  type QqSetupPort,
} from "./qq";

/**
 * The shape the Rust command returns, filled with obviously synthetic values:
 * the real account, folder and ports are read at runtime from the launch
 * environment, the saved selection and the bound backend. Nothing here is a
 * default that production falls back to.
 */
const detected = () => ({
  ok: true,
  status: "available",
  installed: true,
  webuiReady: true,
  configured: true,
  botQq: "12345678",
  directory: "C:\\NapCat\\shell-fixture",
  launched: false,
  recentLaunch: false,
  backendPort: 12001,
  onebotPort: 3003,
});

const state = (patch: Partial<QqNativeState> = {}): QqNativeState => ({
  ok: true,
  status: "available",
  installed: true,
  configured: true,
  webuiReady: true,
  reason: "",
  botAccount: "12345678",
  directory: "C:\\NapCat\\shell-fixture",
  launched: false,
  recentLaunch: false,
  backendPort: 12001,
  onebotPort: 3003,
  ...patch,
});

describe("readQqNative", () => {
  it("reads the real payload and keeps the bot account visible", () => {
    expect(readQqNative(detected())).toMatchObject({
      ok: true,
      installed: true,
      webuiReady: true,
      configured: true,
      botAccount: "12345678",
      backendPort: 12001,
      onebotPort: 3003,
    });
  });

  it("drops the login URL and tokens but keeps the folder the owner picked", () => {
    const native = readQqNative({
      ...detected(),
      loginUrl: "http://127.0.0.1:6099/webui/?token=secret",
      token: "secret",
      directory: "C:/NapCat/shell-fixture",
    });
    expect(Object.keys(native).sort()).toEqual([
      "backendPort",
      "botAccount",
      "configured",
      "directory",
      "installed",
      "launched",
      "ok",
      "onebotPort",
      "reason",
      "recentLaunch",
      "status",
      "webuiReady",
    ]);
    expect(native.directory).toBe("C:/NapCat/shell-fixture");
    expect(JSON.stringify(native)).not.toContain("secret");
  });

  it("keeps a failure with its reason instead of inventing installed state", () => {
    const native = readQqNative({ ok: false, status: "unavailable", reason: "napcat_not_found" });
    expect(native).toMatchObject({ ok: false, installed: false, webuiReady: false, reason: "napcat_not_found" });
    expect(qqSetupHeadline(native)).toBe(`检查没完成：${describeQqFailure("napcat_not_found")}`);
  });

  it("treats a cancelled picker as a real answer, not a failure of the install", () => {
    const native = readQqNative({ ok: false, status: "cancelled", reason: "picker_cancelled" });
    expect(native.status).toBe("cancelled");
    expect(qqActionNotice(QQ_SETUP_ACTIONS.select, native)).toBe("已取消目录选择。");
  });

  it("rejects a non-numeric bot account and out-of-range ports", () => {
    const native = readQqNative({ ...detected(), botQq: "not-a-number", backendPort: 70000, onebotPort: -1 });
    expect(native.botAccount).toBe("");
    expect(native.backendPort).toBeNull();
    expect(native.onebotPort).toBeNull();
  });

  it("does not read a missing record as success", () => {
    const native = readQqNative(null);
    expect(native.ok).toBe(false);
    expect(native.reason).toBe("local_qq_unreadable");
  });
});

describe("qqSetupSteps", () => {
  it("names the three things this flow can know", () => {
    const steps = qqSetupSteps(state());
    expect(steps.map((step) => step.label)).toEqual(["安装位置", "扫码登录页", "Akane 连接配置"]);
    expect(steps.every((step) => step.ok)).toBe(true);
  });

  it("shows the folder in use so the owner can tell which install it is", () => {
    expect(qqSetupSteps(state())[0].note).toBe("C:\\NapCat\\shell-fixture");
  });

  it("turns a stopped shell into one click instead of a dead end", () => {
    const stopped = state({ webuiReady: false });
    expect(qqSetupSteps(stopped)[1]).toMatchObject({
      ok: false,
      note: "还没起来，点「扫码登录」会拉起它的命令行窗口",
    });
    expect(qqSetupHeadline(stopped)).toBe("NapCat 已装好，点「扫码登录」会拉起它的命令行窗口。");
    expect(qqLoginEnabled(stopped)).toBe(true);
  });

  it("keeps the login button closed until an installation is confirmed", () => {
    expect(qqLoginEnabled(null)).toBe(false);
    expect(qqLoginEnabled(state({ installed: false }))).toBe(false);
  });
});

describe("qqSetupTone", () => {
  it("is only green when the login page is actually reachable", () => {
    expect(qqSetupTone(state())).toBe("ok");
    expect(qqSetupTone(state({ webuiReady: false }))).toBe("warn");
    expect(qqSetupTone(state({ installed: false }))).toBe("err");
    expect(qqSetupTone(null)).toBe("neutral");
  });
});

describe("qqActionNotice", () => {
  it("never turns starting a process into a login claim", () => {
    const notice = qqActionNotice(QQ_SETUP_ACTIONS.start, state({ webuiReady: false, launched: true }));
    expect(notice).toContain("命令行窗口里扫码");
    expect(notice).not.toContain("登录成功");
  });

  it("treats the launched console as the login entry, WebUI or not", () => {
    const consoleOnly = qqActionNotice(
      QQ_SETUP_ACTIONS.openLogin,
      state({ webuiReady: false, launched: true }),
    );
    expect(consoleOnly).toContain("扫那个窗口里的二维码");
    expect(consoleOnly).not.toContain("登录成功");
    const both = qqActionNotice(QQ_SETUP_ACTIONS.openLogin, state({ webuiReady: true, launched: true }));
    expect(both).toContain("也把登录页交给了浏览器");
  });

  it("does not boot QQ twice when the button is pressed again", () => {
    const notice = qqActionNotice(
      QQ_SETUP_ACTIONS.openLogin,
      state({ webuiReady: false, recentLaunch: true }),
    );
    expect(notice).toContain("没有重复启动");
  });

  it("says the first login has to happen before the connection config exists", () => {
    const notice = qqActionNotice(QQ_SETUP_ACTIONS.start, state({ configured: false, webuiReady: false }));
    expect(notice).toBe("首次登录还没完成：先扫码登录这个账号，退出 NapCat 后再点配置并启动。");
  });

  it("keeps opening the page separate from logging in", () => {
    expect(qqActionNotice(QQ_SETUP_ACTIONS.openLogin, state())).toContain("不等于登录成功");
  });

  it("surfaces the failure reason instead of a generic success line", () => {
    const notice = qqActionNotice(
      QQ_SETUP_ACTIONS.start,
      state({ ok: false, status: "unavailable", reason: "napcat_onebot_port_in_use" }),
    );
    expect(notice).toBe(describeQqFailure("napcat_onebot_port_in_use"));
  });

  it("does not repeat the headline after a plain re-check", () => {
    expect(qqActionNotice(QQ_SETUP_ACTIONS.detect, state({ webuiReady: false }))).toBe("");
  });
});

describe("describeQqFailure", () => {
  it("translates known reason codes", () => {
    expect(describeQqFailure("local_qq_busy")).toBe("另一项 QQ 接入操作还在进行，等它结束再试。");
    expect(describeQqFailure("local_qq_launch_profile_missing")).toContain("本地 QQ 启动入口");
  });

  it("keeps an unknown code visible as a code and passes a sentence through", () => {
    expect(describeQqFailure("some_new_code")).toBe(
      "操作没有完成（some_new_code），先看上面检测到的状态再试。",
    );
    expect(describeQqFailure("还没连上本机实例，扫码登录暂时不可用。")).toBe(
      "还没连上本机实例，扫码登录暂时不可用。",
    );
    expect(describeQqFailure("")).toBe("操作没有完成，先看上面检测到的状态再试。");
  });
});

describe("readQqSetup", () => {
  it("reads through the detect action, the only read path there is", async () => {
    const calls: string[] = [];
    const port: QqSetupPort = {
      async run(action) {
        calls.push(action);
        return detected();
      },
    };
    const native = await readQqSetup(port);
    expect(calls).toEqual(["detect"]);
    expect(native.webuiReady).toBe(true);
  });
});

/** The page's own data channel is irrelevant here; it never resolves under SSR. */
const stubData = {
  get: async () => ({}),
  post: async () => ({}),
  read: async () => ({}),
} as unknown as SettingsData;

describe("消息页的扫码登录块", () => {
  it("shows the four real actions and never claims a login already happened", async () => {
    const html = await renderToString(
      createSSRApp(MessagesPage, {
        data: stubData,
        connected: true,
        qqPort: { run: async () => detected() },
      }),
    );
    expect(html).toContain("QQ 扫码登录");
    for (const label of ["重新检查", "选择 NapCat 目录", "只配置并启动", "扫码登录"]) {
      expect(html).toContain(label);
    }
    expect(html).toContain("还没检查本机 NapCat。");
    expect(html).toContain("拉起脚本和打开登录页都不等于登录成功");
    expect(html).toContain("像双击一样拉起这份 NapCat 的 launcher");
    expect(html).not.toContain("这台 QQ 真的连上了");
  });

  it("keeps the login button closed before an installation is confirmed", async () => {
    const html = await renderToString(
      createSSRApp(MessagesPage, {
        data: stubData,
        connected: true,
        qqPort: { run: async () => detected() },
      }),
    );
    expect(html).toMatch(/<button[^>]*disabled[^>]*>\s*扫码登录/);
  });

  it("says it has no native channel instead of drawing dead buttons", async () => {
    const html = await renderToString(
      createSSRApp(MessagesPage, { data: stubData, connected: true }),
    );
    expect(html).not.toContain("QQ 扫码登录");
    expect(html).not.toContain("只配置并启动");
    expect(html).toContain("没有本机 QQ 接入通道");
  });
});
