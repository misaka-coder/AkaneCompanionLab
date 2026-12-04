<script setup lang="ts">
import { computed, reactive } from "vue";
import { parseDiff, type DiffSection } from "./diff";
const props = defineProps<{ text: string; sections?: DiffSection[]; truncated?: boolean }>();
const groups = computed(() => (props.sections || [{label:"",text:props.text}]).map(section =>
  ({...section,...parseDiff(section.text)})));
const opened = reactive<Record<string, boolean>>({});
const key = (group: number, path: string) => `${group}:${path}`;
function all(value: boolean) { groups.value.forEach((g, i) => g.files.forEach(f => { opened[key(i, f.path)] = value; })); }
</script>
<template>
  <div class="diff-content">
    <div v-if="groups.some(g => g.files.length)" class="diff-controls"><button class="text-button" @click="all(true)">展开全部</button><button class="text-button" @click="all(false)">折叠全部</button></div>
    <section v-for="(group, index) in groups" :key="index" class="diff-section">
      <h3 v-if="group.label" class="diff-section-title">{{ group.label }}<span>{{ group.files.length }} 个文件</span></h3>
      <details v-if="group.preamble" class="diff-preamble"><summary>工作区状态</summary><pre>{{ group.preamble }}</pre></details>
      <details v-for="(file, i) in group.files" :key="file.path" class="diff-file" :open="opened[key(index, file.path)] ?? i === 0"
        @toggle="opened[key(index, file.path)] = ($event.target as HTMLDetailsElement).open">
        <summary><span class="diff-file-path" :title="file.path">{{ file.path }}</span><span class="diff-add-count">+{{ file.added }}</span><span class="diff-remove-count">−{{ file.removed }}</span></summary>
        <div class="diff-file-scroll">
          <div class="diff-lines" role="table" :aria-label="`${file.path} 差异，旧行号与新行号`">
            <div v-for="(line, n) in file.lines" :key="n" class="diff-row" :class="line.kind" role="row">
              <span class="diff-line-number" role="cell">{{ line.old ?? '' }}</span><span class="diff-line-number" role="cell">{{ line.current ?? '' }}</span><span class="diff-sign" role="cell">{{ line.kind === 'added' ? '+' : line.kind === 'removed' ? '−' : '' }}</span><code role="cell">{{ line.text }}</code>
            </div>
          </div>
        </div>
      </details>
      <p v-if="!group.files.length && !group.preamble" class="muted">暂无差异。</p>
    </section>
    <p v-if="truncated" class="muted">差异已截取，增删数仅覆盖当前预览。</p>
  </div>
</template>
<style scoped>
/* V10 index.html:140–150 (.diff/.dh/table/td), mapped to the real diff DOM.
   Two line-number columns, disclosure state and bounded scroll are production contracts. */
.diff-content { min-width: 0; font: 12px/1.6 var(--mono, Consolas, monospace); color: var(--code-text, var(--text)); }
.diff-controls { display: flex; justify-content: flex-end; gap: 16px; padding: 0 4px 5px; }
.diff-section { margin-bottom: 12px; }
.diff-section-title { display: flex; align-items: center; gap: 12px; margin: 0; padding: 10px 12px; font-size: 12px; font-weight: 500; color: var(--muted); }
.diff-section-title span { margin-left: auto; font-size: 11px; color: var(--faint, var(--dim)); }
.diff-file { border: 1px solid var(--line-strong, var(--line)); border-radius: 11px; overflow: hidden; margin: 12px 0; background: var(--code-bg, var(--soft)); }
.diff-file > summary { display: flex; gap: 10px; align-items: center; padding: 7px 12px; font-size: 12px; border-bottom: 1px solid var(--line); background: var(--panel-strong, var(--surface)); cursor: pointer; }
.diff-file > summary::before { content: '›'; color: var(--faint, var(--dim)); }
.diff-file[open] > summary::before { content: '⌄'; }
.diff-file-path { min-width: 0; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: 12px var(--mono, Consolas, monospace); }
.diff-add-count, .diff-remove-count { font: 11.5px var(--mono, Consolas, monospace); }
.diff-add-count, .added .diff-sign { color: var(--diff-add-ink); }
.diff-remove-count, .removed .diff-sign { color: var(--diff-del-ink); }
.diff-file-scroll { max-height: 420px; overflow: auto; }
.diff-lines { display: table; border-collapse: collapse; width: max-content; min-width: 100%; font: 12px/1.6 var(--mono, Consolas, monospace); color: var(--code-text, var(--text)); }
.diff-row { display: table-row; }
.diff-row > * { display: table-cell; padding: 0 10px; white-space: pre; }
.diff-row code { width: 100%; font: inherit; color: inherit; }
.diff-line-number { width: 1%; min-width: 3.5em; padding: 0 8px; color: var(--faint, var(--dim)); text-align: right; user-select: none; border: 0; }
.diff-sign { user-select: none; }
.diff-content .added { color: var(--code-text, var(--text)); background: var(--diff-add-bg); }
.diff-content .removed { color: var(--code-text, var(--text)); background: var(--diff-del-bg); }
.diff-content .hunk, .diff-row.hunk > * { color: var(--blue, var(--accent)); background: var(--blue-soft, var(--accent-soft)); }
.diff-preamble { padding: 8px 12px; color: var(--muted); font-size: 11px; }
.diff-preamble summary { cursor: pointer; }
.diff-preamble pre { overflow: auto; max-height: 180px; }
</style>
