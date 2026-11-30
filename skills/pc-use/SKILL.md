---
name: pc-use
description: Observe and control the owner's desktop windows with computer_use; select windows, interpret raw UIA and screenshots, plan short action batches, and recover incomplete workflows. Use for real desktop interaction, not general shell or browser automation.
metadata:
  required_tools:
    - computer_use
---

# PC Use

Reuse computer_use and its existing permissions, approvals, control ownership, and
stop handling. Direct calls work without capability_exec. Follow a user-imposed
pure computer_use scope; do not silently substitute shell automation.

## Select and observe

1. list_windows, then select_window with an actual window_id and device_epoch.
   Offset pages re-enumerate live windows; deduplicate window_id, bound reads, and do
   not claim a frozen or exhaustive list while windows can change.
2. Prefer the returned context_ref. It binds a fixed window/session/observation and
   screenshot, never the latest scene. Do not mix it with the four explicit reference
   fields. Use the actual newer context_ref after an action or observe.
3. visual provides pixels; text/hybrid provide UIA. If the action already returns
   usable evidence, continue from it rather than taking redundant screenshots.
   observe(wait_ms=1000) can wait for loading, with bounded retries and fresh references.
4. Program .data.elements is raw UIA object rows, not the direct model presentation's
   columns-v1 table. Missing/null/false differ. Check text_complete, ax_status,
   focus_evidence, and per-field completeness before concluding something is absent.
   read_element returns read-only detail; it does not create new input references.

## Input and short workflows

- Use only actually viewed screenshot pixels for visual targeting. Coordinates are
  relative to that screenshot's upper-left corner; cropped/scaled images retain their
  own coordinate bounds. Metadata or a text filter is not pixel evidence.
- element_id requires a stable actionable identity. Missing/stable_identity=false
  means read-only UIA evidence, not a reason to forbid authorized screenshot control.
- click/scroll: either element_id or screenshot coordinates. context_ref supplies
  the screenshot binding; explicit references require screenshot_id for coordinates.
- type_text acts on current focus, not element_id; verify editor and recipient first.
  type_text/set_value are single-line; use press_key for Enter/Tab. set_value requires
  ValuePattern; set_checked sets a desired state; drag stays within one window.
- run_actions handles at most six already planned visual actions. run_steps supports
  at most twelve steps with explicit expect checks and unique current targets.
  Do not parallelize dependent input or guess controls after an unobserved transition.
- paused/awaiting_approval: resolve the actual cause, then resume_steps checks the
  remaining workflow. Replan changed scenes; do not restart the completed prefix.

## Recovery and confirmation

- Read action_state independently of observation_state. executed is sent input;
  unknown is uncertain input. A screenshot failure does not undo either. Inspect
  status/observe and replan remaining work; never blindly replay an unknown action.
- Follow reason/next_action/recovery_hint. desktop_busy/other-session ownership is
  not proof that the user moved the mouse. Respect retry_after_ms, do not spin.
- User activity calls for observation/waiting, not a control fight. Explicit stop or
  disabled input requires the user to restore it locally; models cannot grant access.
- Use manage_window for restore/minimize/activate/move; desktop_x/desktop_y for move
  are desktop coordinates, not screenshot coordinates. Treat occluder as evidence.
  launch_app accepts known aliases or an actual exe path, not shell commands.
- Handoff before changing to personal browser control; reacquire and reobserve there.
- Completed workflows and workflow_kind=verified_steps only establish input or expect facts. Verify the
  user's end state. Send attempts, delivery evidence, and actual receipt are distinct.

## Program helpers

When using capability_exec, first load the interfaces outside the script. Check
kind/status/error, then use .data and its fresh context_ref. Preserve error .data
as evidence. For bounded live enumeration and read-only waiting, load
`references/orchestration.md`; do not add a second action DSL or approval list.

`scripts/filter_elements.py` filters saved .data.elements without controlling the
device. Load the resource for its execution_cwd/execution_path, then run_command:
`python <execution_path> --input <saved-data.json> --contains <literal> --limit 30`.
It returns matching object rows and evidence completeness. Exit 2 is invalid input;
it cannot authorize input or certify an element as actionable. No script may parse
model presentation to synthesize a context_ref or element_id.
