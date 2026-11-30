---
name: coding-project
description: Build, change, or debug programs, scripts, games, and interactive web apps that need runtime verification.
metadata:
  required_tools:
    - project_inspect
    - write_file
    - apply_patch
    - run_command
    - read_task_output
    - cancel_task
---

# Coding Project Workflow

Complete the requested program or change in real files. Let the user's requirements,
repository conventions, and runtime evidence guide technical decisions.

## Locate the project

- Use the task directory supplied by the host or confirmed by tool output. Read the
  applicable `AGENTS.md` and the project's development entry points.
- `project_inspect`, `write_file`, `apply_patch`, and `run_command` share the current
  working directory when `cwd`/`workspace_id` is omitted. An explicit `cwd` applies to
  one call. Project registration is optional: `manage_project_workspace`, when available,
  can create, open, or select a persistent named project and set the current directory.
  `workspace:/` addresses reading materials; source tools use the execution directory.
- Reuse the project's package manager, environment, and lock files. Install needed
  dependencies within the task's scope, using the package manager's shared cache.
  Use project-local runtime isolation when versions need to differ.

## Inspect and edit

- Use `project_inspect` for relevant source and revisions, and Shell for version-control
  queries. Check actual interfaces and call sites before writing code or test fixtures.
- Apply the shared batching rule to repeated uses of the same tool: submit reads of
  known independent files, or edits to different non-conflicting files, together with
  separate arguments for each call. Keep dependent or conflicting edits sequential.
- Use `write_file` to create or fully replace a file, `edit` for one literal
  `old_string` → `new_string` replacement in an existing file, and `apply_patch`
  for multi-file or structural changes. Tool definitions provide syntax and path rules.
  After a rejected edit, use its `reason`, location, and source context to correct it;
  refresh the affected region and revision when the file has changed.
- Shell generation is useful for mechanical changes; inspect the resulting diff.
  Keep each change focused on the requested behavior and preserve existing user work.
- For substantial tasks, track outstanding requested outcomes and finish each coherent
  change with its relevant verification before moving on.

## Run commands and inspect results

- Use the host's actual platform, Shell, and available toolchain. In a sequence of
  dependent commands, stop on failure: use `&&` or explicit status checks on POSIX/cmd;
  in PowerShell, set `$ErrorActionPreference = "Stop"` for cmdlets and check
  `$LASTEXITCODE` after native programs.
- For a long build or test, use `read_task_output` with the returned `task_ref` and a
  suitable `wait_seconds`. Read the summary with `output_view="tail"`, locate a failure
  with `"search"`, and inspect nearby lines with `"range"`.
- Use the reported status, exit code, and failure output to choose the next action.
  Fix the identified cause and rerun the affected check.

## Verify and deliver

- Test the changed behavior with the nearest existing test or a focused smoke check.
  Expand coverage when a relevant failure or an actual dependency impact calls for it.
  Once the relevant checks pass, move on to the next change or delivery.
- For layout or interaction changes, exercise the affected screen in a browser. Start
  with the installed browser's default graphics acceleration; use software rendering
  to investigate an observed GPU/WebGL issue or when requested.
- Track the temporary pages, browser instances, preview servers, and processes you
  create. Reuse them within a check and close them in `finally` when that check ends,
  including failure or cancellation. Preserve the user's own browser and previews
  they asked to keep. Investigate a crashed preview before relaunching it.
- When automated tests are requested, deliver runnable test files and their actual
  results. Report the completed behavior, changed files, relevant checks, and anything
  that remains unverified.
