import { describe, expect, it } from "vitest";
import type { MessageView } from "../app/models";
import { summarizeRunEdits } from "./run-edits";
import { projectEvents } from "../app/projection";

function editMsg(
  id: string,
  path: string,
  text: string,
  extra: Partial<MessageView> = {},
  editExtra: Partial<NonNullable<MessageView["edit"]>> = {},
): MessageView {
  return {
    id,
    role: "assistant",
    speaker: "gemini",
    time: "16:30",
    text,
    edit: { path, operation: "update", truncated: false, ...editExtra },
    ...extra,
  };
}

describe("summarizeRunEdits", () => {
  it('does not mistake an initial event preview without textOffset for a full diff', () => {
    const diff = '--- a/a.ts\n+++ b/a.ts\n@@ -0,0 +1,500 @@\n' + '+line\n'.repeat(500);
    const projected = projectEvents([{
      sequence: 5, run_id: 'r', type: 'file_change', at: 1000, content_length: diff.length,
      data: {path:'a.ts', operation:'update', truncated:false, text:diff.slice(0,2500)},
    }], {id:'s', name:'test', speaker:'test', kind:'agent', archived:false, status:'completed', model:''});
    expect(projected.messages[0].textOffset).toBeUndefined();
    expect(summarizeRunEdits(projected.messages)?.statsComplete).toBe(false);
  });
  it("returns null when a run has no file edits", () => {
    expect(
      summarizeRunEdits([
        { id: "m1", role: "assistant", speaker: "gemini", time: "16:30", text: "普通聊天回复" },
      ]),
    ).toBeNull();
  });

  it("aggregates files in first-seen order with honest diff line totals", () => {
    const diffA = "--- a/src/ui/app.css\n+++ b/src/ui/app.css\n@@ -1,2 +1,3 @@\n .a {}\n-.old {}\n+.new1 {}\n+.new2 {}";
    const diffB = "--- /dev/null\n+++ b/src/note.md\n@@ -0,0 +1,2 @@\n+# title\n+hello";
    const digest = summarizeRunEdits([
      editMsg("e1", "src/ui/app.css", diffA),
      editMsg("e2", "src/note.md", diffB, {}, { operation: "create" }),
    ]);
    expect(digest).not.toBeNull();
    expect(digest?.files.map(f => [f.dir, f.fileName, f.operation, f.added, f.removed])).toEqual([
      ["src/ui/", "app.css", "update", 2, 1],
      ["src/", "note.md", "create", 2, 0],
    ]);
    expect(digest).toMatchObject({ totalAdded: 4, totalRemoved: 1, statsComplete: true });
  });

  it("deduplicates repeated edits to the same file and keeps latestMessage", () => {
    const d1 = "--- a/a.ts\n+++ b/a.ts\n@@ -1 +1,2 @@\n x\n+y";
    const d2 = "--- a/a.ts\n+++ b/a.ts\n@@ -1,2 +1 @@\n x\n-y";
    const m1 = editMsg("e1", "a.ts", d1);
    const m2 = editMsg("e2", "a.ts", d2);
    const digest = summarizeRunEdits([m1, m2]);
    expect(digest?.files).toHaveLength(1);
    expect(digest?.files[0]).toMatchObject({
      path: "a.ts",
      dir: "",
      fileName: "a.ts",
      editCount: 2,
      added: 1,
      removed: 1,
      statsComplete: true,
      latestMessage: m2,
    });
  });

  it("does not fabricate totals when diff preview is truncated or unavailable", () => {
    const d1 = "--- a/a.ts\n+++ b/a.ts\n@@ -1 +1,2 @@\n x\n+y";
    const digest = summarizeRunEdits([
      editMsg("e1", "a.ts", d1),
      editMsg("e2", "b.ts", d1, { textOffset: 120 }),
      editMsg("e3", "c.ts", "", {}, { previewUnavailable: "binary" }),
    ]);
    expect(digest?.statsComplete).toBe(false);
    expect(digest?.files[0].statsComplete).toBe(true);
    expect(digest?.files[1].statsComplete).toBe(false);
    expect(digest?.files[2].statsComplete).toBe(false);
  });

  it('accumulates event counts for repeated edits even when previews are truncated or still paged', () => {
    const events = [ [40, 10], [3, 7] ].map(([add, del], i) => ({sequence:i+1, run_id:'r', type:'file_change', at:1000,
      content_length:9000, data:{path:'a.ts', operation:'update', truncated:!!i, text:'--- a/', added_lines:add, removed_lines:del}}));
    const {messages} = projectEvents(events, {id:'s', name:'test', speaker:'test', kind:'agent', archived:false, status:'completed', model:''});
    expect(summarizeRunEdits(messages)).toMatchObject({totalAdded:43,totalRemoved:17,statsComplete:true, files:[{editCount:2}]});
    const mixed = [...messages,editMsg('e3','a.ts','',{},{previewUnavailable:'binary'})];
    expect(summarizeRunEdits(mixed)).toMatchObject({totalAdded:43,totalRemoved:17,statsComplete:false, files:[{editCount:3}]});
  });
});
