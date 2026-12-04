<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import type { SessionView } from '../app/models';
import { statusLabel } from '../app/models';
import { groupIsOpen, groupSessions, initialCollapsedGroups, sessionProjectGroup, sessionSubtitle, type SessionGroup } from './grouping';
import Icon from '../ui/WorkbenchIcon.vue';
import SessionAvatar from './SessionAvatar.vue';

const props = defineProps<{
  sessions: SessionView[];
  selectedId: string;
  selectedSession?: SessionView;
  archived: boolean;
  archivedCount?: number;
  query: string;
  scopeKey?: string;
  characterAvatar?: string;
}>();

const emit = defineEmits<{
  select: [id: string];
  create: [];
  openSearch: [];
  toggleArchived: [];
  archive: [];
}>();

const grouped = computed(() => groupSessions(props.sessions));
const collapsed = ref(initialCollapsedGroups());
const confirmingArchive = ref(false);

const activeSession = computed(
  () => props.selectedSession ?? props.sessions.find(item => item.id === props.selectedId),
);

const selectedGroup = computed(() => {
  const session = props.sessions.find(item => item.id === props.selectedId && item.kind === 'agent');
  return session ? sessionProjectGroup(session).key : '';
});

watch(() => props.scopeKey, () => {
  collapsed.value = initialCollapsedGroups();
  confirmingArchive.value = false;
});

watch(
  [() => props.selectedId, () => props.archived, () => activeSession.value?.archived],
  () => {
    confirmingArchive.value = false;
  },
);

watch([() => props.selectedId, selectedGroup], () => {
  if (selectedGroup.value) collapsed.value.delete(selectedGroup.value);
}, { immediate: true });

function toggleGroup(key: string) {
  if (collapsed.value.has(key)) collapsed.value.delete(key);
  else collapsed.value.add(key);
}

const open = (key: string) => groupIsOpen(key, collapsed.value, props.query);

function description(session: SessionView, siblings: readonly SessionView[]) {
  return sessionSubtitle(session, siblings);
}

function isBusy(session: SessionView) {
  return session.status === 'running' || session.status === 'queued';
}

function groupHasBusy(group: SessionGroup) {
  return group.sessions.some(isBusy);
}

function groupHasAttention(group: SessionGroup) {
  return group.sessions.some(session => session.status === 'approval');
}

function groupMeta(group: SessionGroup) {
  const count = String(group.sessions.length);
  if (groupHasAttention(group)) return `${count} · 等你`;
  if (groupHasBusy(group)) return `${count} · 运行中`;
  return count;
}

function requestArchive() {
  confirmingArchive.value = true;
}

function cancelArchive() {
  confirmingArchive.value = false;
}

function confirmArchive() {
  confirmingArchive.value = false;
  emit('archive');
}
</script>
<template>
  <aside class="session-sidebar" aria-label="会话导航">
    <header class="sessions-header">
      <h3>会话</h3>
      <button class="sessions-icon-button sidebar-search-button" aria-label="搜索会话" title="搜索会话 · Ctrl K" @click="emit('openSearch')"><Icon name="search" :size="17" /></button>
      <button class="sessions-icon-button" aria-label="新建工作会话" title="新建工作会话 · Ctrl N" @click="emit('create')"><Icon name="plus" :size="19" /></button>
    </header>
    <nav class="session-list">
      <button v-for="session in grouped.characters" :key="session.id" class="session-row character-session"
        :class="{ selected: selectedId === session.id, busy: isBusy(session), attention: session.status === 'approval' }"
        :aria-current="selectedId === session.id ? 'page' : undefined"
        @click="emit('select', session.id)">
        <SessionAvatar :name="session.name" kind="character" :src="characterAvatar" :identity="scopeKey" />
        <span class="session-row-name">{{ session.name }}</span>
        <span class="session-status" :class="session.status"><i v-if="isBusy(session) || session.status === 'approval'" aria-hidden="true"></i>{{ statusLabel[session.status] }}</span>
        <span class="session-description">角色会话</span>
      </button>
      <div v-if="grouped.groups.length" class="session-group-title">{{ archived ? '已归档的工作会话' : '项目会话' }}</div>
      <section v-for="group in grouped.groups" :key="group.key" class="project-session-group" :class="{ muted: group.key === 'unknown' || group.key === 'unbound' }">
        <button class="project-group-toggle" :class="{ busy: groupHasBusy(group), attention: groupHasAttention(group) }" :aria-expanded="open(group.key)" :title="group.directory || group.name" @click="toggleGroup(group.key)">
          <Icon name="chevron" :size="13" :class="{ collapsed: !open(group.key) }" /><Icon name="folder" :size="15" />
          <b>{{ group.name }}</b><small>{{ groupMeta(group) }}</small>
        </button>
        <div v-show="open(group.key)" class="project-session-children">
          <button v-for="session in group.sessions" :key="session.id" class="session-row"
            :class="{ selected: selectedId === session.id, busy: isBusy(session), attention: session.status === 'approval' }" :aria-current="selectedId === session.id ? 'page' : undefined"
            @click="emit('select', session.id)">
            <span class="session-row-name" :title="session.name">{{ session.name }}</span>
            <span class="session-status" :class="session.status"><i aria-hidden="true"></i>{{ statusLabel[session.status] }}</span>
            <span class="session-description" :title="description(session, group.sessions)">{{ description(session, group.sessions) }}</span>
          </button>
        </div>
      </section>
      <p v-if="!sessions.length" class="sidebar-empty">{{ query ? '没有找到匹配的会话。' : '这里还没有会话。' }}</p>
    </nav>
    <div class="sidebar-bottom">
      <template v-if="activeSession?.kind === 'agent'">
        <button v-if="activeSession.archived" class="sidebar-action" @click="emit('archive')">
          <Icon name="restore" :size="15" />
          <span class="sidebar-action-label">恢复当前会话</span>
        </button>
        <div v-else-if="confirmingArchive" class="sidebar-confirm" role="group" aria-label="确认归档当前会话">
          <span class="sidebar-confirm-text" :title="activeSession.name">归档「{{ activeSession.name }}」？</span>
          <div class="sidebar-confirm-actions">
            <button type="button" class="sidebar-confirm-btn primary" @click="confirmArchive">确认归档</button>
            <button type="button" class="sidebar-confirm-btn" @click="cancelArchive">取消</button>
          </div>
        </div>
        <button v-else class="sidebar-action" @click="requestArchive">
          <Icon name="archive" :size="15" />
          <span class="sidebar-action-label">归档当前会话</span>
        </button>
      </template>
      <button class="sidebar-action" :class="{ active: archived }" @click="emit('toggleArchived')">
        <Icon :name="archived ? 'restore' : 'folder'" :size="15" />
        <span class="sidebar-action-label">{{ archived ? '返回会话列表' : '已归档会话' }}</span>
        <small v-if="!archived && archivedCount" class="sidebar-action-count">{{ archivedCount }}</small>
      </button>
    </div>
  </aside>
</template>
<style scoped>
/* V10 index.html: sessions/sitem/chat + project-group + continuous flow surface.
   Layout is owned here, not layered over the retired flex-row sidebar. */
.session-sidebar { display: flex; flex: none; flex-direction: column; min-height: 0; width: var(--desk-session-width, 244px); padding: 0; border-right: 1px solid var(--line); background: transparent; }
.sessions-header { display: flex; align-items: center; gap: 2px; padding: 12px 12px 6px; }
.sessions-header h3 { flex: 1; margin: 0; font-size: 12px; font-weight: 600; color: var(--muted); letter-spacing: .8px; }
.sessions-icon-button { width: 32px; height: 32px; padding: 0; display: grid; place-items: center; border: 1px solid transparent; border-radius: 9px; background: transparent; color: var(--muted); }
.sessions-icon-button:hover { background: var(--accent-soft); color: var(--text); }
.session-list { flex: 1; min-height: 0; overflow: auto; padding: 0 6px 8px; }
.session-group-title { margin: 0; padding: 8px 8px 4px; color: var(--muted); font-size: 11px; font-weight: 500; letter-spacing: .6px; }
.session-group-title:first-child { margin-top: 0; }
.session-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 2px 8px; width: 100%; min-height: 0; padding: 7px 10px; margin: 4px 0; border: 0; border-radius: 9px; background: none; color: var(--text); font: inherit; text-align: left; cursor: pointer; }
.session-row:hover { background: var(--accent-soft); }
.session-row.busy { background: color-mix(in srgb, var(--accent) 8%, transparent); box-shadow: inset 2px 0 0 color-mix(in srgb, var(--accent) 55%, transparent); }
.session-row.busy:hover { background: var(--accent-soft); }
.session-row.attention { box-shadow: inset 2px 0 0 var(--warning); }
.session-row.selected { background: var(--accent-soft); box-shadow: inset 2px 0 0 var(--accent); color: var(--text); }
.session-row.selected.busy { background: color-mix(in srgb, var(--accent) 14%, transparent); }
.session-row-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 550; }
.session-description { grid-column: 1 / -1; min-width: 0; color: var(--muted); font-size: 11.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.session-status { display: inline-flex; align-items: center; gap: 5px; font-size: 11px; color: var(--muted); white-space: nowrap; }
.session-status i { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.session-status.running { color: var(--blue, var(--accent)); }
.session-status.running i, .session-status.queued i { animation: session-breathe 2s ease-in-out infinite; }
.session-status.approval, .session-status.paused { color: var(--warning); }
.session-status.failed { color: var(--danger); }
.session-status.completed { color: var(--success); }
.session-status.idle i { opacity: .5; }
.character-session { grid-template-columns: 30px minmax(0, 1fr) auto; padding: 8px 10px; }
.character-session > :deep(.session-avatar) { width: 30px; height: 30px; grid-row: span 2; }
.character-session .session-description { grid-column: 2 / -1; }
.project-session-group { margin: 10px 0; }
.project-session-group.muted { opacity: .88; }
.project-session-group.muted:hover, .project-session-group.muted:focus-within { opacity: 1; }
.project-group-toggle { display: flex; align-items: center; gap: 6px; width: 100%; border: 0; padding: 8px 5px; text-align: left; background: none; color: var(--muted); font-family: inherit; font-size: 12px; cursor: pointer; }
.project-group-toggle.busy small { color: var(--blue, var(--accent)); }
.project-group-toggle.attention small { color: var(--warning); }
.project-group-toggle > b { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.project-group-toggle > svg, .project-group-toggle small { flex: none; }
.project-group-toggle small { white-space: nowrap; font-size: 10px; }
.project-group-toggle .collapsed { transform: rotate(-90deg); }
.project-session-children { margin-left: 9px; padding-left: 7px; border-left: 1px solid var(--line-strong, var(--accent-line)); }
.project-session-children .session-row { padding: 9px 7px; }
.project-session-children .session-description { font-size: 11px; }
.sidebar-bottom { display: grid; gap: 2px; margin: 0 10px 10px; padding: 8px 0 0; border-top: 1px solid var(--line); }
.sidebar-action { display: flex; align-items: center; gap: 8px; padding: 6px 8px; border: 0; border-radius: 7px; background: transparent; text-align: left; font: inherit; font-size: 12px; color: var(--muted); cursor: pointer; }
.sidebar-action:hover, .sidebar-action.active { background: var(--accent-soft); color: var(--text); }
.sidebar-action-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sidebar-action-count { flex: none; font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
.sidebar-confirm { display: flex; flex-direction: column; gap: 6px; padding: 8px; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); }
.sidebar-confirm-text { font-size: 11.5px; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sidebar-confirm-actions { display: flex; gap: 6px; }
.sidebar-confirm-btn { flex: 1; padding: 4px 8px; border: 1px solid var(--line); border-radius: 6px; background: transparent; color: var(--muted); font: inherit; font-size: 11.5px; cursor: pointer; }
.sidebar-confirm-btn:hover { background: var(--accent-soft); color: var(--text); }
.sidebar-confirm-btn.primary { border-color: color-mix(in srgb, var(--accent) 45%, var(--line)); background: var(--accent-soft); color: var(--text); font-weight: 500; }
.sidebar-empty { margin: 0; padding: 20px 10px; color: var(--muted); font-size: 12px; }
button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
@keyframes session-breathe {
  0%, 100% { opacity: 1; box-shadow: 0 0 0 0 color-mix(in srgb, currentColor 42%, transparent); }
  55% { opacity: .52; box-shadow: 0 0 0 4px color-mix(in srgb, currentColor 0%, transparent); }
}
@media (prefers-reduced-motion: reduce) {
  .session-status.running i, .session-status.queued i { animation: none; box-shadow: none; }
}
</style>
