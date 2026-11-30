# Plugin Effects and Requirements Contract v1

This guide describes declaration ownership in the current public `akane_plugin`
SDK and host contribution composition. Start with the [SDK](../akane_plugin/README.md)
and [host map](../companion_v01/plugins/README.md); contribution admission and
service resolution are maintained in the [contribution guide](../companion_v01/plugins/docs/contributions.md).

## Three authorities

| Surface | Example | Authority | Runtime meaning |
| --- | --- | --- | --- |
| `effects` | `network`, `filesystem`, `send_message`, `request_agent_turn` | CapCore tool descriptor | Semantic impact of one invocation; used by risk, confirmation and policy checks. |
| `permissions` | `network.read`, `artifact.write`, `agent.turn.request` | `PluginManifest` and host contribution policy | Host grants requested by a package; reviewed during staging/install and checked at activation/invocation. |
| `requires_services` | `ServiceDependency("statistics", version=1)` | `PluginManifest` and service dependency resolver | Exact versioned activation prerequisite supplied by an enabled provider. |

These fields are intentionally not aliases. An effect does not grant a
permission, a permission does not describe business semantics, and a service
requirement does not grant permission to invoke arbitrary capabilities.

## Enforcement

The active stateful [contribution policy](../companion_v01/plugins/contributions/policy.py)
cross-checks the declarations:

- `network` effects require `network.read`.
- `plugin_state` effects require `storage.write`.
- Generated-file outputs require `artifact.write`.
- Service descriptors require `service.provide`.
- A plugin that calls another capability must declare `capability.invoke`.

The check is fail-closed. The plugin is not published as active when a required
grant is missing, and the host retains the rejection reason and stage.
Some policy failures report a general `contribution_policy_rejected` rather than
the name of the missing grant; a rejection is not a complete diagnostic inventory.

`requires_services` is resolved before worker activation, after candidate prepare
has loaded and registered the plugin. Prepare can execute third-party code;
health checks and background services belong to activation, not prepare.
Missing providers,
ambiguous providers, invalid explicit bindings, and dependency cycles produce a
waiting or rejected generation with diagnostics. The consumer's tools, event
handlers and background jobs are not advertised as active until the dependency
plan is satisfiable. Disabling or revoking a provider withdraws dependants from
the active generation.

## Runtime boundaries

These declarations govern supported host ports and publication, not arbitrary
Python system calls. Worker lifecycle isolation and independent SDK packaging
do not provide an operating-system filesystem or network sandbox; see
[process and callback boundaries](../companion_v01/plugins/docs/process_and_callbacks.md).

Empty `effects` alone does not authorize replay. The current execution policy
also requires an explicit `read_only` or `idempotent` contract, a retryable real
outcome, agreement of the selected wrappers, and a live invocation within its
budget. Unknown or effectful actions are not made retryable by omitting an effect;
see [execution policies](../companion_v01/execution/policies/pipeline.py).

## Deliberate non-goals

The SDK does not add a generic `requires` field. A second field would duplicate
the existing permission approval chain or the versioned service dependency
graph, making installation review and runtime status disagree. Future host
resources should first define their own typed contract and enforcement path
before they are exposed as a new declaration.

## Verification

The [public SDK tests](../tests/test_plugin_sdk.py) assert that effects remain on
CapCore descriptors while permissions and `requires_services` remain distinct
manifest fields. [Dependency tests](../tests/test_plugin_service_dependencies.py)
cover waiting, provider selection, cycles, reconfiguration and withdrawal;
[candidate activation tests](../tests/test_plugin_candidate_activation_gate.py)
separate prepare from activation. Permission approval and publication are covered
by [installation tests](../tests/test_plugin_installation_lifecycle.py).
These are verification entry points, not a statement that all suites or real
plugin deployments were exercised in this documentation revision.
