# Jina Embedding Integration V1

Current implementation and file ownership: [embedding service map](../companion_v01/embeddings/README.md). This guide covers Akane's Jina product adapter, not a live service acceptance report. MemCore owns indexing and retrieval; the legacy host Chroma index is retired.

## Configuration and roles

In `MEMCORE_RETRIEVAL_MODE=hybrid`, explicitly selecting `EMBEDDING_PROVIDER=jina`
constructs the host [Jina adapter](../companion_v01/embeddings/providers/jina.py).
`navigation` skips embedding provider construction, caching and remote embedding
requests, even if Jina settings are present. Apply mode changes through the
[configuration effect boundary](configuration_effect_v1.md), not by treating a
saved setting as a replacement for a running engine's dependencies.

Example configuration (not an availability, quota or current model guarantee):

```env
MEMCORE_RETRIEVAL_MODE=hybrid
EMBEDDING_PROVIDER=jina
EMBEDDING_MODEL_NAME=jina-embeddings-v3
EMBEDDING_BASE_URL=https://api.jina.ai/v1
EMBEDDING_API_KEY=replace-with-private-key
EMBEDDING_DIMENSION=1024
EMBEDDING_TIMEOUT_SECONDS=30
EMBEDDING_REINDEX_BATCH_SIZE=64
```

The host maps neutral document/text encoding to `retrieval.passage` and query
encoding to `retrieval.query`, using MemCore's `RoleAwareHTTPEmbeddingProvider`.
Missing credentials, invalid dimensions/tasks or unavailable transport fail
explicitly; this path does not silently switch to hashed vectors.

A nonempty role batch is passed to one HTTP request by the current transport;
empty input makes no request. This is not a promise of one request for an entire
rebuild: startup probes, separate namespaces and successive chunks are distinct
calls, while cache hits and within-batch deduplication may reduce remote work.
The configured reindex batch size controls index warmup, not every embedding call.

## Startup, identity and index warmup

Bare adapter construction configures the transport. The host
[factory](../companion_v01/embeddings/assembly.py) then probes it: one document
batch and one batch of two queries test semantic separation through the actual
role interfaces. These requests send fixed probe text to the configured service
and can consume quota; they are not a read-only resource snapshot.

Probe exceptions produce `unavailable`; weak semantic separation produces
`degraded`; success produces `ready`. Failure preserves the selected provider
and a startup warning, rather than substituting hashed vectors. A successful
probe is not a guarantee of real memory recall quality or future service uptime.

The factory holds this report internally in `_embedding_startup_status`.
`snapshot_embedding_runtime()` reports resource state, not this semantic probe.
Probe exception reasons are not guaranteed safe public payloads: do not copy
private endpoints, credentials, response bodies or raw exception chains into
public reports.

The adapter's version digest includes model, dimension, query/document tasks,
normalization and inner transport identity. Cache and MemCore adapters preserve
provider identity and role separation. Changing these identity components requires
compatible index reconstruction; it does not rewrite stored conversation history.

SQLite remains MemCore's truth source. In hybrid mode, the host
[lifecycle](../companion_v01/memcore_integration/lifecycle.py) schedules per-hard-namespace
index warmup in the background with `reindex_all(batch_size=...)`. Scheduling is
not completion. Failed warmup clears its host warmed marker to permit later
retry; repair, pending-record state and index persistence belong to MemCore,
not to a new host index or an assumed all-or-nothing rebuild.

## Failure and verification boundaries

Current transport errors include `embedding_http_error:<status>`,
`embedding_transport_error` and `embedding_invalid_response` (sometimes with a
shape suffix). Vector count and dimension mismatches raise errors. The standard
HTTP wrappers do not append API keys or response bodies to these messages;
the host's generic exception-to-reason conversion is not a universal sanitizer.

[Jina tests](../tests/test_jina_embedding_provider.py) cover roles, batches,
configuration rejection, probes and the real host-to-MemCore adapter with
intercepted transport. [Navigation tests](../tests/test_memory_navigation_mode.py)
cover no-provider mode; [integration tests](../tests/test_memcore_integration.py)
cover warmup scheduling and configured batch forwarding. These fixtures do not
establish actual Jina availability, billing, production index state or retrieval
quality; those require separate authorized verification.
