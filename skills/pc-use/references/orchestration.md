# Read-only orchestration patterns

Adapt these into capability_exec after loading the tools outside the program. These
are not shell scripts and never change the active window or send input by themselves.

## Live window enumeration

```js
const windows = new Map(), offsets = new Set();
let offset = 0, done = false;
for (let n = 0; n < 20; n++) {
  if (offsets.has(offset)) break;
  offsets.add(offset);
  const r = await tools.call('computer_use', {action:'list_windows', offset, limit:50});
  if (r.kind !== 'ok') return {ok:false, result:r};
  for (const w of r.data.windows || []) windows.set(w.window_id, w);
  if (r.data.next_offset == null) { done = true; break; }
  offset = r.data.next_offset;
}
return {ok:true, live:true, pagination_finished:done, windows:[...windows.values()]};
```

Even pagination_finished=true means only that the last live page has no next offset.
Windows may be added/removed between pages. Obtain device_epoch from a returned page
and select the actual task target explicitly; titles are not stable IDs.

## Bounded UIA waiting

Start from a real selected context_ref, never a fabricated or historical alias:

```js
let context = CURRENT_CONTEXT_REF;
for (let attempt = 0; attempt < 5; attempt++) {
  const r = await tools.call('computer_use',
    {action:'observe', context_ref:context, mode:'text', wait_ms:1000});
  if (r.kind !== 'ok') return {ok:false, result:r};
  const d = r.data;
  context = d.context_ref || context;
  const rows = (d.elements || []).filter(e => (e.name || '').includes('Ready'));
  if (rows.length) return {ok:true, context_ref:context, rows,
                           text_complete:d.text_complete};
}
return {ok:false, reason:'condition_not_observed', context_ref:context};
```

Matching a name is read evidence, not authorization or a unique input target. UIA
may be incomplete; condition_not_observed must not be reported as a conclusive
absence. If a scene requires vision, stop and inspect the attached pixels instead
of extending this predicate into guessed coordinates. Repeating observations is
different from repeating an uncertain input. Cross-session contention and explicit
stops should return to the model, not be retried by this loop.
