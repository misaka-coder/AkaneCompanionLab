# Remote Embedding Integration V1

Current implementation and file ownership: [embedding service map](../companion_v01/embeddings/README.md). The batch setting below controls MemCore index warmup; the legacy host Chroma index is retired. This guide describes the symmetric remote provider, not every embedding provider or a live endpoint acceptance report.

Akane can use a symmetric OpenAI-compatible `/embeddings` endpoint through
`EMBEDDING_PROVIDER=remote`. The reusable HTTP transport, query/document
contract, batch indexing, and structured transport errors remain owned by
MemCore. Akane owns only provider selection and product configuration.

The factory constructs and probes the provider in `MEMCORE_RETRIEVAL_MODE=hybrid`.
`navigation` skips provider construction and remote embedding calls, even when
`EMBEDDING_PROVIDER=remote` is configured. Changing configuration does not
retroactively replace a provider already held by a running engine; follow the
[configuration effect guide](configuration_effect_v1.md) for application boundaries.

Example configuration using SiliconFlow BGE-M3 (not a current availability or
quota guarantee):

```env
MEMCORE_RETRIEVAL_MODE=hybrid
EMBEDDING_PROVIDER=remote
EMBEDDING_MODEL_NAME=BAAI/bge-m3
EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
EMBEDDING_API_KEY=replace-with-private-key
EMBEDDING_DIMENSION=1024
EMBEDDING_TIMEOUT_SECONDS=30
EMBEDDING_REINDEX_BATCH_SIZE=64
```

The API key is required when `remote` is selected. Missing credentials,
authentication errors, transport errors, and response-shape errors are
structured failures. Akane does not silently fall back to hashed vectors.

The startup probe calls this provider's document and query interfaces through
MemCore's semantic verifier: one fixed document batch and one query batch with
a related and an unrelated query. This sends probe text to the selected service
and can consume its quota; it is not a read-only health snapshot. Probe exceptions
produce `unavailable`, weak semantic separation produces `degraded`, and only a
successful probe is `ready`. A failed remote probe preserves the selected provider
and a startup warning; it does not switch to hashed vectors or prove retrieval
will succeed. Construction-time missing configuration still raises an error.

The factory stores the report internally as `_embedding_startup_status`.
Its exception reason is not a guaranteed redacted public payload; do not copy
private endpoint details or raw error text into public reports.
`snapshot_embedding_runtime()` reports resource state, not this semantic probe;
there is no current `snapshot_embedding_reindex_status().provider_health` public
API. Do not use either a resource snapshot or successful configuration save as
proof of remote service readiness.

Provider identity includes the normalized endpoint, model, dimension and MemCore
transport version; the cache and MemCore adapter preserve that identity and the
query/document roles. Changing identity requires compatible index reconstruction,
not rewriting SQLite history. In hybrid mode, each MemCore namespace schedules
index warmup with `EMBEDDING_REINDEX_BATCH_SIZE` (bounded to at least one), without
blocking the first turn. Scheduling is not completion: failures remain observable
and allow later retry. SQLite remains the truth source; the in-memory vector index
is rebuilt from it, not migrated from the retired host Chroma index.

## Verification

[Remote provider tests](../tests/test_remote_embedding_provider.py) and
[adapter tests](../tests/test_memcore_embedding_adapter.py) use fakes or intercepted
transport, not a paid endpoint. The configured warmup batch and nonblocking
scheduling are covered in [MemCore integration tests](../tests/test_memcore_integration.py);
navigation's no-provider guarantee is covered in
[navigation mode tests](../tests/test_memory_navigation_mode.py).
Real credentials, provider availability, retrieval quality and production index
rebuilds require separate authorized verification; these examples do not run them.
