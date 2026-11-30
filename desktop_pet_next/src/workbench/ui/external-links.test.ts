import { describe, expect, it, vi } from "vitest";
import { extractExternalHttpUrl, handleExternalLinkClick } from "./external-links";

function fakeAnchor(href: string | null) {
  return {
    getAttribute: (name: string) => (name === "href" ? href : null),
  } as unknown as HTMLAnchorElement;
}

function fakeClickEvent(anchor: HTMLAnchorElement | null, overrides: Partial<MouseEvent> = {}) {
  const preventDefault = vi.fn();
  return {
    event: {
      button: 0,
      defaultPrevented: false,
      preventDefault,
      target: {
        closest: (selector: string) => (selector === "a[href]" ? anchor : null),
      },
      ...overrides,
    },
    preventDefault,
  };
}

describe("external-links", () => {
  it("extracts only http(s) external links and ignores hash or unsafe schemes", () => {
    expect(extractExternalHttpUrl(fakeAnchor("https://www.bilibili.com/bangumi/media/md20290749"))).toBe(
      "https://www.bilibili.com/bangumi/media/md20290749",
    );
    expect(extractExternalHttpUrl(fakeAnchor("http://example.com/a"))).toBe("http://example.com/a");
    expect(extractExternalHttpUrl(fakeAnchor("#section-1"))).toBeNull();
    expect(extractExternalHttpUrl(fakeAnchor("mailto:test@example.com"))).toBeNull();
    expect(extractExternalHttpUrl(fakeAnchor("javascript:alert(1)"))).toBeNull();
    expect(extractExternalHttpUrl(fakeAnchor(null))).toBeNull();
  });

  it("intercepts left clicks on external links in Tauri and invokes open_external_url", async () => {
    const openUrl = vi.fn().mockResolvedValue(undefined);
    const { event, preventDefault } = fakeClickEvent(
      fakeAnchor("https://www.bilibili.com/bangumi/media/md20290749"),
    );

    const opened = await handleExternalLinkClick(event as any, {
      isTauri: () => true,
      openUrl,
    });

    expect(opened).toBe(true);
    expect(preventDefault).toHaveBeenCalledTimes(1);
    expect(openUrl).toHaveBeenCalledWith("https://www.bilibili.com/bangumi/media/md20290749");
  });

  it("leaves normal browser clicks untouched outside Tauri", async () => {
    const openUrl = vi.fn();
    const { event, preventDefault } = fakeClickEvent(fakeAnchor("https://example.com"));

    const opened = await handleExternalLinkClick(event as any, {
      isTauri: () => false,
      openUrl,
    });

    expect(opened).toBe(false);
    expect(preventDefault).not.toHaveBeenCalled();
    expect(openUrl).not.toHaveBeenCalled();
  });

  it("ignores non-primary mouse buttons and hash anchors even in Tauri", async () => {
    const openUrl = vi.fn();
    const middle = fakeClickEvent(fakeAnchor("https://example.com"), { button: 1 });
    expect(
      await handleExternalLinkClick(middle.event as any, { isTauri: () => true, openUrl }),
    ).toBe(false);
    expect(middle.preventDefault).not.toHaveBeenCalled();

    const hash = fakeClickEvent(fakeAnchor("#top"));
    expect(
      await handleExternalLinkClick(hash.event as any, { isTauri: () => true, openUrl }),
    ).toBe(false);
    expect(hash.preventDefault).not.toHaveBeenCalled();
    expect(openUrl).not.toHaveBeenCalled();
  });

  it("reports opener rejection honestly without throwing", async () => {
    const onError = vi.fn();
    const openUrl = vi.fn().mockRejectedValue(new Error("不能打开 localhost 或内网地址。"));
    const { event, preventDefault } = fakeClickEvent(fakeAnchor("http://127.0.0.1:12001"));

    const opened = await handleExternalLinkClick(event as any, {
      isTauri: () => true,
      openUrl,
      onError,
    });

    expect(opened).toBe(false);
    expect(preventDefault).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledTimes(1);
  });
});
