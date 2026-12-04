import { describe, expect, it, vi } from "vitest";
import { extractRoleTurnContext } from "./role-turn-context";
import { createLiveState } from "./live-state";
import type { HostState, WorkbenchHost } from "../transport/api";

const BASE_CONTEXT: HostState = {
  backendUrl: "http://127.0.0.1:12001",
  instanceId: "local-qq-test",
  boundBotId: "local-qq-test",
  profileUserId: "master",
  sessionId: "sess_1",
  characterPackId: "cecilia",
};

describe("extractRoleTurnContext", () => {
  it("projects voiceEnabled, currentVisual, and desktopActivity when identity matches", () => {
    const result = extractRoleTurnContext(
      {
        state: {
          boundBotId: "local-qq-test",
          profileUserId: "master",
          sessionId: "sess_1",
          characterPackId: "cecilia",
          voiceEnabled: true,
        },
        currentVisual: {
          character_pack_id: "cecilia",
          emotion: "happy",
          character: { character_pack_id: "cecilia", outfit: "default" },
        },
        desktopActivity: {
          music: { title: "奏", artist: "雨宫天", playing: true },
        },
      },
      BASE_CONTEXT,
    );

    expect(result).toEqual({
      voice_output_enabled: true,
      current_visual: {
        character_pack_id: "cecilia",
        emotion: "happy",
        character: { character_pack_id: "cecilia", outfit: "default" },
      },
      desktop_activity: {
        music: { title: "奏", artist: "雨宫天", playing: true },
      },
    });
  });

  it("drops stale snapshots when character pack or session does not match", () => {
    expect(
      extractRoleTurnContext(
        {
          state: {
            profileUserId: "master",
            sessionId: "sess_1",
            characterPackId: "akane",
            voiceEnabled: true,
          },
          currentVisual: { character_pack_id: "akane", emotion: "happy" },
        },
        BASE_CONTEXT,
      ),
    ).toEqual({});

    expect(
      extractRoleTurnContext(
        {
          state: {
            profileUserId: "master",
            sessionId: "sess_other",
            characterPackId: "cecilia",
            voiceEnabled: true,
          },
        },
        BASE_CONTEXT,
      ),
    ).toEqual({});
  });

  it("keeps voice_output_enabled=false explicit and skips empty objects", () => {
    expect(
      extractRoleTurnContext(
        {
          state: {
            profileUserId: "master",
            sessionId: "sess_1",
            characterPackId: "cecilia",
            voiceEnabled: false,
          },
          currentVisual: {},
          desktopActivity: {},
        },
        BASE_CONTEXT,
      ),
    ).toEqual({ voice_output_enabled: false });
  });
});

describe("createLiveState role turn context forwarding", () => {
  it("attaches live pet voice/visual/activity only on role turns and excludes working agents", async () => {
    const snapshotListeners: Array<(snapshot: Record<string, unknown>) => void> = [];
    const unlisten = vi.fn();
    const sentBodies: Array<{ url: string; body: Record<string, unknown> }> = [];
    const commands: string[] = [];

    const host: WorkbenchHost = {
      load: async () => BASE_CONTEXT,
      fetch: async (input, init) => {
        const url = String(input);
        if (url.includes("/workbench/sessions")) {
          return new Response(
            JSON.stringify({
              ok: true,
              character: { name: "塞西莉亚", status: "idle" },
              sessions: [{ agent_id: "subagent_1", name: "gemini", status: "idle" }],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/workbench/messages")) {
          sentBodies.push({ url, body: JSON.parse(String(init?.body || "{}")) });
          return new Response(JSON.stringify({ ok: true, run_id: "run_1", status: "queued" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/workbench/events")) {
          return new Response(
            JSON.stringify({ ok: true, events: [], cursor: 0, has_more: false, previous_cursor: null }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/workbench/state")) {
          return new Response(JSON.stringify({ ok: true, status: "idle" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      },
      settings: async () => ({}),
      choose: async () => ({ items: [] }),
      file: async () => { throw Error('unexpected file action'); },
      listenDeskSnapshot: async (cb) => {
        snapshotListeners.push(cb);
        return unlisten;
      },
      sendPetCommand: async (command) => {
        commands.push(command);
        return { command, ok: true, status: "completed", reason: "" };
      },
    };

    const live = createLiveState(host);
    await live.connect();
    expect(commands).toContain("requestSnapshot");

    for (const listener of snapshotListeners) {
      listener({
        state: {
          boundBotId: "local-qq-test",
          profileUserId: "master",
          sessionId: "sess_1",
          characterPackId: "cecilia",
          voiceEnabled: true,
        },
        currentVisual: { character_pack_id: "cecilia", emotion: "shy" },
        desktopActivity: { music: { title: "櫻ノ詩", playing: true } },
      });
    }

    // Character session forwards pet voice/visual/activity context.
    live.selectedId.value = "character";
    await live.send("在听歌吗？");

    // Working agent session stays isolated from pet visual/voice state.
    live.selectedId.value = "subagent_1";
    await live.send("帮我查一下代码");

    expect(sentBodies).toHaveLength(2);
    expect(sentBodies[0].body.agent_id).toBe("");
    expect(sentBodies[0].body.voice_output_enabled).toBe(true);
    expect(sentBodies[0].body.current_visual).toEqual({ character_pack_id: "cecilia", emotion: "shy" });
    expect(sentBodies[0].body.desktop_activity).toEqual({ music: { title: "櫻ノ詩", playing: true } });

    expect(sentBodies[1].body.agent_id).toBe("subagent_1");
    expect(sentBodies[1].body.voice_output_enabled).toBeUndefined();
    expect(sentBodies[1].body.current_visual).toBeUndefined();
    expect(sentBodies[1].body.desktop_activity).toBeUndefined();

    live.dispose();
    expect(unlisten).toHaveBeenCalledTimes(1);
  });
});
