# Akane Image Generation

Independent image generation/reference-editing runtime and public-SDK plugin.

## GPT Image 2.6 and GIF output (0.2.3)

The model still comes from the current Bot's image-generation connection, not a
new plugin setting or tool argument. OpenAI's current Images API lists
`gpt-image-2.6-sunburst` and `gpt-image-2.6-flare`. A local relay must support and
route the selected model before the host configuration can make it usable.
CLIProxyAPI v8.0.56 adds these models (older deployed versions may not list them).

`output_format="gif"` enables non-streaming animation requests. Optional
`frame_count` is 2–16 (provider default 9) and `frame_duration_ms` is an integer
of at least 20 (provider default 200; encoded delay rounds to 10 ms). These
arguments are invalid for static formats; GIF rejects masks and explicit
compression. GIF preview access is required by the provider. Static PNG output
stays the default; selecting a 2.6 model does not automatically request animation.

The original GIF bytes are exported unchanged. Every output GIF frame is decoded
under the existing 40-million-pixel budget summed across frames, with at most
16 frames. Metadata reports actual `frame_count` and `duration_ms`, not requested
values. Static or different-frame-count provider results carry notices and are
not called successful animations. Codec tests and loopback JSON/multipart tests
do not prove the configured upstream account has GIF access. The host's existing
material registration and delivery own preview/playback support.

Sources checked 2026-11-05:
- https://developers.openai.com/api/reference/resources/images/methods/edit
- https://github.com/router-for-me/CLIProxyAPI/releases/tag/v8.0.56
The source wheel is available in the local static market and replaces the former
host image provider, service, handler and fixed prompt/schema registrations.
Installation is explicit; the host retains shared material reading and delivery.

Version 0.2 exposes `akane.image-generation.run.v1` as a thin consumer of the
public `image_generation` version 1 service, method `generate`. Its bundled
implementation is `akane.image-generation.service.image_generation.v1.generate`.
Tool and service share the same input/output contract; only the service executes
the image client. The plugin imports only the standalone `akane_plugin` SDK.

It requires explicit installation grants for prompt and program invocation,
service provision, resource reads, artifact writes, network access and
`connection.image_generation.read`; medium-risk operations
use the existing first-time confirmation policy. It never changes user approvals.
The host supplies CapCore/public SDK 0.8.2 with invocation work directories and named
connections, plus requests >=2.31, urllib3 >=2.2 and Pillow >=10. The current
market installer does not install dependencies automatically. Preparation checks
declarations; activation health exercises all three output codecs. Missing SDK
or activation-time codec failures reject candidates without replacing the running version.

The service is a required dependency. The bundled declaration satisfies it without
an activation cycle. To select another installed implementation, set the existing
instance overlay's `service_bindings` to
`{"service_id": "image_generation", "version": 1, "plugin_id": "your.provider"}`
and reload extensions. Missing or ambiguous selections keep the consumer waiting;
no fallback silently calls the bundled provider. A running chain keeps its original
provider while new calls use the new selection. Disabling the selected provider
withdraws consumers and cancels their work, preserving confirmed results.

The tool and the selected service each retain normal admission. An existing tool
grant does not authorize a new provider: its request appears through the same
approval store and approval event, and can be approved before retrying. Deployment
policy can explicitly grant each service capability or the existing operations
family. Installing or switching never edits user approval settings.

The tool forwards the service's complete result. Files are registered once, with
the service as `created_by_tool`; the host records `forwarded_by_tool` for normal
image display and delivery. The original handles remain usable for viewing and
editing. Forwarding preserves delivery intent and is not evidence of actual sending.

Image configuration stays in the host's existing model-service settings; each
invocation resolves the current Bot-specific connection. Secrets never enter
model arguments, reports, artifact metadata, argv or logs. No startup provider
probe, second config store, implicit model installation or paid health call.

`ImageClient.generate` owns bounded HTTPS JSON/SSE transport and image decoding;
it accepts in-memory reference images and never resolves host sessions or paths.
The host image connection also enables its existing literal `127.0.0.1`/`::1`
HTTP branch for an owner-configured local relay such as CPA. Public HTTP,
localhost/DNS aliases, URL credentials/query strings and redirects remain rejected.
The host projection and actual installed HTTP fixture are covered by
`test_plugin_connections` and `test_image_generation_plugin`; configuration still
uses the original Bot image settings, not the chat model's protocol selection.
Only explicit final SSE events are output images. Local codec readiness is not
provider readiness. Cancellation drains a dispatched request: connection loss
means remote completion is unconfirmed, not that inference stopped.

Version 0.2.2 also accepts a normal JSON Images result mislabeled by a relay as
`text/event-stream`, as observed on the local CPA reference-edit endpoint. The
first non-whitespace body byte must identify a JSON object; it is consumed under
the normal JSON response size limit and validated without resubmitting the
request. Typed partial events remain ineligible as final images. Actual SSE
responses retain final-event, deadline and size checks; no generation/edit mode
switch or retry on malformed output is introduced.

When using CLIProxyAPI, configure `multimedia.disable-image-generation: chat`.
Its default Codex behavior adds a hosted `image_generation` tool to chat requests,
even when the host declares only plugin functions. The `chat` setting keeps the
plugin's `/v1/images/generations` and `/v1/images/edits` endpoints enabled while
preventing that second tool from bypassing plugin admission and delivery.
Image generation remains a plugin capability; the chat runtime does not generate
or register provider-native images as an alternative execution path.

### Transport budget and safe latency measurements (0.2.1)

`client.py` owns a single monotonic transport deadline for generation, reference
uploads, compatible fallback and the explicitly allowed rejection retry. Its
session-local urllib3 adapter uses deadline-aware sockets and a dedicated
`SSLContext.sslsocket_class`: each underlying read/write/handshake uses the
remaining budget, including header reads, JSON/error bodies, SSE keepalives and
HTTP CONNECT / HTTPS proxy TLS-in-TLS reads. Neither the global pool mappings nor
the default SSL context are patched. CA selection retains requests' default or
owner-supplied replacement bundle; no extra roots are preloaded. A final SSE
image returns as soon as the requested final count is consumed, not at socket EOF.

This bounds already-established network transport, not arbitrary CPU/OS work.
DNS lookup and multi-address connection establishment cannot be preempted with
these synchronous APIs; a connection returning after deadline is closed before
any image request is sent. CPU image validation/decoding and OS scheduling are
not forcibly interrupted or advertised as hard-real-time. The invocation still
drains its worker on cancellation/close. Expiry/lost transport after dispatch is
`remote_completion_unconfirmed`, not proof inference was stopped; no ambiguous
request is automatically replayed. There is no watchdog thread or detached
cleanup task, and no response-private socket discovery.

`types.py` carries `ImageResult.timings` and `ImageError.timings`; the SDK adapter
projects only fixed non-negative integer millisecond counters: `request_ms`
(POSTs through response headers, including uploads), `response_ms` (bounded body
reading and JSON/SSE parsing), `decode_ms` (base64 and actual image validation),
`cleanup_ms` (all deletes), and `total_ms` (worker entry through completion).
Unentered phases are zero; rounding and retry waiting/adapter setup mean the
phase sum need not equal total. These are local durations, not remote inference
timestamps. They contain no prompt, image payload, URL, token, request ID or
provider text; they do not measure host IPC, registration, model follow-up or
client delivery. `tests/test_client.py` verifies the actual loopback protocols
and deadline bounds. The suite generates a temporary self-signed certificate
and key for each run; only test clients that opt in trust that certificate.
Install the repository's `requirements-dev.txt` for the test-only certificate
generator (`cryptography`). No checked-in PEM or system trust change is needed.

Multi-reference multipart rejection can use the compatible file-ID fallback.
Uploaded IDs are deleted after response consumption; cleanup failure is returned
as a notice. All deletes share at most 0.5 seconds and never extend the original
transport deadline; when no budget remains, deletion is skipped with
`provider_uploaded_file_cleanup_failed`. Cleanup failure preserves an already
validated successful image or the original generation failure. It is not a
promise that a remote uploaded file was deleted, and no background retry is
started. Ambiguous transport failures are never retried automatically.
Only explicit no-compatible-account rejection may be retried before execution.

Arguments preserve prompt, 1–5 reference handles, optional PNG-alpha mask,
size/quality/background/output format/compression/input fidelity, n=1–4, title
and send_to_user. Default delivery is false. Images may be inspected with the
existing load_images tool, sent via send_file or reused as references. Private
input copies and output work files are invocation-owned and drained before
cleanup. MIME, extension and dimensions come from actual decode; unexpected
provider size/format and incomplete image counts are notices, not fake compliance.

Successful `send_to_user=true` results use the public SDK `Result(...,
followup="none")` while preserving the managed artifact's delivery intent. The
host's existing direct completion/file queue can therefore deliver the image
without waiting for an implicit model explanation. This is queue admission,
not proof the client displayed it. `send_to_user=false` remains registration-only
with normal model follow-up; failures retain normal follow-up and never invent
an artifact. `tests/test_adapter.py` covers the SDK result/follow-up boundary;
the installed pipeline test below covers actual host materialization/delivery.

External acceptance (2026-09-06): one n=2 generation was rejected; one n=1 edit
actually changed a newly created blue test square to red, preserving the central
white circle/background. Request size 1024x1024, returned 1254x1254 PNG. These
are distinct from HTTP fixtures. One additionally authorized n=1 generation
succeeded with a blue ceramic mug on a cream background (1402x1122 PNG versus
requested 1024x1024). All three authorized requests are consumed; no replay or
automatic retry was performed. Live multi-image/mask/file-ID fallback are not
claimed by these samples; deterministic HTTP fixtures cover those protocols.

Source verification: `python -m unittest discover -s plugins/akane_image_generation/tests -v`.
Installed pipeline: `python -m unittest tests.test_image_generation_plugin -v`.

Historical integration, transport/delivery, mislabeled-response editing and GIF
acceptance records are grouped in the [history index](../../docs/archive/README.md#图片插件接入传输交付与编辑gif阶段记录).
Those dated installation and external samples do not establish the currently
selected Bot's active version, provider access or client playback readiness.
