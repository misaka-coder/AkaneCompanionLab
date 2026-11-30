# MCP scope contract v1

Current implementation ownership and checks are mapped in the [MCP development map](../companion_v01/mcp/README.md), [configuration and discovery](../companion_v01/capabilities/docs/mcp.md), and [tool presentation and binding](../companion_v01/tools/docs/exposure.md). This guide distinguishes their scopes; publication and execution receipts remain separate facts.

## Purpose

Akane treats an MCP server installation as a Host capability, not as chat
history. A shared Host registration can serve private chat and other profiles;
each request still applies its profile enablement, tool visibility, trusted
actor and execution policy. Sharing a registration neither grants a QQ speaker
management permission nor exposes every MCP schema in every request.

## Three scopes

1. **Host registry** — server id, transport, command or URL, placeholder-based
   environment/header bindings, catalog description, discovered tools and the
   connection and tool-policy configuration. The authoritative file is
   `users_data/capabilities/mcp_servers.yaml`.
2. **Profile overlay** — per-server `enabled` and `lowRiskAllowlist` overrides;
   the existing capability approval policy is also profile-scoped. These remain in
   `users_data/<profile_user_id>/capabilities/capabilities.yaml`. A profile may
   disable a shared server without disabling it for another profile.
3. **Published model context** — unified per-tool exposure separates eligible
   execution targets from native declarations. `capability_load` returns the
   current exact usage and one input schema at the message tail;
   `capability_invoke` passes the exact capability id and arguments through
   the existing target execution chain, without a public version reference. `load_mcp`
   is a historical server-name adapter to the same contract loader and does
   not inject schemas. `invoke_mcp` translates server/tool coordinates and a
   arguments to the same router; historical names grant no authority.
   Presentation uses resident, on_demand and catalog_only modes with trusted
   session overrides. On the authoritative MemCore projection, ordinary mode
   edits wait for `next_rebuild`; eligible inventory or public-contract changes
   rebuild publication at `next_request` and include pending choices. New sessions
   establish a baseline. Other memory backends use
   immediate presentation with no compaction-stability claim.

Credentials use Host-side environment/header placeholders. Validation rejects
recognized literal secrets; non-secret literal environment/header values are
also supported, so this is not a guarantee that arbitrary text has been classified
as secret-free. Resolved values stay in the private transport/configuration path,
not the public model catalog. Capability approval and requests remain profile-scoped.

## Legacy migration

When the MCP management service is initialized, Akane attempts to migrate legacy profile-local `mcpServers` entries when a
server id has one unambiguous endpoint definition. Equal definitions collapse
into the Host registry; differing profile preferences become profile overlays.
If the same server id names different commands or URLs, Akane leaves those
entries profile-local and reports a migration conflict instead of choosing one
silently. This legacy fallback is a migration window, not a second permanent
installation authority.

The service retains the migration result or failure for diagnostics; initialization
alone does not prove every legacy registration was promoted.

Removing a Host MCP registration removes its stale profile overlays but never
uninstalls an external npm/Python package or deletes its source directory.

## Exposure migration and contract revisions

Current display choices use the shared initial mode list and session overrides
in the existing `toolExposure.sessionSelections` authority. Configuration
normalization ignores historical `activationMode`/`pinnedTools`; profile-wide
display fields are retired without being reapplied as live modes. Explicit
session writes preserve their recovery data and other sessions' choices.
Enablement, `modelVisible=false`, risk and approval remain independent constraints;
the historical `promptExposed` injection flag is not a new permission.

The catalog uses confirmed `tools/list` metadata without a network probe for
ordinary reads. Calls connect on demand; a pre-dispatch declaration change is
checked against current inputs and safety hints. Cosmetic changes do not block
compatible calls. Internal fingerprints serve presentation and audit, while
manager-side lifecycle checks prevent an already queued call from reviving a
stopped runtime.
Unannounced behavior changes at an external service cannot be inferred reliably.

See [migration and rollback](archive/tool_exposure_20260911/tool_exposure_memcore_implementation_20260910.md).

## Verification

Configuration normalization and legacy/Host precedence: `tests.test_mcp_transport_contract_and_config`.
Session isolation, non-destructive retirement and publication: `tests.test_tool_cabinet_preferences`
and `tests.test_tool_cabinet_projection`. Connection, dispatch and real-service checks
are maintained in the MCP map; a saved preference is not proof of publication or execution.
