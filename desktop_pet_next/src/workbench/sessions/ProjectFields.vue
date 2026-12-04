<script setup lang="ts">
import { computed } from "vue";
import type { ProjectChoice, ProjectOption } from "../app/models";
const props = defineProps<{ modelValue: ProjectChoice; projects: ProjectOption[]; loading?: boolean }>();
const emit = defineEmits<{ 'update:modelValue': [value: ProjectChoice] }>();
const selection = computed({
  get: () => props.modelValue.path !== undefined ? '__folder__' : props.modelValue.project_id || '',
  set: (value: string) => emit('update:modelValue', value === '__folder__' ? {path:''} : {project_id:value}),
});
</script>
<template>
  <label for="workbench-project">项目</label>
  <select id="workbench-project" v-model="selection" :disabled="loading">
    <option value="">默认执行目录</option>
    <option v-for="project in projects" :key="project.workspace_id" :value="project.workspace_id" :disabled="!project.available || project.state !== 'active'">
      {{ project.display_name }}{{ !project.available ? '（不可用）' : '' }}
    </option>
    <option value="__folder__">打开本机目录…</option>
  </select>
  <template v-if="selection === '__folder__'">
    <label for="workbench-project-path">目录绝对路径</label>
    <input id="workbench-project-path" :value="modelValue.path" placeholder="F:\Projects\my-project" required
      @input="emit('update:modelValue', {path:($event.target as HTMLInputElement).value})" />
  </template>
  <p v-if="loading" class="muted" role="status">正在读取项目…</p>
</template>
