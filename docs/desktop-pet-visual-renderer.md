# Desktop Pet Visual Renderer

Current owner: [desktop map](../desktop_pet_next/README.md), [renderer implementation](../desktop_pet_next/src/visual-renderer.js), and [resting portraits / dated acceptance](desktop_pet_resting_portraits_v1.md). This page describes the main pet adapter, not the independent mesh trial or a completed Live2D integration.

Akane Next currently renders static portrait images, but the desktop pet should not depend on static PNGs forever. The renderer boundary is intentionally thin:

- Dialogue, tools, music, voice, and desktop context continue to decide `emotion` and `motion`.
- `desktop_pet_next/src/visual-renderer.js` translates those decisions into the current visual implementation.
- Today the implementation is `static_portrait`: set the portrait image and CSS motion.
- A future Live2D implementation should keep the same public calls and swap the internals.

## Current Adapter Contract

The main window uses:

- `setCharacterLabel(name)`: update alt/title/accessibility labels.
- `setExpression(entry, { force })`: show the resolved expression entry.
- `setMotion(motion, { restart })`: apply a supported motion such as `idle`, `thinking`, `speaking`, `click`, or the drag/throw states; unknown values fall back to `idle`.
- `setLayout(layout)`: apply portrait/bubble layout; idle overlays share the portrait transform.
- `setMusicMotion` / `syncIdleAnimation`: update the existing blink/music animation controller, subject to its idle permission and lifecycle.
- `clearExpression()` / `dispose()`: invalidate pending image loads and release preview/animation state.
- `getStatus()`: expose the active renderer mode to settings snapshots and diagnostics.

`setExpression` preloads asynchronously: a newer selection, clear or dispose invalidates the old completion; a failed replacement preserves the last good portrait and reports the error. Calling the method is not proof that the new image has loaded or appeared in a native window.

The renderer status currently reports `live2dReady: false`. `setRendererMode("live2d")` only selects `live2d_pending`: no SDK, model loading, or lip-sync path is active in this adapter.

## Future Live2D Shape

This is an unimplemented metadata proposal, not fields guaranteed to be loaded today. When Live2D becomes a real target, prefer adding fields to the Creator Kit character metadata instead of hardcoding paths in the shell. A likely shape:

```json
{
  "appearance": {
    "renderer": {
      "mode": "live2d",
      "model3_path": "assets/live2d/model.model3.json",
      "expression_map": {
        "开心": "expressions/happy.exp3.json"
      },
      "motion_map": {
        "idle": "motions/idle.motion3.json",
        "speaking": "motions/talk.motion3.json"
      },
      "lip_sync": true
    }
  }
}
```

The design rule is to keep model/resource emotion and motion semantics separate from the rendering backend. Today they become portrait images and CSS motion; Live2D expressions, models and lip-sync above remain a future design. Formal conversation bootstrap/history and request wiring are maintained in the desktop map, not defined by this renderer page.

## Verification

From `desktop_pet_next/`, `node scripts/visual-renderer-smoke.mjs` checks stale loads, outfit identity, failure/retry, clear/dispose, layout reset and bubble hit-region collection using isolated image/native substitutes. Resting/alpha/blink tests are listed in the linked portrait guide. These checks do not prove live Windows click-through, installed character assets, real audio playback or Live2D readiness. `tests/test_desktop_pet_frontend_contract.py` also reads this document directly; retain this path unless that actual consumer is intentionally migrated.
