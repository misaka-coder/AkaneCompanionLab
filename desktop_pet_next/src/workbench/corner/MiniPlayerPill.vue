<script setup lang="ts">
import { computed } from "vue";
import Icon from "../ui/WorkbenchIcon.vue";
import type { useCornerLive } from "./music-state";

type CornerLiveStore = ReturnType<typeof useCornerLive>;

const props = defineProps<{
  live: CornerLiveStore;
}>();

const emit = defineEmits<{
  openCorner: [];
}>();

const music = computed(() => props.live.music.value);
const visible = computed(() => music.value.target !== "none" && Boolean(music.value.title));
const playing = computed(() => music.value.playing);
const canControl = computed(() => music.value.controllable);
const busy = computed(() => Boolean(props.live.actionBusy.transport));
const coverUrl = computed(() => {
  const cover = music.value.cover;
  return cover.ok && cover.dataUrl ? cover.dataUrl : "";
});
const hasProgress = computed(
  () => music.value.hasTimeline && music.value.durationSeconds > 0 && props.live.progressRatio.value !== null,
);
const progressPercent = computed(() => {
  const ratio = props.live.progressRatio.value;
  if (ratio === null || !hasProgress.value) return 0;
  return Math.max(0, Math.min(100, ratio * 100));
});
const tooltipText = computed(() => {
  const title = music.value.title || "正在播放";
  const artist = music.value.artist ? ` · ${music.value.artist}` : "";
  return `${title}${artist} — 点击回到她的角落`;
});

async function onTogglePlay() {
  if (!canControl.value || busy.value) return;
  await props.live.togglePlay();
}

async function onNextTrack() {
  if (!canControl.value || busy.value) return;
  await props.live.nextTrack();
}
</script>

<template>
  <div
    v-if="visible"
    class="desk-mini-player"
    :class="{ 'is-playing': playing }"
    role="group"
    aria-label="正在听的音乐"
  >
    <button
      type="button"
      class="desk-mini-player__jump"
      :aria-label="`打开她的角落：${music.title}`"
      :title="tooltipText"
      @click="emit('openCorner')"
    >
      <span class="desk-mini-player__disc" :class="{ 'is-spinning': playing }" aria-hidden="true">
        <img v-if="coverUrl" :src="coverUrl" alt="" />
        <Icon v-else name="music" :size="11" />
        <span v-if="coverUrl" class="desk-mini-player__spindle"></span>
      </span>
      <span class="desk-mini-player__meta">
        <span class="desk-mini-player__title">{{ music.title }}</span>
        <span v-if="playing" class="desk-mini-player__eq" aria-hidden="true">
          <i></i><i></i><i></i>
        </span>
      </span>
    </button>
    <div v-if="canControl" class="desk-mini-player__controls">
      <button
        type="button"
        class="desk-mini-player__btn"
        :disabled="busy"
        :aria-label="playing ? '暂停音乐' : '播放音乐'"
        :title="playing ? '暂停' : '播放'"
        @click="onTogglePlay"
      >
        <Icon :name="playing ? 'pause' : 'play'" :size="11" />
      </button>
      <button
        type="button"
        class="desk-mini-player__btn desk-mini-player__next"
        :disabled="busy"
        aria-label="下一首"
        title="下一首"
        @click="onNextTrack"
      >
        <Icon name="next" :size="11" />
      </button>
    </div>
    <span v-if="hasProgress" class="desk-mini-player__progress" aria-hidden="true">
      <span class="desk-mini-player__progress-fill" :style="{ width: `${progressPercent}%` }"></span>
    </span>
  </div>
</template>

<style scoped>
.desk-mini-player {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 30px;
  max-width: 264px;
  padding: 0 5px 0 4px;
  border-radius: 999px;
  border: 1px solid var(--desk-card-border, var(--line-strong));
  background: var(--desk-pill-bg, var(--soft));
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.05), var(--desk-card-highlight, none);
  color: var(--text);
  overflow: hidden;
  transition: border-color 0.18s ease, background 0.18s ease, box-shadow 0.18s ease;
}

.desk-mini-player:hover {
  border-color: color-mix(in srgb, var(--accent) 46%, var(--line-strong));
  box-shadow: 0 4px 14px rgba(var(--accent-rgb, 168, 132, 79), 0.12), var(--desk-card-highlight, none);
}

.desk-mini-player.is-playing {
  border-color: color-mix(in srgb, var(--accent) 42%, var(--desk-card-border, var(--line-strong)));
}

.desk-mini-player__jump {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  height: 100%;
  padding: 0 5px 0 1px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.desk-mini-player__disc {
  position: relative;
  flex: none;
  width: 21px;
  height: 21px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  overflow: hidden;
  background: radial-gradient(circle at 32% 32%, color-mix(in srgb, var(--accent) 32%, #1d2028), #14171f 74%);
  color: var(--accent);
  border: 1px solid color-mix(in srgb, var(--accent) 34%, transparent);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.12);
}

.desk-mini-player__disc img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.desk-mini-player__spindle {
  position: absolute;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--surface, #fff);
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.35);
}

.desk-mini-player__disc.is-spinning {
  animation: desk-mini-disc-spin 18s linear infinite;
}

@keyframes desk-mini-disc-spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

.desk-mini-player__meta {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.desk-mini-player__title {
  max-width: 138px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  color: var(--text);
}

.desk-mini-player__eq {
  flex: none;
  display: inline-flex;
  align-items: flex-end;
  gap: 1.5px;
  height: 9px;
}

.desk-mini-player__eq i {
  display: block;
  width: 1.8px;
  height: 4px;
  border-radius: 2px;
  background: var(--accent);
  animation: desk-mini-eq 1.15s ease-in-out infinite;
}

.desk-mini-player__eq i:nth-child(2) {
  height: 8px;
  animation-delay: 0.22s;
}

.desk-mini-player__eq i:nth-child(3) {
  height: 5px;
  animation-delay: 0.44s;
}

@keyframes desk-mini-eq {
  0%,
  100% {
    transform: scaleY(0.45);
    opacity: 0.65;
  }
  50% {
    transform: scaleY(1);
    opacity: 1;
  }
}

.desk-mini-player__controls {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding-left: 3px;
  border-left: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
}

.desk-mini-player__btn {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--secondary);
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease, transform 0.12s ease;
}

.desk-mini-player__btn:hover:not(:disabled) {
  background: var(--accent-soft);
  color: var(--accent);
}

.desk-mini-player__btn:active:not(:disabled) {
  transform: scale(0.92);
}

.desk-mini-player__btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.desk-mini-player__progress {
  position: absolute;
  left: 10px;
  right: 10px;
  bottom: 0;
  height: 1.5px;
  background: color-mix(in srgb, var(--line) 65%, transparent);
  pointer-events: none;
  overflow: hidden;
  border-radius: 2px;
}

.desk-mini-player__progress-fill {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, color-mix(in srgb, var(--accent) 62%, transparent), var(--accent));
  transition: width 0.25s linear;
}

@media (max-width: 1060px) {
  .desk-mini-player {
    max-width: 186px;
  }
  .desk-mini-player__title {
    max-width: 96px;
  }
  .desk-mini-player__next {
    display: none;
  }
}

@media (max-width: 820px) {
  .desk-mini-player__meta {
    display: none;
  }
  .desk-mini-player__controls {
    border-left: 0;
    padding-left: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .desk-mini-player__disc.is-spinning,
  .desk-mini-player__eq i {
    animation: none !important;
  }
}
</style>
