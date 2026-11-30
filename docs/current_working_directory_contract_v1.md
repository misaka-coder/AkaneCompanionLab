# Current Working Directory Contract V1

Current host guide for coding-tool coordinates. Project identity and ownership
belong to [project workspaces](../companion_v01/project_workspaces/README.md);
processes and staged resources belong to [execution](../companion_v01/execution/README.md).
A directory is a coordinate, not a filesystem permission grant or an OS sandbox.

## Select a project

- New project: `manage_project_workspace(action=create, display_name=...)` creates
  a managed directory and selects it.
- Existing host directory: confirm the actual absolute directory first, then
  `manage_project_workspace(action=open, path=...)` registers it without copying
  source files and selects it. Protected or runtime-managed roots are rejected.
- Registered project: `manage_project_workspace(action=select, workspace_id=...)`.
- Inspect or leave the selection: `action=current` or `action=close`.

The catalog and selection are persisted, with no TTL. Visibility and selection
are scoped by verified identity, not by paths inferred from ordinary messages.
QQ group members share the group's selection, not each other's private catalog
or execution permissions. A working Agent has a stable-ID selection independent
of the parent; trusted owner-private aliases follow the existing shared scope.
See the [identity rules](../companion_v01/project_workspaces/README.md#identity).
`current` clears an inaccessible, archived or missing selection rather than
pretending the old project remains available. `close` changes only the default;
it neither deletes files, archives a project, revokes grants nor stops processes.

## Resolve one invocation

| Tool or mode | Effective location |
| --- | --- |
| `project_inspect`, `write_file`, `edit`, `apply_patch` with location omitted | Current selected project, otherwise the execution root for this context |
| Source tools with `workspace_id` | That visible active registered project, without changing selection |
| Source tools with `cwd` | Provider-resolved relative directory, authorized alias or existing absolute host directory |
| `project_inspect`, `write_file` or `edit` with absolute `path` | The actual target's parent/root as appropriate, without registration |
| `run_command` without resource declarations or explicit `cwd` | Current selected project, otherwise this context's execution root |
| `run_command` with `input_resources` | An isolated per-run staging directory; explicit `cwd` is rejected |
| `run_command` with only `output_globs`, no explicit `cwd` | Selected project or already bound context root when present; otherwise a fresh per-run resource directory |
| `run_command` with `output_globs` and explicit `cwd` | Authorized execution-root or registered-project directory; output authorization is checked separately |

Source tools reject `workspace_id` together with `cwd`, and reject an absolute
`path` together with either location selector. `run_command` takes `cwd`, not
`workspace_id`. Patch section paths stay relative to the resolved operation root.
Explicit locations override only that invocation. An absolute
execution cwd can be usable without project registration, but declaring outputs
there does not bypass registered-output-root checks.

`alias:project[/suffix]` resolves through the current active selection; a
host-bound project needs provider mount support. Invalid aliases, absent roots
or unsupported mounts return their real failure, not a silent fallback.
Registration is optional for direct source operations; missing group catalog
identity does not itself prohibit use of the trusted execution root. Normal
actor, capability and OS checks still apply. Full path and output rules are in
the [workspace map](../companion_v01/project_workspaces/README.md#paths) and
[resource handoff](../companion_v01/execution/docs/resources.md).

New defaulted calls use the current selection, not an earlier prompt snapshot.
An explicit task execution scope remains bound, and an Agent without a selected
project uses its own execution root rather than following the parent's later
selection. Already admitted processes are not relocated by `select` or `close`.
Source-read continuations and next-range calls bind the original resolved root;
continue the returned call instead of reconstructing it against a new project.

## Prompt, history and delivery

Request-time execution facts report `working_directory`, project label and
existing `workspace_id` separately from the stable persona prefix. Location
resolution failures may report `execution_coordinates: unavailable`; they must
not invent a different successful coordinate. Successful source/command receipts
report their actual `effective_cwd`; inspect that fact when resolving ambiguity.
The coordinate text changes with actual selection, visibility and directory
availability, not merely with explicit project actions. It does not expose
runtime database, cache or private log locations as coding coordinates.

Tool history uses the existing trace and MemCore pipeline; project selection
does not create another compression or task/material workspace implementation.
Source writes do not create material handles. Declared changed outputs can be
registered as `gen_*`, but process completion, artifact registration and actual
channel delivery are separate facts; registration alone does not send a file.

## Release plugin reference

When the release contains `examples/plugins`, `alias:akane-sdk` points there.
It is a public-example reference coordinate, not the selected project or a
permission grant, and generic coding prompts do not advertise it. The
plugin-development Skill can disclose it for plugin work. Current plugin imports
use the public [`akane_plugin` SDK](../akane_plugin/README.md), not host-source
`companion_v01.plugin_api` as a new-plugin contract. The latter remains only a
legacy compatibility entry; installed SDK and host versions still need to match.
A plugin process's own directory is not automatically the caller's project.

## Verify changes

Use temporary fixtures, not existing user projects: [project selection and
source tools](../tests/test_project_workspace.py), [location and continuation
consistency](../tests/test_project_location_consistency.py), [execution prompt
and permissions](../tests/test_execution_wiring.py), [resource modes](../tests/test_execution_resources.py)
and [release reference alias](../tests/test_execution_provider_config.py).
New-call versus admitted-task pinning also has [default-cwd behavior tests](../tests/test_project_default_cwd.py).
These deterministic checks do not establish real desktop picker, cross-platform
filesystem, external plugin, QQ or end-user delivery acceptance.
