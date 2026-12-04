<script setup lang="ts">
import Icon from "./WorkbenchIcon.vue";

withDefaults(
  defineProps<{
    resourcesOpen?: boolean;
    appearanceOpen?: boolean;
    cornerOpen?: boolean;
    memoryOpen?: boolean;
    roomsOpen?: boolean;
    settingsOpen?: boolean;
    musicPlaying?: boolean;
    petDocked?: boolean;
    connected?: boolean;
  }>(),
  { connected: true },
);
const emit = defineEmits<{ chat: []; rooms: []; corner: []; memory: []; resources: []; appearance: []; settings: [] }>();
</script>
<template>
  <nav class="desk-navigation-rail" aria-label="书桌功能导航">
    <button
      class="rail-button"
      :class="{ current: !settingsOpen && !cornerOpen && !memoryOpen && !roomsOpen }"
      title="对话"
      aria-label="对话"
      :aria-current="!settingsOpen && !cornerOpen && !memoryOpen && !roomsOpen ? 'page' : undefined"
      @click="emit('chat')"
    ><Icon name="chat" :size="18" /><span class="rail-tip">对话</span></button>
    <button
      class="rail-button"
      data-nav="rooms"
      :class="{ current: roomsOpen }"
      title="协作 · 多 Agent 群聊与私聊"
      aria-label="协作"
      :aria-current="roomsOpen ? 'page' : undefined"
      @click="emit('rooms')"
    ><Icon name="rooms" :size="18" /><span class="rail-tip">协作 · 群聊与私聊</span></button>
    <button
      class="rail-button"
      data-nav="corner"
      :class="{ current: cornerOpen, active: (musicPlaying || petDocked) && !cornerOpen }"
      title="她的角落 · 音乐画卷与陪伴"
      aria-label="她的角落"
      :aria-current="cornerOpen ? 'page' : undefined"
      @click="emit('corner')"
    ><Icon name="music" :size="18" /><span v-if="musicPlaying" class="rail-live-dot" aria-hidden="true"></span><span class="rail-tip">她的角落</span></button>
    <button
      class="rail-button"
      data-nav="memory"
      :class="{ current: memoryOpen }"
      title="她的记忆 · 窗边时光手账"
      aria-label="她的记忆"
      :aria-current="memoryOpen ? 'page' : undefined"
      @click="emit('memory')"
    ><Icon name="book" :size="18" /><span class="rail-tip">她的记忆</span></button>
    <button
      class="rail-button"
      :class="{ active: resourcesOpen && !settingsOpen && !cornerOpen && !memoryOpen && !roomsOpen }"
      title="手边 · 当前会话文件与产物"
      aria-label="手边 · 当前会话文件与产物"
      :aria-pressed="resourcesOpen || false"
      :disabled="!connected || settingsOpen || cornerOpen || memoryOpen || roomsOpen"
      @click="emit('resources')"
    ><Icon name="folder" :size="18" /><span class="rail-tip">手边 · 文件与产物</span></button>
    <button
      class="rail-button"
      :class="{ active: appearanceOpen }"
      title="外观 · 书桌配色与背景"
      aria-label="外观 · 书桌配色与背景"
      :aria-pressed="appearanceOpen || false"
      @click="emit('appearance')"
    ><Icon name="appearance" :size="18" /><span class="rail-tip">外观 · 书桌外观</span></button>
    <span class="rail-spacer"></span>
    <button
      class="rail-button"
      :class="{ current: settingsOpen }"
      title="设置 · 在书桌内打开"
      aria-label="设置"
      :aria-current="settingsOpen ? 'page' : undefined"
      :aria-expanded="settingsOpen || false"
      @click="emit('settings')"
    ><Icon name="settings" :size="18" /><span class="rail-tip">设置</span></button>
  </nav>
</template>
<style scoped>
.desk-navigation-rail { position: relative; z-index: 21; flex: 0 0 var(--desk-rail-width, 48px); width: var(--desk-rail-width, 48px); min-width: var(--desk-rail-width, 48px); display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 12px 0; border-right: 1px solid var(--line); background: transparent; }
.rail-button { position: relative; display: grid; place-items: center; width: 38px; height: 38px; flex: none; padding: 0; border: 1px solid transparent; border-radius: 11px; color: var(--muted); background: transparent; font-size: 17px; cursor: pointer; transition: background .16s ease, color .16s ease, border-color .16s ease, box-shadow .16s ease, transform .12s ease; }
.rail-button::before { content: ""; position: absolute; left: -5px; top: 50%; width: 2.5px; height: 0; border-radius: 999px; background: var(--accent); transform: translateY(-50%); opacity: 0; transition: height .18s cubic-bezier(.22,1,.36,1), opacity .16s ease; }
.rail-button:hover:not(:disabled), .rail-button:focus-visible { background: var(--accent-soft); color: var(--text); }
.rail-button:active:not(:disabled) { transform: scale(.94); }
.rail-button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rail-button.current, .rail-button.active { background: var(--accent-soft); color: var(--accent); border-color: color-mix(in srgb, var(--accent) 26%, var(--line)); box-shadow: 0 2px 10px rgba(var(--accent-rgb, 168, 132, 79), .10); }
.rail-button.current::before { height: 18px; opacity: 1; }
.rail-button:disabled { opacity: .45; cursor: not-allowed; }
.rail-live-dot { position: absolute; top: 6px; right: 7px; width: 6px; height: 6px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 8px rgba(var(--accent-rgb), .8); }
.rail-tip { display: none; position: absolute; left: 48px; z-index: 50; padding: 4px 9px; border: 1px solid var(--desk-card-border, var(--line)); border-radius: 8px; background: var(--desk-card-bg, var(--surface)); backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px); box-shadow: 0 6px 20px var(--shadow); color: var(--text); font-size: 12px; white-space: nowrap; pointer-events: none; }
.rail-button:hover .rail-tip, .rail-button:focus-visible .rail-tip { display: block; }
.rail-spacer { flex: 1; min-height: 16px; }
@media (max-height: 500px) { .desk-navigation-rail { gap: 1px; padding-top: 5px; } .rail-button { height: 34px; } .rail-spacer { min-height: 3px; } }
@media (prefers-reduced-motion: reduce) { .rail-button, .rail-button::before { transition: none; } }
</style>
