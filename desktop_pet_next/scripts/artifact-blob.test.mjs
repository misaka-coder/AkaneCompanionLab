import assert from "node:assert/strict";
import { test } from "node:test";
import { readArtifactBlob } from "../src/artifact-blob.js";

const bytes = new Uint8Array([1, 2, 3, 4]);
const hash = Buffer.from(await crypto.subtle.digest("SHA-256", bytes)).toString("hex");
const headers = { "Content-Type": "image/png", "X-Akane-Artifact-Instance": "host",
  "X-Akane-Artifact-Size": String(bytes.length), "X-Akane-Artifact-Mime": "image/png", "X-Akane-Artifact-Sha256": hash };
const options = { url: "http://localhost:12001/api/bots/b/workbench/resources/img_1/content", instanceId: "host",
  maxBytes: 8 * 1024 * 1024, acceptsMime: mime => mime === "image/png" };
const read = (response, extra = {}) => readArtifactBlob({ ...options, fetchImpl: async () => response, ...extra });

test("verified bytes preserve MIME and forward abort and redirect restrictions", async () => {
  const controller = new AbortController();
  let request;
  const blob = await readArtifactBlob({ ...options, signal: controller.signal, fetchImpl: async (url, init) => {
    request = { url, init }; return new Response(bytes, { headers });
  } });
  assert.equal(blob.size, bytes.length); assert.equal(blob.type, "image/png");
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), bytes);
  assert.equal(request.url, options.url); assert.equal(request.init.signal, controller.signal);
  assert.equal(request.init.redirect, "error"); assert.equal(request.init.maxRedirections, 0);
  assert.equal(request.init.cache, "no-store");
});

for (const field of Object.keys(headers)) {
  test(`rejects missing transfer header ${field}`, async () => {
    const missing = new Headers(headers); missing.delete(field);
    await assert.rejects(read(new Response(bytes, { headers: missing })), /preview_(instance_mismatch|format_unsupported|format_mismatch|integrity_missing)/);
  });
}
for (const [field, value, reason] of [
  ["X-Akane-Artifact-Instance", "other", "instance_mismatch"],
  ["X-Akane-Artifact-Sha256", "not-a-hash", "integrity_missing"],
  ["X-Akane-Artifact-Sha256", "0".repeat(64), "integrity_mismatch"],
  ["X-Akane-Artifact-Mime", "image/jpeg", "format_mismatch"],
  ["Content-Type", "text/html", "format_unsupported"],
  ["X-Akane-Artifact-Size", "1.5", "integrity_missing"],
  ["X-Akane-Artifact-Size", "1e2", "integrity_missing"],
  ["X-Akane-Artifact-Size", "0", "too_large"],
  ["X-Akane-Artifact-Size", "9007199254740992", "too_large"],
  ["X-Akane-Artifact-Size", String(options.maxBytes + 1), "too_large"],
]) {
  test(`rejects ${field}=${value}`, async () => {
    const changed = new Headers(headers); changed.set(field, value);
    await assert.rejects(read(new Response(bytes, { headers: changed })), new RegExp("preview_" + reason));
  });
}

test("rejects redirects even when fetch does not enforce redirect:error", async () => {
  for (const property of [{ url: "https://foreign.invalid/content" }, { redirected: true }]) {
    let cancelled = 0;
    const response = new Response(new ReadableStream({ cancel() { cancelled++; } }), { headers });
    Object.defineProperties(response, Object.fromEntries(Object.entries(property).map(([key, value]) => [key, { value }])));
    await assert.rejects(read(response), /preview_redirect_rejected/);
    assert.equal(cancelled, 1);
  }
});

test("HTTP errors and absent streams never yield an artifact", async () => {
  await assert.rejects(read(new Response(null, { status: 404 })), /preview_unavailable/);
  await assert.rejects(read(new Response(null, { status: 500 })), /preview_read_failed/);
  await assert.rejects(read(new Response(null, { headers })), /preview_stream_unavailable/);
});

test("metadata size and MIME must agree with transfer headers before body reading", async () => {
  await assert.rejects(read(new Response(bytes, { headers }), { expectedSize: bytes.length - 1 }), /preview_size_mismatch/);
  await assert.rejects(read(new Response(bytes, { headers }), { expectedMime: "image/jpeg" }), /preview_format_mismatch/);
});

test("incremental overflow cancels the producer before reading the rest", async () => {
  let cancelled = 0;
  const stream = new ReadableStream({ start(c) { c.enqueue(new Uint8Array(bytes.length + 1)); }, cancel() { cancelled++; } });
  await assert.rejects(read(new Response(stream, { headers })), /preview_size_mismatch/);
  assert.equal(cancelled, 1); assert.equal(stream.locked, false);
});

test("short bodies and stream failures are not treated as verified content", async () => {
  await assert.rejects(read(new Response(bytes.slice(1), { headers })), /preview_size_mismatch/);
  const broken = new ReadableStream({ start(c) { c.error(Error("producer_failed")); } });
  await assert.rejects(read(new Response(broken, { headers })), /producer_failed/);
  assert.equal(broken.locked, false);
});

test("pre-aborted calls do not start fetching", async () => {
  const controller = new AbortController(); controller.abort();
  let fetched = false;
  await assert.rejects(readArtifactBlob({ ...options, signal: controller.signal, fetchImpl: async () => {
    fetched = true; return new Response(bytes, { headers });
  } }), { name: "AbortError" });
  assert.equal(fetched, false);
});

test("abort cancels a stalled stream even when the injected fetch ignores its signal", { timeout: 2000 }, async () => {
  let cancelled = 0, started;
  const waiting = new Promise(resolve => { started = resolve; });
  const stream = new ReadableStream({ pull() { started(); }, cancel() { cancelled++; } });
  const controller = new AbortController();
  const pending = read(new Response(stream, { headers }), { signal: controller.signal });
  const rejected = assert.rejects(pending, { name: "AbortError" });
  await waiting; controller.abort(); await rejected;
  assert.equal(cancelled, 1); assert.equal(stream.locked, false);
});

test("an abort while fetch is completing discards and cancels the response", async () => {
  const controller = new AbortController(); let cancelled = 0;
  await assert.rejects(readArtifactBlob({ ...options, signal: controller.signal, fetchImpl: async () => {
    controller.abort(); return new Response(new ReadableStream({ cancel() { cancelled++; } }), { headers });
  } }), { name: "AbortError" });
  assert.equal(cancelled, 1);
});
