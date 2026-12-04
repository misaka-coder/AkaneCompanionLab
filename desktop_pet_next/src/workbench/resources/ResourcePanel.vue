<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import type { ResourceView } from "../app/models";
import Icon from "../ui/WorkbenchIcon.vue";
import RichText from "../ui/RichText.vue";
import CodeBlock from "../ui/CodeBlock.vue";
import DiffView from "./DiffView.vue";
import AttachmentPreview from './AttachmentPreview.vue';
import ImageViewer from "./ImageViewer.vue";
import { previewNotice } from './preview-notice';
const props = defineProps<{
  resources: ResourceView[];
  selectedId: string | null;
  demo?: boolean;
  fileError?: string;
  savedPath?: string;
  fileBusy?: boolean;
}>();
const emit = defineEmits<{
  select: [id: string];
  files: [];
  close: [];
  diff: [];
  file: [resource: ResourceView, action: string];
}>();
const tab = ref<"preview" | "files" | "changes">("preview");
const list = ref<HTMLElement>();
let listPosition = 0, listItem = '';
function selectFile(id: string) {
  listPosition = list.value?.scrollTop ?? 0;
  listItem = id;
  emit('select', id);
}
const running = ref(false),
  source = ref(false);
watch(tab, () => { running.value = false; });
const html = computed(
  () =>
    "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline' https:; style-src 'unsafe-inline' https:; img-src data: blob: https:; font-src https: data:; connect-src 'none'\">" +
    (shown.value?.content || ""),
);
const current = computed(() =>
  props.resources.find((r) => r.id === props.selectedId),
);
const diff = computed(() => props.resources.find((r) => r.kind === "diff"));
const shown = computed(() =>
  tab.value === "changes" ? diff.value : current.value,
);
watch(
  () => props.selectedId,
  () => {
    running.value = false;
    source.value = false;
    tab.value = !props.selectedId ? "files" : current.value?.kind === "diff" ? "changes" : "preview";
    if (tab.value === 'files') void nextTick(() => {
      if (!list.value) return;
      list.value.scrollTop = listPosition;
      Array.from(list.value.querySelectorAll('button')).find(b => b.dataset.id === listItem)?.focus({preventScroll: true});
    });
  },
  { immediate: true },
);
</script>
<template>
  <ImageViewer v-if="tab === 'preview' && shown?.kind === 'image'" :resource="shown" :demo="demo" :file-error="fileError" :file-busy="fileBusy" :saved-path="savedPath"
    @close="emit('close')" @file="(resource, action) => emit('file', resource, action)" />
  <aside v-else class="resource-panel" aria-label="资源面板">
    <header class="resource-tabs">
      <div role="tablist" aria-label="资源视图">
        <button
          role="tab"
          :aria-selected="tab === 'preview'"
          :disabled="!current || current.kind === 'diff'"
          @click="tab = 'preview'"
        >
          预览</button
        ><button
          role="tab"
          :aria-selected="tab === 'files'"
          @click="emit('files')"
        >
          文件<span>{{
            resources.filter((r) => r.kind !== "diff").length
          }}</span></button
        ><button
          role="tab"
          :aria-selected="tab === 'changes'"
          @click="
            tab = 'changes';
            if (!demo) emit('diff');
          "
        >
          改动
        </button>
      </div>
      <button
        class="icon-button"
        aria-label="关闭资源面板"
        @click="emit('close')"
      >
        <Icon name="close" :size="17" />
      </button>
    </header>
    <div v-if="tab === 'files'" ref="list" class="resource-file-list">
      <p class="muted">{{ demo ? "当前会话的示例资源" : "当前会话的材料" }}</p>
      <button
        v-for="resource in resources.filter((r) => r.kind !== 'diff')"
        :key="resource.id"
        :data-id="resource.id" @click="selectFile(resource.id)"
      >
        <Icon
          :name="
            resource.kind === 'image'
              ? 'image'
              : resource.kind === 'code'
                ? 'code'
                : 'file'
          "
        /><span
          ><strong>{{ resource.name }}</strong
          ><small>{{ resource.description }}</small></span
        ><Icon name="chevron" :size="14" />
      </button>
      <p v-if="!resources.some(r => r.kind !== 'diff')" class="panel-empty">此会话还没有文件。</p>
    </div>
    <template v-else-if="shown"
      ><div class="resource-heading">
        <Icon
          :name="shown.kind === 'image' ? 'image' : 'file'"
          :size="17"
        /><span :title="shown.path">{{ shown.name }}</span>
      </div>
      <div class="resource-actions" v-if="!demo && shown.kind !== 'diff'">
        <button class="text-button" :disabled="fileBusy" @click="emit('file', shown, 'save_as')">另存为…</button>
        <button class="text-button" :disabled="fileBusy" @click="emit('file', shown, 'open')">
          打开原文件
        </button>
        <button
          class="text-button"
          :disabled="fileBusy"
          @click="emit('file', shown, 'save_desktop')"
        >
          保存到桌面
        </button>
        <button
          v-if="shown.kind === 'markdown'"
          class="text-button"
          @click="source = !source"
        >
          {{ source ? "阅读" : "源码" }}
        </button>
      </div>
      <p v-if="shown.error" class="workbench-notice" role="alert">
        {{ previewNotice(shown.error) }}
      </p>
      <p v-if="fileError" class="workbench-notice" role="alert">{{ fileError }}</p>
      <p v-if="savedPath" class="muted" role="status" :title="savedPath">已保存 · <button class="text-button" :disabled="fileBusy" @click="emit('file', shown, 'reveal_saved')">打开所在位置</button></p>
      <p v-if="fileBusy" class="muted" role="status">正在处理原文件…</p>
      <p v-if="shown.truncated && shown.kind !== 'diff'" class="muted">
        预览已截取；完整内容请打开或保存原文件。
      </p>
      <div class="resource-content">
        <iframe
          v-if="shown.kind === 'html' && (demo || running)"
          :key="shown.id"
          :srcdoc="demo ? shown.content : html"
          :sandbox="demo ? '' : 'allow-scripts'"
          :title="demo ? '静态作品示例' : '隔离作品预览'"
        ></iframe>
        <div v-else-if="shown.kind === 'html'" class="panel-empty">
          <p>作品在独立沙盒中运行，不授予工作台权限。关闭面板会结束预览。</p>
          <button class="primary-button" @click="running = true">
            运行作品预览
          </button>
          <CodeBlock :text="shown.content" :path="shown.name" numbered />
        </div>
        <DiffView v-else-if="shown.kind === 'diff'" :text="shown.content" :sections="shown.diffSections" :truncated="shown.truncated" />
        <AttachmentPreview v-else-if="['audio','video','pdf','csv','unknown'].includes(shown.kind)" :key="shown.id" :resource="shown" />
        <RichText
          v-else-if="shown.kind === 'markdown' && !source"
          :text="shown.content"
        />
        <CodeBlock v-else :text="shown.content" :path="shown.name" numbered />
      </div>
      <footer class="resource-footer">
        <span :title="shown.path">{{ shown.path }}</span
        ><small>{{ shown.description }}</small>
      </footer></template
    >
    <div v-else class="panel-empty">
      <Icon name="file" :size="28" />
      <p>
        {{
          tab === "changes"
            ? "此会话还没有修改记录。"
            : "点击对话中的文件，在这里查看。"
        }}
      </p>
      <button
        v-if="resources.length"
        class="text-button"
        @click="tab = 'files'; emit('files')"
      >
        浏览会话文件
      </button>
    </div>
  </aside>
</template>
