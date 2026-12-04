import { describe, expect, it } from "vitest";
import { maskAccount, readMessages, readSelfCheck } from "./messages";

const live = () => ({
  status: "ok",
  data: {
    enabled: true,
    onebot_http_url: "http://127.0.0.1:3003",
    master_qq: "900060006",
    bot_qq: "900070007",
    group_plaintext_enabled: false,
    event_max_age_seconds: 300,
    allow_stale_events: false,
    character_pack_id: "reimu",
    default_character_pack_id: "reimu",
    active_character_override_count: 7,
    active_outfit_override_count: 0,
    active_chat_model_override_count: 2,
    disabled_group_vision_count: 0,
    group_attention_mode_override_count: 2,
    private_memory_receiver_count: 3,
    active_reply_mode_override_count: 4,
    state_persistence_enabled: true,
    state_error: "",
    reply_mode: "text",
    default_reply_mode: "text",
  },
});

describe("maskAccount", () => {
  it("keeps enough digits to recognise an account", () => {
    expect(maskAccount("900060006")).toBe("900****06");
  });

  it("masks short or empty input without leaking length twice", () => {
    expect(maskAccount("123")).toBe("***");
    expect(maskAccount("")).toBe("");
  });
});

describe("readMessages", () => {
  it("describes a live channel from the real payload", () => {
    const view = readMessages(live());
    expect(view.available).toBe(true);
    expect(view.tone).toBe("neutral");
    expect(view.summary).toContain("在线状态请看通道自检");
    expect(view.channel).toMatchObject({
      enabled: true,
      botAccount: "900070007",
      replyMode: "text",
      statePersistence: true,
      characterPackId: "reimu",
    });
  });

  it("keeps the master account raw in the view; masking is the page's job", () => {
    expect(readMessages(live()).channel?.masterAccount).toBe("900060006");
  });

  it("lists only overrides that actually exist", () => {
    const labels = readMessages(live()).overrides.map((item) => `${item.label}=${item.value}`);
    expect(labels).toEqual([
      "单独改过角色包的群=7",
      "单独改过模型的会话=2",
      "单独改过回复方式的会话=4",
      "单独改过唤醒方式的群=2",
      "接收私聊记忆的群=3",
    ]);
  });

  it("says the channel is off instead of reporting a healthy connection", () => {
    const value = live();
    value.data.enabled = false;
    const view = readMessages(value);
    expect(view.tone).toBe("warn");
    expect(view.summary).toBe("QQ 通道关着。");
    expect(view.notes.join("")).toContain("群和私聊都不会有反应");
  });

  it("separates an enabled channel with no address from a working one", () => {
    const value = live();
    value.data.onebot_http_url = "";
    const view = readMessages(value);
    expect(view.tone).toBe("err");
    expect(view.summary).toBe("通道开着，但没填 OneBot 地址。");
  });

  it("surfaces a persistence error as a warning", () => {
    const value = live();
    value.data.state_error = "disk full";
    const view = readMessages(value);
    expect(view.tone).toBe("warn");
    expect(view.notes.join("")).toContain("disk full");
  });

  it("reports a missing payload instead of inventing a channel", () => {
    const view = readMessages({ status: "ok" });
    expect(view.available).toBe(false);
    expect(view.channel).toBeNull();
  });
});

describe("readSelfCheck", () => {
  const payload = () => ({
    status: "ok",
    data: {
      ok: true,
      status: "connected",
      bot_qq: "900070007",
      nickname: "塞西莉亚",
      wake_word_mode: "disabled",
      checks: { bridge_enabled: true, url_reachable: true, login_info: true, account_online: true, send_test: "not_tested" },
    },
  });

  it("marks the send test as untested rather than failed", () => {
    const outcome = readSelfCheck(payload())!;
    const send = outcome.checks.find((item) => item.label === "发送测试");
    expect(send).toEqual({ label: "发送测试", ok: null, detail: "没测发送" });
    expect(outcome.checks.filter((item) => item.ok === true)).toHaveLength(4);
    expect(outcome.nickname).toBe("塞西莉亚");
  });

  it("reports a failing check as failed", () => {
    const value = payload();
    value.data.checks.account_online = false;
    const outcome = readSelfCheck(value)!;
    expect(outcome.checks.find((item) => item.label === "账号在线")).toEqual({
      label: "账号在线",
      ok: false,
      detail: "未通过",
    });
  });

  it("returns null when the probe produced nothing", () => {
    expect(readSelfCheck(null)).toBeNull();
  });

  it('never passes a different logged-in QQ as the configured bot', () => {
    expect(readSelfCheck(payload(), '900070008')).toMatchObject({ok: false, reason: expect.stringContaining('账号与当前配置')});
    expect(readSelfCheck(payload(), '900070007')?.ok).toBe(true);
  });
});
