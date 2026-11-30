import { invoke } from "@tauri-apps/api/core";

export type ExternalUrlOpener = (url: string) => Promise<unknown>;

export function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export function extractExternalHttpUrl(anchor: HTMLAnchorElement | null): string | null {
  if (!anchor) return null;
  const raw = anchor.getAttribute("href")?.trim();
  if (!raw || raw.startsWith("#")) return null;
  if (!/^https?:\/\//i.test(raw)) return null;
  return raw;
}

export async function handleExternalLinkClick(
  event: Pick<MouseEvent, "button" | "defaultPrevented" | "preventDefault" | "target">,
  options?: {
    isTauri?: () => boolean;
    openUrl?: ExternalUrlOpener;
    onError?: (error: unknown, url: string) => void;
  },
): Promise<boolean> {
  if (event.defaultPrevented || event.button !== 0) return false;
  const target = event.target as { closest?: (selector: string) => Element | null } | null;
  const anchor = target?.closest?.("a[href]") as HTMLAnchorElement | null;
  const url = extractExternalHttpUrl(anchor);
  if (!url) return false;

  const inTauri = options?.isTauri ? options.isTauri() : isTauriRuntime();
  if (!inTauri) return false;

  event.preventDefault();
  const opener: ExternalUrlOpener =
    options?.openUrl ?? ((targetUrl) => invoke("open_external_url", { url: targetUrl }));
  try {
    await opener(url);
    return true;
  } catch (error) {
    options?.onError?.(error, url);
    return false;
  }
}
