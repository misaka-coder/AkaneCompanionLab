import { describe, expect, it } from "vitest";
import { parseDiff } from "./diff";

describe("unified diff display", () => {
  it("separates files and derives old/new numbers across hunks", () => {
    const result = parseDiff('diff --git a/one.py b/one.py\n--- a/one.py\n+++ b/one.py\n@@ -12,2 +12,3 @@ code\n same\n-old\n+new\n+extra\n@@ -30 +31 @@\n-old tail\n+tail\ndiff --git a/two.ts b/two.ts\nnew file mode 100644\n--- /dev/null\n+++ b/two.ts\n@@ -0,0 +1 @@\n+created\n');
    expect(result.files.map(f=>[f.path,f.added,f.removed])).toEqual([["one.py",3,2],["two.ts",1,0]]);
    expect(result.files[0].lines.filter(l=>l.kind==='added').map(l=>[l.old,l.current])).toEqual([[undefined,13],[undefined,14],[undefined,31]]);
    expect(result.files[0].lines.find(l=>l.kind==='context')).toMatchObject({old:12,current:12});
  });
  it("keeps deletion, rename, quoted Unicode and newline markers honest", () => {
    const deleted=parseDiff('--- a/old.py\n+++ /dev/null\n@@ -4 +0,0 @@\n-gone\n\\ No newline at end of file\n').files[0];
    expect(deleted.path).toBe('old.py');
    expect(deleted.lines[1]).toMatchObject({kind:'removed',old:4});
    expect(deleted.lines[1].current).toBeUndefined();
    expect(deleted.lines[2]).toMatchObject({kind:'meta'});
    expect(parseDiff('diff --git a/old b/new\nsimilarity index 100%\nrename from old\nrename to new').files[0].path).toBe('new');
    expect(parseDiff('--- "a/中文 名称.py"\n+++ "b/中文 名称.py"\n@@ -1 +1 @@\n-a\n+b').files[0].path).toBe('中文 名称.py');
  });
  it("does not invent line numbers for status, binary files or truncated headers", () => {
    expect(parseDiff('?? new.html').files).toEqual([]);
    const binary=parseDiff('diff --git a/pic.png b/pic.png\nBinary files differ').files[0];
    expect(binary.lines[0]).toEqual({kind:'meta',text:'Binary files differ'});
    expect(parseDiff('--- a/x\n+++ b/x\n@@ -12').files[0].lines[0].old).toBeUndefined();
  });
});
