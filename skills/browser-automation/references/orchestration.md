# Bounded frozen capture collection

Load the browser interface and this Skill before running capability_exec. Loading
inside the script is not supported. The following is code to adapt into capability_exec,
not a shell program. Replace FIRST_ARGS with an authorized first read. If the first
call is an already planned action, it happens ONCE; subsequent calls use only the
returned continuation. Do not wrap the whole script in a retry.

```js
const maxPages = 30, maxChars = 1000000;
let args = FIRST_ARGS;
const seen = new Set(), pages = [];
let chars = 0, capture = null;
for (let n = 0; n < maxPages; n++) {
  const result = await tools.call('browser_page', args);
  if (result.kind !== 'ok')
    return {ok:false, reason:'browser_failed', result, pages};
  const d = result.data;
  const identity = d.backend === 'managed' ? d.snapshot_id : null;
  if (capture && identity && capture !== identity)
    return {ok:false, reason:'capture_changed', pages};
  capture = capture || identity;
  const text = d.text || '';
  if (chars + text.length > maxChars)
    return {ok:false, reason:'character_budget', complete:false, pages,
            pending_page:d}; // preserve evidence; no action replay
  pages.push({text, candidates:d.candidates || [], elements:d.elements || []});
  chars += text.length;
  if (d.complete !== false)
    return {ok:true, complete:true, capture, pages};
  const next = d.continuation || result.continuation;
  if (!next || !next.cursor || seen.has(next.cursor))
    return {ok:false, reason:'missing_or_repeated_cursor', complete:false, pages};
  seen.add(next.cursor);
  args = {...next}; delete args.type;
}
return {ok:false, reason:'page_budget', complete:false, pages, continuation:args};
```

For selective returns, replace the pages accumulator with task-specific line/row
filters or store the collection in workspace and return counts plus the workspace
key. Always preserve whether the capture was consumed; filtering is not evidence
that a page has no other matches. Scroll is a NEW observation and must be a separate
decision, not used to implement frozen continuation. Independent reads can be
parallel; dependent clicks, selections, and page input must remain ordered.

Managed candidates contain safe public candidate_index/kind/title/url and sometimes
ref. They do not expose internal target signatures. Personal capture rows may carry
ref/role/name/value; absence of a field is not the same as false/null. Explicit
visual targeting still requires actual pixels, not a text filter or inferred location.
