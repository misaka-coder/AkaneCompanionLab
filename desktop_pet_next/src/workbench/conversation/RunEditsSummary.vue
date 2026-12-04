<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from "vue";
import type { MessageView } from "../app/models";
import DiffView from "../resources/DiffView.vue";
import Icon from "../ui/WorkbenchIcon.vue";
import type { RunEditFileEntry, RunEditsDigest } from "./run-edits";
import { needsNextPage, pageMarker } from "./message-paging";

const props = defineProps<{ digest: RunEditsDigest }>();
const emit = defineEmits<{ textMore: [MessageView] }>();

const open = ref(false);
const showAll = ref(false);
const expandedFiles = reactive<Record<string, boolean>>({});
const INITIAL_LIMIT = 4;

const visibleFiles = computed(() =>
  showAll.value ? props.digest.files : props.digest.files.slice(0, INITIAL_LIMIT),
);
const hiddenCount = computed(() =>
  Math.max(0, props.digest.files.length - visibleFiles.value.length),
);

function opLabel(operation: RunEditFileEntry["operation"]): string {
  if (operation === "create") return "新建";
  if (operation === "delete") return "删除";
  if (operation === "rename") return "重命名";
  return "";
}

function toggleFile(entry: RunEditFileEntry) {
  expandedFiles[entry.path] = !expandedFiles[entry.path];
}
const requestedPages = new Map<string, string>();
watch(() => visibleFiles.value.map(entry => {
  const message = entry.latestMessage;
  return { message, wanted: open.value && needsNextPage(message, {editOpen: !!expandedFiles[entry.path]}), marker: pageMarker(message) };
}), pages => {
  for (const {message, wanted, marker} of pages) {
    if (!wanted || requestedPages.get(message.id) === marker) continue;
    requestedPages.set(message.id, marker);
    void nextTick(() => {
      if (open.value && needsNextPage(message, {editOpen: !!expandedFiles[message.edit!.path]})) emit('textMore', message);
    });
  }
}, {immediate: true});
</script>

<template>
  <details class="run-edits-note" :open="open">
    <summary @click.prevent="open = !open">
      <Icon name="file" :size="14" class="run-edits-icon" />
      <span class="run-edits-title">修改了 {{ digest.files.length }} 个文件</span>
      <span v-if="digest.totalAdded || digest.totalRemoved" class="run-edits-totals" title="有记录的各次编辑累计行数，不是工作区净差异">
        <span v-if="!digest.statsComplete">已统计</span>
        <span v-if="digest.totalAdded" class="diff-stat-add">+{{ digest.totalAdded }}</span>
        <span v-if="digest.totalRemoved" class="diff-stat-del">-{{ digest.totalRemoved }}</span>
      </span>
      <span class="run-edits-spacer"></span>
      <span class="run-edits-toggle">{{ open ? '收起' : '查看明细' }}<Icon name="chevron" :size="13" /></span>
    </summary>
    <div v-if="open" class="run-edits-list">
      <details
        v-for="entry in visibleFiles"
        :key="entry.path"
        class="run-edit-row"
        :open="Boolean(expandedFiles[entry.path])"
      >
        <summary @click.prevent="toggleFile(entry)" :title="entry.path">
          <span v-if="opLabel(entry.operation)" class="run-edit-op" :class="`op-${entry.operation}`">{{ opLabel(entry.operation) }}</span>
          <span class="run-edit-path">
            <span v-if="entry.dir" class="run-edit-dir">{{ entry.dir }}</span><span class="run-edit-name">{{ entry.fileName }}</span>
          </span>
          <span v-if="entry.editCount > 1" class="run-edit-repeat" :title="`本次共修改 ${entry.editCount} 次`">×{{ entry.editCount }}</span>
          <span class="run-edit-metrics" title="各次编辑累计行数；展开显示最近一次差异">
            <template v-if="entry.added || entry.removed">
              <span v-if="!entry.statsComplete">已统计</span>
              <span v-if="entry.added" class="diff-stat-add">+{{ entry.added }}</span>
              <span v-if="entry.removed" class="diff-stat-del">-{{ entry.removed }}</span>
            </template>
            <span v-else class="run-edit-check">查看</span>
          </span>
          <Icon name="chevron" :size="12" class="run-edit-chevron" />
        </summary>
        <div v-if="expandedFiles[entry.path]" class="run-edit-detail">
          <p v-if="entry.editCount > 1" class="run-edit-hint">本次共修改 {{ entry.editCount }} 次，行数为各次累计，以下展示最近一次变更。</p>
          <p v-if="entry.latestMessage.textLoading" class="run-edit-hint">正在读取完整改动…</p>
          <p v-else-if="entry.latestMessage.textError" class="run-edit-hint error" role="alert">{{ entry.latestMessage.textError }} <button type="button" class="text-button" @click="emit('textMore', entry.latestMessage)">重试读取差异</button></p>
          <DiffView v-if="entry.latestMessage.text.trim()" :text="entry.latestMessage.text" :truncated="entry.latestMessage.edit?.truncated || (entry.latestMessage.textTotal || 0) > entry.latestMessage.text.length" />
          <p v-else-if="!entry.latestMessage.textLoading" class="run-edit-hint">暂无行内预览，可在右侧「手边 · 改动」查看完整文件变化。</p>
        </div>
      </details>
      <button v-if="hiddenCount > 0" type="button" class="run-edits-more quiet-button" @click="showAll = true">
        还有 {{ hiddenCount }} 个文件 <Icon name="chevron" :size="12" />
      </button>
    </div>
  </details>
</template>
