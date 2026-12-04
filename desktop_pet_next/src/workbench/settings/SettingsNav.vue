<script setup lang="ts">
import { computed } from "vue";
import { SETTINGS_GROUPS, SETTINGS_PAGES } from "./pages";
import Icon from "../ui/WorkbenchIcon.vue";

const props = defineProps<{ page: string; connected: boolean }>();
const emit = defineEmits<{ select: [id: string]; close: [] }>();

const groups = computed(() =>
  SETTINGS_GROUPS.map((label) => ({
    label,
    pages: SETTINGS_PAGES.filter((entry) => entry.group === label),
  })).filter((group) => group.pages.length),
);
</script>

<template>
  <aside class="settings-nav" aria-label="设置导航">
    <header class="settings-nav-header">
      <h3>设置</h3>
      <button class="nav-icon-button" aria-label="返回对话" title="返回对话" @click="emit('close')">
        <Icon name="close" :size="15" />
      </button>
    </header>
    <nav class="settings-nav-list">
      <div v-for="group in groups" :key="group.label" class="settings-nav-group">
        <div class="settings-nav-group-label">{{ group.label }}</div>
        <button
          v-for="entry in group.pages"
          :key="entry.id"
          class="settings-nav-row"
          :class="{ selected: props.page === entry.id, planned: !entry.ready }"
          :aria-current="props.page === entry.id ? 'page' : undefined"
          :title="entry.hint"
          @click="emit('select', entry.id)"
        >
          <span class="settings-nav-icon" aria-hidden="true"><Icon :name="entry.icon" :size="15" /></span>
          <span class="settings-nav-name">{{ entry.label }}</span>
          <span v-if="!entry.ready" class="settings-nav-badge">待做</span>
        </button>
      </div>
    </nav>
    <footer class="settings-nav-footer">
      <span class="settings-nav-state" :class="{ offline: !connected }">
        <i aria-hidden="true"></i>{{ connected ? "已连接后端" : "未连接后端" }}
      </span>
    </footer>
  </aside>
</template>

<style scoped>
/* Same column as the session list: transparent, so the desk background keeps flowing. */
.settings-nav {
  display: flex;
  flex: none;
  flex-direction: column;
  min-height: 0;
  width: var(--desk-session-width, 244px);
  border-right: 1px solid var(--line);
  background: transparent;
}
.settings-nav-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 10px 8px 16px;
}
.settings-nav-header h3 {
  flex: 1;
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.5px;
}
.nav-icon-button {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: 7px;
  color: var(--muted);
  background: transparent;
  font-size: 13px;
}
.nav-icon-button:hover,
.nav-icon-button:focus-visible {
  background: var(--accent-soft);
  color: var(--text);
}
.settings-nav-list {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 2px 8px 12px;
}
.settings-nav-group + .settings-nav-group {
  margin-top: 12px;
}
.settings-nav-group-label {
  padding: 6px 8px 4px;
  color: var(--faint);
  font-size: 11px;
  letter-spacing: 0.6px;
}
.settings-nav-row {
  position: relative;
  display: grid;
  grid-template-columns: 20px minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 10px;
  border: 1px solid transparent;
  border-radius: 10px;
  color: var(--flow-muted);
  background: transparent;
  font-size: 13px;
  text-align: left;
  transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease;
}
.settings-nav-row:hover,
.settings-nav-row:focus-visible {
  background: var(--accent-soft);
  color: var(--text);
}
.settings-nav-row.selected {
  border-color: color-mix(in srgb, var(--accent) 26%, var(--line));
  background: var(--accent-soft);
  box-shadow: inset 2.5px 0 0 var(--accent), 0 2px 8px rgba(var(--accent-rgb, 168, 132, 79), 0.08);
  color: var(--text);
  font-weight: 600;
}
.settings-nav-row.selected .settings-nav-icon {
  color: var(--accent);
}
.settings-nav-row.planned {
  color: var(--muted);
}
.settings-nav-icon {
  display: inline-grid;
  place-items: center;
  width: 18px;
  height: 18px;
  color: var(--muted);
  transition: color 0.15s ease;
}
.settings-nav-row:hover .settings-nav-icon {
  color: var(--text);
}
.settings-nav-name {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.settings-nav-badge {
  padding: 1px 6px;
  border: 1px solid var(--line);
  border-radius: 999px;
  color: var(--faint);
  font-size: 10px;
  font-weight: 400;
}
.settings-nav-footer {
  display: flex;
  justify-content: flex-end;
  padding: 8px 16px 12px;
  border-top: 1px solid var(--line);
}
.settings-nav-state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 11px;
}
.settings-nav-state i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok);
}
.settings-nav-state.offline i {
  background: var(--warn);
}
</style>
