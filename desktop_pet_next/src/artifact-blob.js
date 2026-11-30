import { waitWithSignal } from "./request-cancellation.js";

/**
 * Verify bytes from an owner-selected artifact endpoint, not a material-provided URL.
 * Callers own scope, authentication, MIME policy and preview budget; no URL is
 * published until the instance, transfer headers, streamed size and digest agree.
 * @param {{fetchImpl: (url: string, init: RequestInit & {maxRedirections: number}) => Promise<Response>,
 *   url: string, instanceId: string, maxBytes: number, acceptsMime: (mime: string) => boolean,
 *   expectedSize?: number, expectedMime?: string, signal?: AbortSignal}} options
 */
export async function readArtifactBlob({ fetchImpl, url, instanceId, maxBytes, acceptsMime,
  expectedSize, expectedMime, signal }) {
  const checkAbort = () => {
    if (signal?.aborted) throw signal.reason || new DOMException("Aborted", "AbortError");
  };
  checkAbort();
  const response = await fetchImpl(url, { cache: "no-store", redirect: "error", maxRedirections: 0, signal });
  try {
    checkAbort();
    if (response.redirected || (response.url && response.url !== url)) throw Error("preview_redirect_rejected");
    if (!response.ok) throw Error(response.status === 404 ? "preview_unavailable" : "preview_read_failed");
    if (!instanceId || response.headers.get("x-akane-artifact-instance") !== instanceId) throw Error("preview_instance_mismatch");
    const rawSize = response.headers.get("x-akane-artifact-size");
    if (!rawSize || !/^\d+$/.test(rawSize)) throw Error("preview_integrity_missing");
    const size = Number(rawSize);
    if (!Number.isSafeInteger(size) || size <= 0 || size > maxBytes) throw Error("preview_too_large");
    if (expectedSize !== undefined && size !== expectedSize) throw Error("preview_size_mismatch");
    const mime = String(response.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
    if (!acceptsMime(mime)) throw Error("preview_format_unsupported");
    if (response.headers.get("x-akane-artifact-mime") !== mime ||
      (expectedMime !== undefined && expectedMime.split(";")[0].trim().toLowerCase() !== mime)) throw Error("preview_format_mismatch");
    const hash = String(response.headers.get("x-akane-artifact-sha256") || "").toLowerCase();
    if (!/^[a-f0-9]{64}$/.test(hash)) throw Error("preview_integrity_missing");
    const reader = response.body?.getReader();
    if (!reader) throw Error("preview_stream_unavailable");
    const chunks = [];
    let count = 0;
    try {
      while (true) {
        checkAbort();
        const { done, value } = await waitWithSignal(reader.read(), signal);
        checkAbort();
        if (done) break;
        count += value.byteLength;
        if (count > size || count > maxBytes) throw Error("preview_size_mismatch");
        chunks.push(value);
      }
      if (count !== size) throw Error("preview_size_mismatch");
    } catch (error) {
      await reader.cancel().catch(() => {});
      throw error;
    } finally { reader.releaseLock(); }
    const blob = new Blob(chunks, { type: mime });
    const actual = [...new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()))]
      .map(value => value.toString(16).padStart(2, "0")).join("");
    checkAbort();
    if (actual !== hash) throw Error("preview_integrity_mismatch");
    return blob;
  } catch (error) {
    await response.body?.cancel().catch(() => {});
    throw error;
  }
}
