import { afterEach, describe, expect, it, vi } from "vitest";
import { createWorkbenchApi, type HostState, type WorkbenchHost } from "./api";

const state: HostState = { backendUrl: "http://fixture", instanceId: "host", boundBotId: "bot", profileUserId: "owner", sessionId: "desktop", characterPackId: "cecilia" };
const bytes = new Uint8Array([1, 2, 3, 4]);
const metadata = { size: bytes.length, mime_type: "image/png" };
async function response(body = bytes, mime = metadata.mime_type) {
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", body))].map(x => x.toString(16).padStart(2, "0")).join("");
  return new Response(body, { headers: { "Content-Type": mime, "X-Akane-Artifact-Instance": "host",
    "X-Akane-Artifact-Size": String(body.length), "X-Akane-Artifact-Mime": mime, "X-Akane-Artifact-Sha256": hash } });
}
function fixture(fetch: WorkbenchHost["fetch"]) {
  const createUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:verified-fixture");
  const host: WorkbenchHost = { fetch, load: async () => state, settings: async () => {}, choose: async () => ({ items: [] }), file: async () => { throw Error('unexpected file action'); } };
  return { api: createWorkbenchApi(host, state), createUrl };
}
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

describe("live read deadlines", () => {
  it('uploads real multipart files with the exact session and agent identity', async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ok:true,items:[{attachment_id:'image'}]})));
    const { api } = fixture(fetch);
    expect((await api.upload('agent-a', [new File(['pixels'], 'paste.png', {type:'image/png'})])).items[0].attachment_id).toBe('image');
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(new URL(url).pathname).toBe('/api/bots/bot/workbench/attachments');
    const form = init.body as FormData;
    expect(form.get('agent_id')).toBe('agent-a'); expect(form.get('user_id')).toBe('desktop');
    expect(form.get('real_user_id')).toBe('owner'); expect(form.get('character_pack_id')).toBe('cecilia');
    expect((form.get('files') as File).name).toBe('paste.png'); expect(init.headers).toBeUndefined();
  });
  it('rejects excessive files before network and surfaces upload failure', async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ok:false,reason:'upload_rejected'})));
    const { api } = fixture(fetch);
    await expect(api.upload('', Array.from({length:25}, () => new File(['x'],'x')))).rejects.toThrow('24');
    expect(fetch).not.toHaveBeenCalled();
    await expect(api.upload('', [new File(['x'],'x')])).rejects.toThrow('upload_rejected');
  });
  it('preserves accepted items in partial uploads', async () => {
    const { api } = fixture(async()=>new Response(JSON.stringify({ok:true,items:[{attachment_id:'one'}],skipped:[{reason:'empty_file'}]})));
    const result = await api.upload('',[new File(['x'],'ok.txt'),new File([],'empty.txt')]);
    expect(result.items).toHaveLength(1); expect(result.skipped).toHaveLength(1);
  });
  for (const phase of ["headers", "body"]) {
    it(`bounds stalled ${phase} and aborts the original read`, async () => {
      vi.useFakeTimers();
      let signal: AbortSignal | undefined;
      const { api } = fixture(async (_url, init) => {
        signal = init?.signal ?? undefined;
        if (phase === "headers") return new Promise<Response>(() => {});
        return { json: () => new Promise(() => {}), ok: true } as Response;
      });
      const pending = api.request("/state", "agent-a");
      const result = expect(pending).rejects.toThrow("工作台读取超时");
      await vi.advanceTimersByTimeAsync(10_000);
      await result;
      expect(signal?.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    });
  }

  it("settles selection cancellation even when the transport ignores abort", async () => {
    vi.useFakeTimers();
    const { api } = fixture(() => new Promise<Response>(() => {}));
    const controller = new AbortController();
    const pending = api.events("a", {after: 7}, controller.signal);
    const result = expect(pending).rejects.toMatchObject({name: "AbortError"});
    controller.abort();
    await result;
    expect(vi.getTimerCount()).toBe(0);
  });

  it("does not add an automatic deadline or retry to writes", async () => {
    vi.useFakeTimers();
    let finish!: (response: Response) => void;
    const { api } = fixture(() => new Promise(resolve => { finish = resolve; }));
    const pending = api.request("/messages", "a", {text: "one input"});
    expect(vi.getTimerCount()).toBe(0);
    finish(new Response(JSON.stringify({ok: true, run_id: "same-run"})));
    expect(await pending).toEqual({ok: true, run_id: "same-run"});
  });
});

describe("workbench artifact image boundary", () => {
  it("verifies bytes before publishing a URL and keeps original scope and cancellation", async () => {
    const fetch = vi.fn(async () => response());
    const { api, createUrl } = fixture(fetch);
    const controller = new AbortController();
    expect(await api.image("agent-a", "img_1", metadata, controller.signal)).toBe("blob:verified-fixture");
    const [input, init] = fetch.mock.calls[0] as unknown as [string, RequestInit & { maxRedirections: number }];
    const url = new URL(input);
    expect(url.pathname).toBe("/api/bots/bot/workbench/resources/img_1/content");
    expect(Object.fromEntries(url.searchParams)).toEqual({ real_user_id: "owner", user_id: "desktop", character_pack_id: "cecilia", agent_id: "agent-a" });
    expect(init).toMatchObject({ cache: "no-store", redirect: "error", maxRedirections: 0, signal: controller.signal });
    expect(createUrl).toHaveBeenCalledOnce();
    expect(createUrl.mock.calls[0][0]).toMatchObject({ size: metadata.size, type: metadata.mime_type });
  });

  for (const [field, value] of [
    ["X-Akane-Artifact-Instance", "foreign"], ["X-Akane-Artifact-Size", "1"],
    ["X-Akane-Artifact-Sha256", "0".repeat(64)], ["X-Akane-Artifact-Mime", "image/jpeg"],
    ["Content-Type", "text/html"], ["X-Akane-Artifact-Sha256", ""],
  ]) {
    it(`never creates a URL for invalid ${field}=${value}`, async () => {
      const bad = await response(); bad.headers.set(field, value);
      const { api, createUrl } = fixture(async () => bad);
      await expect(api.image("", "img_1", metadata)).rejects.toThrow("preview_");
      expect(createUrl).not.toHaveBeenCalled();
    });
  }

  it("rejects transfer size exceeding metadata even if both are under 24MiB", async () => {
    const { api, createUrl } = fixture(async () => response());
    await expect(api.image("", "img_1", { ...metadata, size: bytes.length - 1 })).rejects.toThrow("preview_size_mismatch");
    expect(createUrl).not.toHaveBeenCalled();
  });

  it("rejects invalid or over-budget metadata without starting a transfer", async () => {
    const fetch = vi.fn(async () => response());
    const { api, createUrl } = fixture(fetch);
    for (const size of [0, -1, NaN, 1.5, 24 * 1024 * 1024 + 1])
      await expect(api.image("", "img_1", { ...metadata, size })).rejects.toThrow();
    expect(fetch).not.toHaveBeenCalled(); expect(createUrl).not.toHaveBeenCalled();
  });

  it("preserves the existing workbench image/SVG policy but rejects HTML", async () => {
    const svg = new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg"/>');
    const { api, createUrl } = fixture(async () => response(svg, "image/svg+xml"));
    await expect(api.image("", "gen_svg", { size: svg.length, mime_type: "image/svg+xml" })).resolves.toBe("blob:verified-fixture");
    expect(createUrl).toHaveBeenCalledOnce();
    const html = fixture(async () => response(bytes, "text/html"));
    await expect(html.api.image("", "gen_html", { ...metadata, mime_type: "text/html" })).rejects.toThrow("preview_format_unsupported");
  });

  it("keeps the 24MiB workbench budget distinct from the control-center 8MiB limit", async () => {
    const larger = new Uint8Array(8 * 1024 * 1024 + 1);
    const { api, createUrl } = fixture(async () => response(larger));
    await api.image("", "img_large", { ...metadata, size: larger.length });
    expect(createUrl.mock.calls[0][0]).toMatchObject({ size: larger.length });
  });

  it("forwards and obeys cancellation without publishing a URL", async () => {
    const controller = new AbortController(); controller.abort();
    const fetch = vi.fn(async () => response());
    const { api, createUrl } = fixture(fetch);
    await expect(api.image("", "img_1", metadata, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetch).not.toHaveBeenCalled(); expect(createUrl).not.toHaveBeenCalled();
  });
});
