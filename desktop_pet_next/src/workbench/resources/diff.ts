/** Unified diff is a display format, never a source of task ownership. */
export interface DiffLine {
  kind: "context" | "added" | "removed" | "hunk" | "meta";
  text: string;
  old?: number;
  current?: number;
}
export interface DiffFile {
  path: string;
  added: number;
  removed: number;
  lines: DiffLine[];
}
export interface DiffSection { label: string; text: string }

function sourcePath(value: string): string {
  let path = value.split("\t")[0];
  if (path.startsWith('"')) {
    try { path = JSON.parse(path); } catch { /* Keep an unfamiliar Git path literal. */ }
  }
  return path.replace(/^[ab]\//, "");
}

export function parseDiff(text: string): { files: DiffFile[]; preamble: string } {
  const files: DiffFile[] = [], preamble: string[] = [];
  let file: DiffFile | undefined, old = 0, current = 0, inHunk = false;
  function create(path = "文件改动") {
    file = { path, added: 0, removed: 0, lines: [] };
    files.push(file);
    inHunk = false;
    return file;
  }
  for (const line of text.replace(/\r\n/g, "\n").split("\n")) {
    if (line.startsWith("diff --git ")) {
      const match = line.match(/ b\/(.+)$/);
      create(match ? sourcePath(match[1]) : "文件改动");
      continue;
    }
    if (!inHunk && line.startsWith("--- ")) {
      if (!file) create();
      const path = sourcePath(line.slice(4));
      if (path !== "/dev/null") file!.path = path;
      continue;
    }
    if (!inHunk && line.startsWith("+++ ")) {
      if (!file) create();
      const path = sourcePath(line.slice(4));
      if (path !== "/dev/null") file!.path = path;
      continue;
    }
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) {
      if (!file) create();
      old = Number(hunk[1]); current = Number(hunk[2]); inHunk = true;
      file!.lines.push({kind:"hunk",text:line});
      continue;
    }
    if (!file) { if (line) preamble.push(line); continue; }
    if (inHunk && line.startsWith("+")) {
      file.lines.push({kind:"added",text:line.slice(1),current:current++}); file.added++;
    } else if (inHunk && line.startsWith("-")) {
      file.lines.push({kind:"removed",text:line.slice(1),old:old++}); file.removed++;
    } else if (inHunk && line.startsWith(" ")) {
      file.lines.push({kind:"context",text:line.slice(1),old:old++,current:current++});
    } else if (line) {
      if (line.startsWith("rename to ")) file.path = sourcePath(line.slice(10));
      file.lines.push({kind:"meta",text:line});
    }
  }
  return {files,preamble:preamble.join("\n")};
}
