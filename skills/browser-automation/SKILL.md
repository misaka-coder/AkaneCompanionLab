---
name: browser-automation
description: Operate managed browser pages or the owner's connected personal Chrome with browser_page; read frozen captures, target observed controls, handle tabs, and compose bounded browser workflows. Not for general web search or arbitrary page JavaScript.
metadata:
  required_tools:
    - browser_page
---

# Browser automation

Use the existing browser authorization and observation pipeline. Direct browser_page
calls remain valid; capability_exec is optional orchestration, not a new permission.

## Choose a backend and observe

- Managed is the default and owns its own page. Use navigate/current/snapshot;
  read_text is evidence text, elements/snapshot provide refs, screenshot provides pixels.
- To preview a static page in the current registered project, use managed
  `navigate(project_path="index.html")` instead of a URL, `file://`, or a localhost server.
  Relative CSS, JS, images and other supported local assets load on a page-only origin.
  This is not a dev server or a way to open host paths in personal Chrome.
- Personal Chrome: connect once, retain browser_session_id and device_epoch, list_tabs,
  and select an actual tab. Create task tabs with new_tab(url, request_key). After an
  uncertain create, query status with the same key; never retry under a different key.
  Close only tabs confirmed owned by this browser session. A popup is not automatically
  selected or owned. disconnect leaves Chrome running.
- Switching personal Chrome and computer_use controllers requires handoff and a fresh
  observation. Never reuse references or coordinates across controllers.
- Backend scope: managed supports full DOM controls (hover, select_option, set_checked,
  upload, run_actions, download_status, frame/dialog options, and selector/ref/candidate_index/coordinate
  targeting). personal_chrome supports core read/navigate/tab/scroll/click/fill/press/status
  actions only; click/fill require AX ref (not selector/candidate_index/coordinate), and
  scroll/click/fill/press require observation_id.

## Read, filter, then act

- Direct calls retain their readable presentation. In capability_exec, check each
  ToolCallResult.kind/status/error before reading .data. Text is .data.text;
  managed link candidates are .data.candidates; personal AX rows are .data.elements.
  Do not parse headers, model_feedback, or formatted AX lines into fabricated rows.
- When complete is false, follow the returned continuation exactly, removing only
  type for tools.call('browser_page', args). This reads the SAME frozen capture;
  it does not click, scroll, refresh, or acquire a newer observation. Keep session
  tokens for personal continuations. Complete means the capture pages are consumed,
  not that every DOM node or all website content was captured.
- Filter structured rows or captured text and return only the required findings.
  Keep large capture data in workspace if needed across scripts; do not return full
  internal receipts. Bound pages/characters and detect repeated cursors.
- Click/fill/press (and personal Chrome scroll) must bind the target to observed observation_id
  (managed coordinate clicks may bind with screenshot_id + CSS viewport coordinates). A candidate_index
  belongs to that observation. Controls must be chosen from actual evidence.
- After a change, use its returned observation if usable; otherwise observe again.
  For managed keyboard input, `press` without timing is a short press. For example,
  `key="ArrowRight", hold_ms=400, tap_key="Space"` holds Right, taps Space halfway,
  then releases Right in the same action. Bind the observed focus or target as usual;
  omit tap_key for a hold alone (1–2000 ms). Nothing stays held across calls.
  run_actions is at most six already planned steps in one document/frame, not a way
  to guess future page states. Stop at navigation, popup, dialog, or incomplete evidence.

## Failures, downloads, and completion

- action_state and observation_state are independent. executed means input was sent;
  unknown means the effect is uncertain. Failed post-action observation does NOT mean
  the action can be repeated. Inspect the new scene/status; replan only remaining work.
- An error ToolCallResult can retain factual .data: preserve it along with .error.
  Do not call a failed query an empty page. On expired capture, observe again rather
  than restarting the original click. Dialog acceptance needs existing authorization.
- Downloads have separate progress and registration. Use download_status and the exact
  returned attachment/artifact handle. Registration does not deliver a file; send_file
  requires the current channel's authorization and a real handle.
- Conclude only from observed effects; an accepted click or completed script alone is
  not proof of the requested end state.

## On-demand helpers

- For multi-page capture collection or conditional scripts, read
  `references/orchestration.md`. It explains the bounded JS template and its stop states.
- `scripts/filter_capture.py` is a pure local JSON filter, not a browser controller.
  Load the resource for its actual execution_cwd/execution_path; run with run_command:
  `python <execution_path> --input <saved-data.json> --contains <literal> --limit 30`.
  Input is saved .data (one page or a pages array); output has matching lines and
  structured candidates/elements, with incomplete evidence explicitly marked.
  Nonzero exit is invalid input, not a browser result. It never calls a browser or
  evaluates page text as code. Do not guess a host path or add network/CLI bypasses.
