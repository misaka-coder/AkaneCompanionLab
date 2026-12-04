<script setup lang="ts">
import type { SettingsPageMeta } from "../pages";

defineProps<{ page: SettingsPageMeta }>();
</script>

<template>
  <div class="settings-placeholder">
    <p class="placeholder-lead">这一页还没做。</p>
    <p class="placeholder-body">{{ page.hint }}</p>
    <p class="placeholder-note">
      目前只有「能力」页读取真实配置。其余页面按顺序补齐，补齐前不放任何可点的假控件。
    </p>
  </div>
</template>

<style scoped>
.settings-placeholder {
  max-width: 640px;
  padding: 4px 2px;
}
.placeholder-lead {
  margin: 0 0 6px;
  color: var(--text);
  font-size: 15px;
}
.placeholder-body {
  margin: 0 0 14px;
  color: var(--flow-muted);
  font-size: 15px;
  line-height: 1.85;
}
.placeholder-note {
  margin: 0;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 13px;
  line-height: 1.8;
}
</style>
