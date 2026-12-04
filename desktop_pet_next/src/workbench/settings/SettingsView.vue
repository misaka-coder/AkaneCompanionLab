<script setup lang="ts">
import { computed } from "vue";
import { settingsPage } from "./pages";
import type { SettingsData } from "./data";
import type { SettingsIdentity } from "./capabilities";
import type { DeskLivePort } from "./live";
import type { QqSetupPort } from "./qq";
import type { BackendRestartPort } from "./memory";
import type { CapabilitiesPort, DeviceControlPort, VoiceBindingPort } from "../transport/api";
import PlaceholderPage from "./pages/PlaceholderPage.vue";
import CapabilitiesPage from "./pages/CapabilitiesPage.vue";
import ModelPage from "./pages/ModelPage.vue";
import SystemPage from "./pages/SystemPage.vue";
import MemoryPage from "./pages/MemoryPage.vue";
import VoicePage from "./pages/VoicePage.vue";
import PerceptionPage from "./pages/PerceptionPage.vue";
import AppearancePage from "./pages/AppearancePage.vue";
import CharacterPage from "./pages/CharacterPage.vue";
import MessagesPage from "./pages/MessagesPage.vue";
import ExecutionRhythmPage from "./pages/ExecutionRhythmPage.vue";

const props = defineProps<{
  page: string;
  connected: boolean;
  data: SettingsData | null;
  identity: SettingsIdentity | null;
  /** Native pack control; absent keeps the 角色 page read-only. */
  packPort?: { list(): Promise<unknown>; activate(packId: string): Promise<string> };
  /** Live pet-window channel; absent keeps runtime switches out of the pages. */
  livePort?: DeskLivePort;
  /** Native QQ onboarding; absent keeps the 消息 page report-only. */
  qqPort?: QqSetupPort;
  /** Native local device control (computer-use + personal Chrome). */
  devicePort?: DeviceControlPort;
  /** Native character voice binding for 声音 page. */
  voiceBindPort?: VoiceBindingPort;
  /** Native skill folder & local plugin path picker for 能力 page. */
  capabilitiesPort?: CapabilitiesPort;
  /** Optional native managed-launcher restart for 记忆 page. */
  restartPort?: BackendRestartPort;
  /** Optional native launcher for 角色工坊 window. */
  openWorkshop?: () => Promise<unknown>;
}>();

const emit = defineEmits<{ characterChanged: [] }>();

const current = computed(() => settingsPage(props.page));
</script>

<template>
  <section class="settings-main" aria-label="设置内容">
    <header class="settings-header">
      <div class="settings-heading">
        <h1>{{ current.label }}</h1>
        <p>{{ current.hint }}</p>
      </div>
      <span class="settings-scope">{{ connected ? "读取本机实例" : "未连接" }}</span>
    </header>
    <!--
      设置页各页用 v-if 切换：每次切到就重新挂载、重新读后端真值，切回来看到的是
      当前状态而不是上次的截图。2026-11-11 与搭档确认保留这个口径，不做跨页缓存；
      某一页慢就该去查那一页的请求本身，而不是让页面记住旧数据。
    -->
    <div class="settings-body">
      <CapabilitiesPage
        v-if="current.id === 'capabilities'"
        :data="props.data"
        :connected="props.connected"
        :identity="props.identity || undefined"
        :capabilities-port="props.capabilitiesPort"
      />
      <ModelPage v-else-if="current.id === 'model'" :data="props.data" :connected="props.connected" />
      <PerceptionPage
        v-else-if="current.id === 'perception'"
        :live-port="props.livePort"
      />
      <ExecutionRhythmPage
        v-else-if="current.id === 'rhythm'"
        :data="props.data"
        :connected="props.connected"
      />
      <SystemPage
        v-else-if="current.id === 'system'"
        :data="props.data"
        :connected="props.connected"
        :identity="props.identity || undefined"
        :device-port="props.devicePort"
      />
      <MemoryPage
        v-else-if="current.id === 'memory'"
        :data="props.data"
        :connected="props.connected"
        :identity="props.identity || undefined"
        :restart-port="props.restartPort"
      />
      <VoicePage
        v-else-if="current.id === 'voice'"
        :data="props.data"
        :connected="props.connected"
        :identity="props.identity || undefined"
        :live-port="props.livePort"
        :voice-bind-port="props.voiceBindPort"
      />
      <CharacterPage
        v-else-if="current.id === 'character'"
        :data="props.data"
        :connected="props.connected"
        :identity="props.identity || undefined"
        :pack-port="props.packPort"
        :open-workshop="props.openWorkshop"
        @character-changed="emit('characterChanged')"
      />
      <AppearancePage
        v-else-if="current.id === 'appearance'"
        :data="props.data"
        :identity="props.identity || undefined"
        :live-port="props.livePort"
      />
      <MessagesPage
        v-else-if="current.id === 'messages'"
        :data="props.data"
        :connected="props.connected"
        :qq-port="props.qqPort"
      />
      <PlaceholderPage v-else :page="current" />
    </div>
  </section>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette must keep showing through. */
.settings-main {
  display: flex;
  flex: 1 1 0;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}
.settings-header {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 15px 28px 12px;
  border-bottom: 1px solid color-mix(in srgb, var(--line) 82%, transparent);
}
.settings-heading {
  flex: 1;
  min-width: 0;
}
.settings-heading h1 {
  margin: 0;
  font-family: var(--desk-serif, Georgia, serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: var(--text);
}
.settings-heading p {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.7;
}
.settings-scope {
  flex: none;
  padding: 3px 10px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 999px;
  background: var(--desk-pill-bg, transparent);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  color: var(--secondary);
  font-size: 11px;
}
.settings-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 18px 28px 34px;
}
.settings-body > * {
  animation: desk-view-enter 0.18s cubic-bezier(0.22, 1, 0.36, 1);
}
@media (prefers-reduced-motion: reduce) {
  .settings-body > * {
    animation: none;
  }
}
</style>
