<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import Icon from "../ui/WorkbenchIcon.vue";
import ProjectFields from "./ProjectFields.vue";
import type { ProjectChoice, ProjectOption } from "../app/models";
const props = defineProps<{
  open: boolean;
  mode: "create" | "rename" | "project";
  name: string;
  projects?: ProjectOption[];
  loading?: boolean;
  busy?: boolean;
  project?: ProjectChoice;
  runningDirectory?: string | null;
  error?: string;
}>();
const emit = defineEmits<{ close: []; save: [name: string, project: ProjectChoice] }>();
const dialog = ref<HTMLDialogElement>();
const input = ref<HTMLInputElement>();
const name = ref("");
const choice = ref<ProjectChoice>({});
watch(
  () => props.open,
  async (open) => {
    if (!open) {
      dialog.value?.close();
      return;
    }
    name.value = props.name;
    choice.value = {...props.project};
    await nextTick();
    dialog.value?.showModal();
    input.value?.focus();
    input.value?.select();
  },
);
</script>
<template>
  <dialog
    ref="dialog"
    class="session-dialog"
    aria-labelledby="session-dialog-title"
    @cancel.prevent="emit('close')"
  >
    <form @submit.prevent="!busy && (mode === 'project' || name.trim()) && emit('save', name.trim(), choice)">
      <div class="dialog-heading">
        <h2 id="session-dialog-title">
          {{ mode === "create" ? "新建工作会话" : mode === 'project' ? '会话项目' : "重命名会话" }}
        </h2>
        <button
          type="button"
          class="icon-button"
          aria-label="关闭"
          @click="emit('close')"
        >
          <Icon name="close" />
        </button>
      </div>
      <template v-if="mode !== 'project'">
      <label for="session-name">会话名称</label
      ><input
        id="session-name"
        ref="input"
        v-model="name"
        maxlength="80"
        placeholder="例如：场景开发、代码整理"
        required
      />
      </template>
      <ProjectFields v-if="mode !== 'rename'" v-model="choice" :projects="projects || []" :loading="loading" />
      <p v-if="mode === 'project' && runningDirectory" class="muted">当前运行：{{ runningDirectory }}。更改在下一次运行生效。</p>
      <p v-if="error" class="dialog-error" role="alert">{{ error }}</p>
      <div class="dialog-actions">
        <button type="button" class="quiet-button" @click="emit('close')">
          取消</button
        ><button type="submit" class="primary-button" :disabled="busy || (mode !== 'project' && !name.trim()) || (choice.path !== undefined && !choice.path.trim())">
          {{ busy ? '正在保存' : mode === "create" ? "创建会话" : mode === 'project' ? '保存项目' : "保存名称" }}
        </button>
      </div>
    </form>
  </dialog>
</template>
