import { effectScope, nextTick, proxyRefs, shallowReactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import HerMemoryView from "./HerMemoryView.vue";
import { clearMemorySnapshots } from "./memory-cache";
import type { WorkbenchMemoryApi } from "./memory-format";

vi.mock("vue", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue")>()),
  useSSRContext: () => ({ modules: new Set() }),
}));

const cleanups: Array<() => void> = [];

const flush = async () => {
  await Promise.resolve();
  await nextTick();
  await Promise.resolve();
  await nextTick();
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function mountMemorySetup(propsInit: Record<string, unknown>) {
  const props = shallowReactive(propsInit);
  const events: unknown[][] = [];
  const scope = effectScope();
  const vm = proxyRefs(
    scope.run(() =>
      (HerMemoryView as unknown as { setup: Function }).setup(props, {
        emit: (...args: unknown[]) => events.push(args),
        expose() {},
      }),
    ) as Record<string, unknown>,
  ) as Record<string, any>;
  const stop = () => scope.stop();
  cleanups.push(stop);
  return { props, events, vm, stop };
}

describe("HerMemoryView performance & caching", () => {
  beforeEach(() => {
    clearMemorySnapshots();
  });

  afterEach(() => {
    cleanups.splice(0).forEach((fn) => fn());
    vi.restoreAllMocks();
  });

  it("fires conversations and cards in parallel, consumes pre-hydrated details, and renders cached snapshots instantly on remount", async () => {
    const convGate = deferred<Record<string, any>>();
    const cardsSpy = vi.fn().mockImplementation((_agent, query) => {
      if (query?.node_type === "semantic") {
        return Promise.resolve({
          ok: true,
          status: "ready",
          coverage: { earliest_date: "2026-10-01", latest_date: "2026-11-22", total_cards: 1 },
          cards: [
            {
              memory_id: "sem-1",
              node_type: "semantic",
              title: "一直记得的书桌美学",
              hint: "轻磨砂",
              period_start_at: "2026-10-01",
              period_end_at: "2026-11-22",
              importance: 0.9,
              detail: {
                memory_id: "sem-1",
                node_type: "semantic",
                title: "一直记得的书桌美学",
                summary: "长期预载摘要，无需二次请求",
                stable_facts: ["保留大面积壁纸"],
                open_loops: ["继续完善书桌体验"],
              },
            },
          ],
          page_complete: true,
          next_cursor: null,
        });
      }
      return Promise.resolve({
        ok: true,
        status: "ready",
        coverage: { earliest_date: "2026-10-01", latest_date: "2026-11-22", total_cards: 1 },
        cards: [
          {
            memory_id: "ep-1",
            node_type: "episodic",
            title: "今晚的窗边记忆",
            hint: "短引语",
            period_start_at: "2026-11-22 20:00",
            period_end_at: "2026-11-22 21:00",
            period_start_ts: 1795348800,
            period_end_ts: 1795352400,
            importance: 0.88,
          },
        ],
        initial_detail: {
          memory_id: "ep-1",
          node_type: "episodic",
          title: "今晚的窗边记忆",
          summary: "首屏随列表直出的完整日记摘要",
          mood_tags: ["warm"],
          key_events: ["秒开完成"],
          core_facts: [],
        },
        page_complete: true,
        next_cursor: null,
      });
    });
    const cardSpy = vi.fn();
    const api: WorkbenchMemoryApi = {
      conversations: vi.fn(() => convGate.promise),
      cards: cardsSpy,
      card: cardSpy,
      sources: vi.fn(),
    };

    const first = mountMemorySetup({ memoryApi: api, characterName: "塞西莉亚" });
    await flush();

    // Conversations is still pending, yet cards has already fired in parallel and rendered!
    expect(cardsSpy).toHaveBeenCalledTimes(1);
    expect(first.vm.activeDetail?.summary).toBe("首屏随列表直出的完整日记摘要");
    expect(cardSpy).not.toHaveBeenCalled();

    convGate.resolve({
      ok: true,
      status: "ready",
      items: [{ conversation: "current", display_name: "主人私聊", current: true }],
    });
    await flush();
    expect(cardsSpy).toHaveBeenCalledTimes(1);

    // Switch to semantic tab: consumes pre-hydrated card.detail with 0 /card calls
    first.vm.switchTab("semantic");
    await flush();
    expect(first.vm.detailCache["sem-1"]?.summary).toBe("长期预载摘要，无需二次请求");
    expect(cardSpy).not.toHaveBeenCalled();

    first.stop();

    // Re-mount while new network calls stay pending: cached snapshot renders immediately without loading state!
    const pendingConv = deferred<Record<string, any>>();
    const pendingCards = deferred<Record<string, any>>();
    const slowApi: WorkbenchMemoryApi = {
      conversations: vi.fn(() => pendingConv.promise),
      cards: vi.fn(() => pendingCards.promise),
      card: cardSpy,
      sources: vi.fn(),
    };
    const remounted = mountMemorySetup({ memoryApi: slowApi, characterName: "塞西莉亚" });
    await flush();
    expect(remounted.vm.cardsLoading).toBe(false);
    expect(remounted.vm.activeDetail?.summary).toBe("首屏随列表直出的完整日记摘要");
    remounted.stop();
  });

  it("filters cards by real mood tags and emits chatAboutMemory without auto-sending", async () => {
    const api: WorkbenchMemoryApi = {
      conversations: vi.fn().mockResolvedValue({
        ok: true,
        status: "ready",
        items: [{ conversation: "current", display_name: "主人私聊", current: true }],
      }),
      cards: vi.fn().mockResolvedValue({
        ok: true,
        status: "ready",
        coverage: { earliest_date: "2026-11-20", latest_date: "2026-11-22", total_cards: 2 },
        cards: [
          {
            memory_id: "ep-warm",
            node_type: "episodic",
            title: "窗边夜话",
            period_start_at: "2026-11-22 21:00",
            mood_tags: ["warm"],
          },
          {
            memory_id: "ep-happy",
            node_type: "episodic",
            title: "午后小确幸",
            period_start_at: "2026-11-21 15:00",
            mood_tags: ["happy"],
          },
        ],
        initial_detail: {
          memory_id: "ep-warm",
          node_type: "episodic",
          title: "窗边夜话",
          mood_tags: ["warm"],
          summary: "聊了很久",
        },
        page_complete: true,
        next_cursor: null,
      }),
      card: vi.fn().mockResolvedValue({
        ok: true,
        status: "ready",
        card: {
          memory_id: "ep-happy",
          node_type: "episodic",
          title: "午后小确幸",
          mood_tags: ["happy"],
          summary: "很开心",
        },
      }),
      sources: vi.fn(),
    };

    const mounted = mountMemorySetup({ memoryApi: api, characterName: "塞西莉亚" });
    await flush();

    expect(mounted.vm.moodOptions.map((m: any) => m.label)).toEqual(["欢喜", "暖意"]);
    mounted.vm.toggleMood("欢喜");
    await flush();
    expect(mounted.vm.filteredCards.map((c: any) => c.memory_id)).toEqual(["ep-happy"]);
    expect(mounted.vm.activeCardSummary?.memory_id).toBe("ep-happy");

    mounted.vm.chatAboutCard(mounted.vm.activeCardSummary, mounted.vm.activeDetail);
    const recallEvent = mounted.events.find(([name]) => name === "chatAboutMemory");
    expect(recallEvent).toBeTruthy();
    expect((recallEvent?.[1] as any)?.memory).toMatchObject({
      memory_id: "ep-happy",
      conversation: "current",
      title: "午后小确幸",
      node_type: "episodic",
    });
    expect((recallEvent?.[1] as any)?.targetScope).toBe("character");
    mounted.stop();
  });
});
