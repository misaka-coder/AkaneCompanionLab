<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { CharacterAvatarPort } from "../sessions/character-avatar";
import Icon from "../ui/WorkbenchIcon.vue";
import { useCompanionPortrait } from "./companion-portrait";
import {
  buildCoListenChipLabel,
  composeCoListenMessage,
  type CornerThreadTurn,
} from "./co-listen-chat";
import {
  loadCornerPreferences,
  saveCornerPreferences,
  type CornerCompanionSide,
  type CornerPreferences,
} from "./corner-prefs";
import {
  formatTimeSeconds,
  type useCornerLive,
} from "./music-state";

type CornerLiveStore = ReturnType<typeof useCornerLive>;

const props = defineProps<{
  live: CornerLiveStore;
  characterName: string;
  characterPackId?: string | null;
  fallbackPortraitUrl?: string;
  portraitPort?: CharacterAvatarPort;
  characterBusy?: boolean;
  lastReplyText?: string;
  recentTurns?: CornerThreadTurn[];
  chatError?: string;
  demo?: boolean;
}>();

const emit = defineEmits<{
  "open-appearance": [];
  "open-chat": [];
  "send-chat": [text: string];
}>();

const prefs = ref<CornerPreferences>(loadCornerPreferences());
const drawerOpen = ref(false);
const chatDraft = ref("");
const chatFocused = ref(false);
const pvIdle = ref(false);
const pokeActive = ref(false);
const pokeLine = ref("");
const manualScrollLock = ref(false);
const hasUnreadWhisper = ref(false);
const attachCoListenContext = ref(false);
const hasChattedInCorner = ref(false);
const localEchoTurn = ref<CornerThreadTurn | null>(null);
const localChatError = ref("");
const lyricsScrollEl = ref<HTMLElement | null>(null);
const threadScrollEl = ref<HTMLElement | null>(null);
const hairlineTrackEl = ref<HTMLElement | null>(null);

let idleTimer: ReturnType<typeof setTimeout> | null = null;
let pokeTimer: ReturnType<typeof setTimeout> | null = null;
let scrollUnlockTimer: ReturnType<typeof setTimeout> | null = null;
let chatErrorTimer: ReturnType<typeof setTimeout> | null = null;

function updatePrefs(patch: Partial<CornerPreferences>) {
  prefs.value = saveCornerPreferences({ ...prefs.value, ...patch });
  bumpActivity();
}

function toggleVinyl() {
  updatePrefs({ vinylVisible: !prefs.value.vinylVisible });
}

function toggleLyricsMode() {
  updatePrefs({
    lyricsMode: prefs.value.lyricsMode === "subtitle" ? "scroll" : "subtitle",
  });
}

const SIDE_ORDER: CornerCompanionSide[] = ["right", "left", "hidden"];
function swapCompanionSide() {
  const idx = SIDE_ORDER.indexOf(prefs.value.companionSide);
  const next = SIDE_ORDER[(idx + 1) % SIDE_ORDER.length];
  updatePrefs({ companionSide: next });
}

const companionPosLabel = computed(() => {
  if (prefs.value.companionSide === "right") return "排版在左";
  if (prefs.value.companionSide === "left") return "排版在右";
  return "仅听歌";
});

const alignRight = computed(() => prefs.value.companionSide === "left");
const companionHidden = computed(() => prefs.value.companionSide === "hidden");
const companionCollapsed = computed(() => prefs.value.companionCollapsed);

function toggleCompanionCollapsed() {
  const next = !prefs.value.companionCollapsed;
  if (!next) hasUnreadWhisper.value = false;
  updatePrefs({ companionCollapsed: next });
}

const music = computed(() => props.live.music.value);
const companion = computed(() => props.live.companion.value);
const displaySeconds = computed(() => props.live.displayPositionSeconds.value);
const activeLyricIndex = computed(() => props.live.activeLyricIndex.value);

const hasActiveTrack = computed(() => music.value.target !== "none" && Boolean(music.value.title));
const isPlaying = computed(() => music.value.playing);
const isSystemSource = computed(() => music.value.target === "system");
const hasTimeline = computed(
  () => music.value.hasTimeline && music.value.durationSeconds > 0,
);
const canSeek = computed(() => music.value.canSeek && hasTimeline.value);

const progressPercent = computed(() => {
  const ratio = props.live.progressRatio.value;
  if (ratio === null || !hasTimeline.value) return 0;
  return Math.max(0, Math.min(100, ratio * 100));
});

const currentTimeText = computed(() =>
  hasTimeline.value ? formatTimeSeconds(displaySeconds.value) : "--:--",
);
const totalTimeText = computed(() =>
  hasTimeline.value ? formatTimeSeconds(music.value.durationSeconds) : "--:--",
);

const sourceChipLabel = computed(() => {
  if (!hasActiveTrack.value) {
    if (props.demo) return "演示画卷 · 静音";
    return props.live.snapshotAvailable.value ? "等待音乐信号" : "未连接桌宠音乐引擎";
  }
  if (isSystemSource.value) {
    return music.value.sourceLabel ? `系统媒体 · ${music.value.sourceLabel}` : "系统媒体";
  }
  return props.demo ? "演示画卷 · 书桌本地" : "书桌本地歌单";
});

const artistBadgeText = computed(() => {
  if (!hasActiveTrack.value) return props.characterName;
  if (music.value.artist) return music.value.artist;
  return isSystemSource.value ? music.value.sourceLabel || "正在播放" : "本地藏曲";
});

const titleMonogram = computed(() => {
  const title = music.value.title.trim();
  return title ? title.slice(0, 1) : "♪";
});

const coverUrl = computed(() =>
  music.value.cover.ok && music.value.cover.dataUrl ? music.value.cover.dataUrl : "",
);

const lyricLines = computed(() => music.value.lyrics.lines);

const activeLine = computed(() => {
  if (lyricLines.value.length === 0) return null;
  if (activeLyricIndex.value >= 0) return lyricLines.value[activeLyricIndex.value];
  // Honest static opening line when timeline is unavailable or before intro
  return lyricLines.value[0];
});

const nextLine = computed(() => {
  if (lyricLines.value.length <= 1) return null;
  if (activeLyricIndex.value >= 0) {
    return lyricLines.value[activeLyricIndex.value + 1] ?? null;
  }
  return lyricLines.value[1] ?? null;
});

const activeLineKey = computed(() => {
  if (!activeLine.value) return "empty";
  return `${music.value.trackKey}:${activeLyricIndex.value}:${activeLine.value.text}`;
});

const isLyricsLoading = computed(() => {
  const status = music.value.lyrics.status;
  return (
    props.live.actionBusy.lyrics ||
    status === "loading" ||
    status === "pending" ||
    status === "searching" ||
    status === "uploading" ||
    status === "processing"
  );
});

const lyricStatusCaption = computed(() => {
  const lyrics = music.value.lyrics;
  if (isLyricsLoading.value) return "正在寻词…";
  if (lyrics.status === "error") return "歌词获取失败";
  if (lyrics.lines.length === 0) {
    return hasActiveTrack.value ? "暂无同步歌词" : "";
  }
  if (!hasTimeline.value) {
    return "无时间轴 · 展示静态全词";
  }
  return "";
});

const lyricSourceSummary = computed(() => {
  const lyrics = music.value.lyrics;
  if (isLyricsLoading.value) return "正在检索歌词…";
  if (lyrics.lines.length === 0) {
    return hasActiveTrack.value ? "暂未匹配到歌词" : "等待歌曲播放";
  }
  const rawSource = lyrics.source.trim();
  const sourceText = rawSource ? rawSource : "本地歌词";
  return `${sourceText} · ${lyrics.lines.length} 句`;
});

function rowDistanceAttr(index: number): string {
  if (activeLyricIndex.value < 0) return "static";
  const dist = Math.abs(index - activeLyricIndex.value);
  if (dist === 0) return "0";
  if (dist === 1) return "1";
  if (dist === 2) return "2";
  return "far";
}

function scrollToActiveLyric(smooth = true) {
  const container = lyricsScrollEl.value;
  if (!container || activeLyricIndex.value < 0) return;
  const activeEl = container.querySelector<HTMLElement>(
    `[data-lyric-index="${activeLyricIndex.value}"]`,
  );
  if (!activeEl) return;
  const targetTop =
    activeEl.offsetTop - container.clientHeight * 0.4 + activeEl.clientHeight * 0.5;
  if (typeof container.scrollTo === "function") {
    container.scrollTo({
      top: Math.max(0, targetTop),
      behavior: smooth ? "smooth" : "auto",
    });
  } else {
    container.scrollTop = Math.max(0, targetTop);
  }
}

watch(
  () => music.value.trackKey,
  () => {
    manualScrollLock.value = false;
    if (scrollUnlockTimer) {
      clearTimeout(scrollUnlockTimer);
      scrollUnlockTimer = null;
    }
  },
);

watch(
  () => [activeLyricIndex.value, prefs.value.lyricsMode, music.value.trackKey],
  async () => {
    if (prefs.value.lyricsMode !== "scroll" || manualScrollLock.value) return;
    await nextTick();
    scrollToActiveLyric(true);
  },
);

function onLyricsUserBrowse() {
  if (prefs.value.lyricsMode !== "scroll") return;
  manualScrollLock.value = true;
  if (scrollUnlockTimer) clearTimeout(scrollUnlockTimer);
  scrollUnlockTimer = setTimeout(() => {
    manualScrollLock.value = false;
    scrollUnlockTimer = null;
    scrollToActiveLyric(true);
  }, 3500);
}

async function onLyricRowClick(index: number) {
  if (!canSeek.value) return;
  const line = lyricLines.value[index];
  if (!line || !Number.isFinite(line.timeSeconds)) return;
  await props.live.seekTo(line.timeSeconds);
}

async function onHairlineClick(event: MouseEvent) {
  if (!canSeek.value || !hairlineTrackEl.value || !music.value.durationSeconds) {
    return;
  }
  const rect = hairlineTrackEl.value.getBoundingClientRect();
  if (rect.width <= 0) return;
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  await props.live.seekTo(ratio * music.value.durationSeconds);
}

// Live transparent portrait synced with pet window's active outfit & expression
const packIdRef = computed(
  () => companion.value.characterPackId || props.characterPackId || "",
);
const outfitIdRef = computed(() => companion.value.outfitId || "default");
const emotionIdRef = computed(() => {
  if (companion.value.expressionId) return companion.value.expressionId;
  if (props.characterBusy) return "思考中";
  if (isPlaying.value) return "听歌中";
  return "正常";
});
const fallbackPortraitRef = computed(() => props.fallbackPortraitUrl || "");

const portrait = useCompanionPortrait(
  packIdRef,
  outfitIdRef,
  emotionIdRef,
  fallbackPortraitRef,
  props.portraitPort,
);

const companionDocked = computed(() => props.live.docked.value);
const portraitMotionActive = computed(
  () => isPlaying.value || companion.value.musicMotionActive,
);

const companionPresenceLabel = computed(() => {
  if (props.characterBusy || companion.value.sending) return "正在认真听你说…";
  if (companionDocked.value) {
    return isPlaying.value ? "在角落陪你听歌" : "在书桌角落陪你";
  }
  return isPlaying.value ? "在桌面一起听歌" : "在桌面自由活动";
});

const displayWhisper = computed(() => {
  if (pokeLine.value) return pokeLine.value;
  if (props.characterBusy || companion.value.sending) return "正在认真听你说…";
  const reply = (props.lastReplyText || "").trim();
  if (reply) return reply;
  return isPlaying.value
    ? "静静陪你听完这一首，想聊天随时打字就好。"
    : "书桌这边很安静，放首歌一起听吗？";
});

const coListenContext = computed(() => ({
  hasActiveTrack: hasActiveTrack.value,
  title: music.value.title,
  artist: music.value.artist,
  activeLyric: activeLine.value?.text ?? "",
}));

const coListenChipLabel = computed(() =>
  buildCoListenChipLabel(coListenContext.value, attachCoListenContext.value),
);

const visibleThreadTurns = computed<CornerThreadTurn[]>(() => {
  const incoming = props.recentTurns ?? [];
  const list = [...incoming];
  const echo = localEchoTurn.value;
  if (echo) {
    const alreadyMirrored = list.some(
      (item) => item.role === "user" && item.text.trim() === echo.text.trim(),
    );
    if (!alreadyMirrored) {
      list.push(echo);
    }
  }
  return list.slice(-4);
});

const showInlineThread = computed(
  () =>
    !pokeLine.value &&
    (hasChattedInCorner.value ||
      Boolean(localEchoTurn.value) ||
      visibleThreadTurns.value.some((item) => item.streaming)),
);

const showThinkingBubble = computed(() => {
  if (!(props.characterBusy || companion.value.sending)) return false;
  const last = visibleThreadTurns.value[visibleThreadTurns.value.length - 1];
  return !(last && last.role === "assistant" && last.streaming && last.text.trim());
});

const collapsedPreviewText = computed(() => {
  if (!hasUnreadWhisper.value) return "";
  const reply = (props.lastReplyText || "").replace(/\s+/g, " ").trim();
  if (!reply) return "";
  return reply.length > 14 ? `${reply.slice(0, 13)}…` : reply;
});

const inlineChatError = computed(() => localChatError.value || props.chatError || "");

function toggleCoListenContext() {
  attachCoListenContext.value = !attachCoListenContext.value;
  bumpActivity();
}

watch(
  () => props.lastReplyText,
  (next, prev) => {
    if (next && next !== prev && prefs.value.companionCollapsed) {
      hasUnreadWhisper.value = true;
    }
  },
);

watch(
  () => props.recentTurns,
  (turns) => {
    const echo = localEchoTurn.value;
    if (
      echo &&
      turns?.some((item) => item.role === "user" && item.text.trim() === echo.text.trim())
    ) {
      localEchoTurn.value = null;
    }
    if (showInlineThread.value) {
      void nextTick(() => {
        if (threadScrollEl.value) {
          threadScrollEl.value.scrollTop = threadScrollEl.value.scrollHeight;
        }
      });
    }
  },
  { deep: true },
);

watch(
  () => props.chatError,
  (err) => {
    if (!err) return;
    localChatError.value = err;
    if (chatErrorTimer) clearTimeout(chatErrorTimer);
    chatErrorTimer = setTimeout(() => {
      localChatError.value = "";
    }, 4000);
  },
);

const POKE_LINES_MUSIC = [
  "这句旋律真温柔，陪你一起慢慢听。",
  "我在书桌这头乖乖听着呢，随时叫我。",
  "换了新壁纸的话，可以把排版切到另一边避让画面呀。",
];
const POKE_LINES_IDLE = [
  "书桌这边很安静，放首歌一起听吗？",
  "我就在角落里，想聊天随时打字就好。",
];

function pokeCompanion() {
  bumpActivity();
  pokeActive.value = true;
  if (prefs.value.companionCollapsed) {
    updatePrefs({ companionCollapsed: false });
  }
  hasUnreadWhisper.value = false;
  const pool = isPlaying.value ? POKE_LINES_MUSIC : POKE_LINES_IDLE;
  pokeLine.value = pool[Math.floor(Math.random() * pool.length)];
  if (pokeTimer) clearTimeout(pokeTimer);
  pokeTimer = setTimeout(() => {
    pokeActive.value = false;
  }, 420);
}

const volumePercent = computed(() => Math.round((music.value.musicVolume ?? 0.7) * 100));

async function onVolumeInput(event: Event) {
  const input = event.target as HTMLInputElement;
  const value = Number(input.value);
  if (!Number.isFinite(value)) return;
  await props.live.setMusicVolume(Math.max(0, Math.min(1, value / 100)));
}

function submitQuickChat() {
  const text = chatDraft.value.trim();
  if (!text) return;
  const payload = composeCoListenMessage(
    text,
    coListenContext.value,
    attachCoListenContext.value,
  );
  hasUnreadWhisper.value = false;
  hasChattedInCorner.value = true;
  pokeLine.value = "";
  localChatError.value = "";
  localEchoTurn.value = {
    id: `local-${Date.now()}`,
    role: "user",
    text,
  };
  chatDraft.value = "";
  emit("send-chat", payload);
  void nextTick(() => {
    if (threadScrollEl.value) {
      threadScrollEl.value.scrollTop = threadScrollEl.value.scrollHeight;
    }
  });
}

const feedbackBanner = computed(
  () => props.live.dockError.value || props.live.actionError.value || "",
);

function schedulePvIdle() {
  if (idleTimer) clearTimeout(idleTimer);
  if (!prefs.value.autoZen || chatFocused.value || drawerOpen.value) {
    pvIdle.value = false;
    return;
  }
  idleTimer = setTimeout(() => {
    if (!chatFocused.value && !drawerOpen.value) {
      pvIdle.value = true;
    }
  }, 3400);
}

function bumpActivity() {
  if (pvIdle.value) pvIdle.value = false;
  schedulePvIdle();
}

watch([chatFocused, drawerOpen], () => {
  if (chatFocused.value || drawerOpen.value) {
    pvIdle.value = false;
    if (idleTimer) clearTimeout(idleTimer);
  } else {
    schedulePvIdle();
  }
});

function onCornerKeydown(event: KeyboardEvent) {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  if (typeof document !== "undefined" && document.querySelector("dialog[open]")) return;
  const target = event.target as HTMLElement | null;
  if (
    target &&
    (target.tagName === "INPUT" ||
      target.tagName === "TEXTAREA" ||
      target.tagName === "SELECT" ||
      target.isContentEditable)
  ) {
    return;
  }
  if (!hasActiveTrack.value || !music.value.controllable) return;
  if (event.code === "Space" || event.key === " ") {
    event.preventDefault();
    bumpActivity();
    void props.live.togglePlay();
  } else if (event.key === "ArrowLeft") {
    event.preventDefault();
    bumpActivity();
    void props.live.previousTrack();
  } else if (event.key === "ArrowRight") {
    event.preventDefault();
    bumpActivity();
    void props.live.nextTrack();
  }
}

onMounted(() => {
  void props.live.requestSnapshot();
  schedulePvIdle();
  window.addEventListener("keydown", onCornerKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onCornerKeydown);
  if (idleTimer) clearTimeout(idleTimer);
  if (pokeTimer) clearTimeout(pokeTimer);
  if (scrollUnlockTimer) clearTimeout(scrollUnlockTimer);
  if (chatErrorTimer) clearTimeout(chatErrorTimer);
});
</script>

<template>
  <section
    class="her-corner"
    :class="{
      'is-align-right': alignRight,
      'is-companion-hidden': companionHidden,
      'is-pv-idle': pvIdle,
    }"
    aria-label="她的角落"
    @pointermove="bumpActivity"
    @pointerdown="bumpActivity"
    @keydown="bumpActivity"
  >
    <div v-if="prefs.scrimEnabled" class="her-corner__scrim" aria-hidden="true"></div>

    <!-- Top floating quiet bar -->
    <header class="her-corner__topbar">
      <div class="her-corner__status-cluster">
        <span class="her-corner__source-chip">
          <span
            class="her-corner__live-dot"
            :class="{
              'is-playing': isPlaying,
              'is-paused': hasActiveTrack && !isPlaying,
            }"
          ></span>
          {{ sourceChipLabel }}
        </span>
      </div>

      <div class="her-corner__toolbar">
        <button
          type="button"
          class="corner-ghost-btn"
          data-corner-action="vinyl"
          :class="{ 'is-active': prefs.vinylVisible }"
          :aria-pressed="prefs.vinylVisible"
          title="显示或隐藏悬浮黑胶圆盘"
          @click="toggleVinyl"
        >
          <Icon name="disc" :size="14" />
          <span>{{ prefs.vinylVisible ? "圆盘开" : "纯净画卷" }}</span>
        </button>

        <button
          type="button"
          class="corner-ghost-btn"
          data-corner-action="lyrics-mode"
          :class="{ 'is-active': prefs.lyricsMode === 'scroll' }"
          :aria-pressed="prefs.lyricsMode === 'scroll'"
          title="切换电影字幕态 / 景深歌词卷"
          @click="toggleLyricsMode"
        >
          <Icon name="lyrics" :size="14" />
          <span>{{ prefs.lyricsMode === "scroll" ? "歌词卷" : "电影字幕" }}</span>
        </button>

        <button
          type="button"
          class="corner-ghost-btn"
          data-corner-action="position"
          title="切换歌词与陪伴胶囊左右排版以避让壁纸主体"
          @click="swapCompanionSide"
        >
          <Icon name="swap" :size="14" />
          <span>{{ companionPosLabel }}</span>
        </button>

        <button
          type="button"
          class="corner-ghost-btn"
          data-corner-action="appearance"
          title="切换自定义壁纸与主题"
          @click="$emit('open-appearance')"
        >
          <Icon name="palette" :size="14" />
          <span>壁纸</span>
        </button>
      </div>
    </header>

    <!-- Main frameless stage -->
    <div class="her-corner__stage">
      <!-- Editorial music column -->
      <div class="her-corner__editorial">
        <div v-if="prefs.vinylVisible" class="her-corner__vinyl-wrap">
          <div
            class="corner-vinyl"
            :class="{ 'is-spinning': isPlaying }"
            aria-hidden="true"
          >
            <div class="corner-vinyl__label">
              <img
                v-if="coverUrl"
                class="corner-vinyl__cover"
                :src="coverUrl"
                alt=""
              />
              <span v-else class="corner-vinyl__monogram">{{ titleMonogram }}</span>
            </div>
          </div>
        </div>

        <div class="her-corner__meta-row">
          <span class="her-corner__artist-badge">{{ artistBadgeText }}</span>
          <span v-if="music.album" class="her-corner__album-caption">
            {{ music.album }}
          </span>
        </div>

        <h1 class="her-corner__title">
          {{ hasActiveTrack ? music.title : "此刻书桌很安静" }}
        </h1>

        <p v-if="!hasActiveTrack" class="her-corner__empty-hint">
          打开 QQ 音乐、网易云音乐等播放器，或把音频放进本地歌单，就能在这里和{{ characterName }}一边听歌一边看词。
        </p>

        <!-- Signature 1px luminous progress hairline -->
        <div class="her-corner__hairline-block">
          <div
            ref="hairlineTrackEl"
            class="her-corner__hairline-track"
            :class="{ 'is-seekable': canSeek }"
            :role="canSeek ? 'slider' : 'presentation'"
            :aria-label="canSeek ? '播放进度' : undefined"
            :aria-valuemin="canSeek ? 0 : undefined"
            :aria-valuemax="canSeek ? Math.round(music.durationSeconds || 0) : undefined"
            :aria-valuenow="canSeek ? Math.round(displaySeconds || 0) : undefined"
            @click="onHairlineClick"
          >
            <div class="her-corner__hairline-base">
              <div
                class="her-corner__hairline-fill"
                :style="{ width: `${progressPercent}%` }"
              ></div>
              <span
                class="her-corner__hairline-glow"
                :style="{ left: `${progressPercent}%` }"
              ></span>
            </div>
          </div>

          <div class="her-corner__time-row">
            <span>
              <template v-if="hasTimeline">
                {{ currentTimeText }} / {{ totalTimeText }}
              </template>
              <template v-else-if="hasActiveTrack">
                实时跟随中 · 无时间轴
              </template>
              <template v-else>
                00:00 / 00:00
              </template>
            </span>
            <span v-if="lyricStatusCaption" class="her-corner__lyric-source-tag">
              {{ lyricStatusCaption }}
            </span>
          </div>
        </div>

        <!-- Mode 1: Cinema subtitle lyrics -->
        <div
          v-if="prefs.lyricsMode === 'subtitle'"
          class="her-corner__subtitle-box"
          data-lyrics-view="subtitle"
        >
          <Transition name="corner-lyric-fade" mode="out-in">
            <div v-if="activeLine" :key="activeLineKey" class="her-corner__subtitle-line">
              <p class="her-corner__subtitle-primary">{{ activeLine.text }}</p>
              <p v-if="activeLine.translation" class="her-corner__subtitle-secondary">
                {{ activeLine.translation }}
              </p>
            </div>
            <div v-else key="none" class="her-corner__subtitle-line">
              <p class="her-corner__subtitle-secondary">
                {{
                  !hasActiveTrack
                    ? "静待旋律响起…"
                    : isLyricsLoading
                      ? "正在寻觅对应歌词…"
                      : "暂未找到歌词"
                }}
              </p>
            </div>
          </Transition>

          <p v-if="nextLine" class="her-corner__subtitle-next">
            {{ nextLine.text }}
          </p>

          <div v-if="hasActiveTrack" class="her-corner__lyric-inline-actions">
            <button
              v-if="lyricLines.length > 0"
              type="button"
              class="corner-text-link"
              @click="toggleLyricsMode"
            >
              展开全词 ({{ lyricLines.length }} 句)
            </button>
            <button
              type="button"
              class="corner-text-link"
              :disabled="live.actionBusy.lyrics"
              @click="live.refreshLyrics()"
            >
              重新搜词
            </button>
          </div>
        </div>

        <!-- Mode 2: Depth-of-field lyric scroll -->
        <div
          v-else
          class="her-corner__lyrics-scroll-wrap"
          data-lyrics-view="scroll"
        >
          <div
            ref="lyricsScrollEl"
            class="her-corner__lyrics-scroll"
            @wheel.passive="onLyricsUserBrowse"
            @touchstart.passive="onLyricsUserBrowse"
          >
            <template v-if="lyricLines.length > 0">
              <button
                v-for="(line, index) in lyricLines"
                :key="line.key"
                type="button"
                class="her-corner__lyric-row"
                :class="{
                  'is-clickable': canSeek && Number.isFinite(line.timeSeconds),
                  'is-static': activeLyricIndex < 0,
                }"
                :data-lyric-index="index"
                :data-distance="rowDistanceAttr(index)"
                @click="onLyricRowClick(index)"
              >
                <span class="her-corner__lyric-row-primary">{{ line.text }}</span>
                <span v-if="line.translation" class="her-corner__lyric-row-secondary">
                  {{ line.translation }}
                </span>
              </button>
            </template>
            <p v-else class="her-corner__subtitle-secondary">
              {{
                !hasActiveTrack
                  ? "播放歌曲后这里会展开完整歌词卷。"
                  : isLyricsLoading
                    ? "正在寻觅对应歌词…"
                    : "暂未找到这首歌的歌词，可以点下方按钮重新搜索。"
              }}
            </p>
          </div>
        </div>
      </div>

      <!-- Scheme A: compact frosted companion whisper capsule (never covers the wallpaper) -->
      <aside
        v-if="!companionHidden"
        class="her-corner__companion-zone"
        :class="{ 'is-collapsed': companionCollapsed }"
        :aria-label="`${characterName}的陪伴胶囊`"
      >
        <button
          v-if="companionCollapsed"
          type="button"
          class="her-corner__capsule-pill"
          data-corner-action="expand-capsule"
          :title="`展开${characterName}的陪伴低语`"
          @click="toggleCompanionCollapsed"
        >
          <span
            class="her-corner__avatar-ring is-compact"
            :class="{ 'is-playing': portraitMotionActive }"
          >
            <img
              v-if="portrait.url.value"
              class="her-corner__avatar-img"
              :src="portrait.url.value"
              :alt="characterName"
              draggable="false"
            />
            <span v-else class="her-corner__avatar-fallback">
              {{ characterName.slice(0, 1) }}
            </span>
          </span>
          <span class="her-corner__capsule-pill-name">{{ characterName }}</span>
          <span v-if="collapsedPreviewText" class="her-corner__capsule-pill-preview">
            {{ collapsedPreviewText }}
          </span>
          <span
            class="her-corner__capsule-dot"
            :class="{
              'is-playing': isPlaying,
              'is-unread': hasUnreadWhisper,
            }"
          ></span>
        </button>

        <div v-else class="her-corner__capsule" data-corner-capsule="expanded">
          <div class="her-corner__capsule-head">
            <button
              type="button"
              class="her-corner__avatar-btn"
              :class="{ 'is-poke': pokeActive }"
              :title="`轻轻戳一下${characterName}`"
              @click="pokeCompanion"
            >
              <span
                class="her-corner__avatar-ring"
                :class="{ 'is-playing': portraitMotionActive }"
              >
                <img
                  v-if="portrait.url.value"
                  class="her-corner__avatar-img"
                  :src="portrait.url.value"
                  :alt="characterName"
                  draggable="false"
                />
                <span v-else class="her-corner__avatar-fallback">
                  {{ characterName.slice(0, 1) }}
                </span>
              </span>
            </button>

            <div class="her-corner__capsule-meta">
              <span class="her-corner__capsule-name">{{ characterName }}</span>
              <span class="her-corner__capsule-status">{{ companionPresenceLabel }}</span>
            </div>

            <div class="her-corner__capsule-actions">
              <button
                type="button"
                class="corner-text-link"
                @click="$emit('open-chat')"
              >
                对话页
              </button>
              <button
                type="button"
                class="her-corner__capsule-toggle"
                data-corner-action="collapse-capsule"
                aria-label="收起陪伴胶囊"
                title="收起为轻巧头像徽章"
                @click="toggleCompanionCollapsed"
              >
                <Icon name="chevron" :size="14" />
              </button>
            </div>
          </div>

          <div
            v-if="showInlineThread"
            ref="threadScrollEl"
            class="her-corner__thread"
            role="log"
            aria-live="polite"
            :aria-label="`与${characterName}的共听轻聊`"
          >
            <div
              v-for="turn in visibleThreadTurns"
              :key="turn.id"
              class="her-corner__turn"
              :class="`is-${turn.role}`"
            >
              <span class="her-corner__turn-text">{{ turn.text }}</span>
              <span v-if="turn.streaming" class="her-corner__turn-stream" aria-hidden="true"></span>
            </div>
            <div v-if="showThinkingBubble" class="her-corner__turn is-assistant is-thinking">
              <span class="her-corner__thinking-dots" aria-label="正在回复">
                <i></i><i></i><i></i>
              </span>
            </div>
          </div>
          <p v-else class="her-corner__capsule-whisper" role="status">{{ displayWhisper }}</p>

          <p v-if="inlineChatError" class="her-corner__chat-error" role="alert">
            {{ inlineChatError }}
          </p>

          <div v-if="hasActiveTrack && coListenChipLabel" class="her-corner__context-row">
            <button
              type="button"
              class="her-corner__context-toggle"
              :class="{ 'is-active': attachCoListenContext }"
              :aria-pressed="attachCoListenContext"
              data-corner-action="toggle-colisten-context"
              :title="attachCoListenContext ? '发送时将一并告知当前曲目与歌词，点击关闭' : '点击在发送时一并带上当前曲目与正在唱的这句词'"
              @click="toggleCoListenContext"
            >
              <Icon name="music" :size="11" />
              <span>{{ coListenChipLabel }}</span>
            </button>
          </div>

          <form class="her-corner__chat-pill" @submit.prevent="submitQuickChat">
            <input
              v-model="chatDraft"
              type="text"
              class="her-corner__chat-input"
              :placeholder="`和${characterName}说句话…`"
              :aria-label="`和${characterName}说句话`"
              @focus="chatFocused = true"
              @blur="chatFocused = false"
            />
            <button
              type="submit"
              class="her-corner__chat-send"
              :disabled="!chatDraft.trim()"
            >
              发送
            </button>
          </form>
        </div>
      </aside>
    </div>

    <div v-if="feedbackBanner" class="her-corner__feedback" role="status">
      {{ feedbackBanner }}
    </div>

    <!-- Bottom floating minimal dock -->
    <footer class="her-corner__dock-wrap">
      <div class="her-corner__dock" role="region" aria-label="音乐控制">
        <div class="her-corner__transport">
          <button
            type="button"
            class="corner-ctrl-btn"
            aria-label="上一首"
            title="上一首"
            :disabled="!hasActiveTrack || !music.controllable || live.actionBusy.transport"
            @click="live.previousTrack()"
          >
            <Icon name="prev" :size="16" />
          </button>
          <button
            type="button"
            class="corner-ctrl-btn is-primary"
            :aria-label="isPlaying ? '暂停' : '播放'"
            :title="isPlaying ? '暂停' : '播放'"
            :disabled="(!hasActiveTrack && music.queue.length === 0) || live.actionBusy.transport"
            @click="live.togglePlay()"
          >
            <Icon :name="isPlaying ? 'pause' : 'play'" :size="17" />
          </button>
          <button
            type="button"
            class="corner-ctrl-btn"
            aria-label="下一首"
            title="下一首"
            :disabled="!hasActiveTrack || !music.controllable || live.actionBusy.transport"
            @click="live.nextTrack()"
          >
            <Icon name="next" :size="16" />
          </button>
        </div>

        <span class="her-corner__divider" aria-hidden="true"></span>

        <button
          v-if="!isSystemSource"
          type="button"
          class="corner-ctrl-btn"
          :aria-label="`播放模式：${music.playMode}`"
          :title="`播放模式：${music.playMode}`"
          @click="live.cyclePlayMode()"
        >
          <Icon name="repeat" :size="15" v-if="music.playMode !== '随机播放'" />
          <Icon name="shuffle" :size="15" v-else />
        </button>

        <label class="her-corner__volume" title="独立音乐音量（与角色配音互不影响）">
          <Icon name="volume" :size="15" />
          <input
            type="range"
            min="0"
            max="100"
            step="1"
            class="her-corner__volume-slider"
            aria-label="音乐音量"
            :value="volumePercent"
            @input="onVolumeInput"
          />
          <span class="her-corner__volume-value">{{ volumePercent }}%</span>
        </label>

        <span class="her-corner__divider" aria-hidden="true"></span>

        <div class="her-corner__dock-meta">
          <button
            type="button"
            class="corner-ghost-btn"
            data-corner-action="refresh-lyrics"
            :disabled="!hasActiveTrack || live.actionBusy.lyrics"
            title="强制重新检索当前歌曲歌词"
            @click="live.refreshLyrics()"
          >
            <Icon name="refresh" :size="13" />
            <span>寻词</span>
          </button>

          <button
            type="button"
            class="corner-ghost-btn"
            data-corner-action="queue"
            :class="{ 'is-active': drawerOpen }"
            :aria-expanded="drawerOpen"
            title="打开歌单与音源抽屉"
            @click="drawerOpen = !drawerOpen"
          >
            <Icon name="list" :size="14" />
            <span>歌单{{ music.queue.length ? ` · ${music.queue.length}` : "" }}</span>
          </button>
        </div>
      </div>
    </footer>

    <!-- Slide-over queue & source drawer -->
    <aside v-if="drawerOpen" class="her-corner__drawer" aria-label="歌单与音源">
      <header class="her-corner__drawer-head">
        <h3>歌单与音源</h3>
        <button
          type="button"
          class="corner-ghost-btn is-icon-only"
          aria-label="关闭歌单抽屉"
          @click="drawerOpen = false"
        >
          <Icon name="close" :size="14" />
        </button>
      </header>

      <div class="her-corner__drawer-body">
        <div class="her-corner__drawer-section">
          <div class="her-corner__drawer-label">
            <span>外部系统播放器 (SMTC)</span>
            <span>{{ isSystemSource ? "活跃中" : "待命" }}</span>
          </div>
          <div class="her-corner__track-item" :class="{ 'is-current': isSystemSource }">
            <div class="her-corner__track-meta">
              <span class="her-corner__track-title">
                {{ isSystemSource ? music.title : "未检测到活跃外部播放器" }}
              </span>
              <span class="her-corner__track-artist">
                {{
                  isSystemSource
                    ? [music.artist, music.sourceLabel].filter(Boolean).join(" · ")
                    : "打开 QQ 音乐、网易云音乐、Spotify 等会自动同步"
                }}
              </span>
            </div>
          </div>
        </div>

        <div v-if="hasActiveTrack" class="her-corner__drawer-section">
          <div class="her-corner__drawer-label">
            <span>当前歌词来源</span>
            <button
              type="button"
              class="corner-text-link"
              :disabled="live.actionBusy.lyrics"
              @click="live.refreshLyrics()"
            >
              重新检索
            </button>
          </div>
          <div class="her-corner__drawer-meta-row">
            <span>{{ lyricSourceSummary }}</span>
          </div>
        </div>

        <div class="her-corner__drawer-section">
          <div class="her-corner__drawer-label">
            <span>本地队列 ({{ music.queue.length }})</span>
            <button
              v-if="music.queue.length > 0"
              type="button"
              class="corner-text-link"
              :disabled="live.actionBusy.queue"
              @click="live.clearQueue()"
            >
              清空队列
            </button>
          </div>

          <ul v-if="music.queue.length > 0" class="her-corner__track-list">
            <li v-for="(track, index) in music.queue" :key="track.sourceId">
              <button
                type="button"
                class="her-corner__track-item"
                :class="{
                  'is-current': music.target === 'local' && music.queueIndex === index,
                }"
                @click="live.playQueueTrack(track.sourceId)"
              >
                <div class="her-corner__track-meta">
                  <span class="her-corner__track-title">{{ track.title }}</span>
                  <span class="her-corner__track-artist">
                    {{ track.artist || "本地音频" }}
                  </span>
                </div>
                <Icon
                  v-if="music.target === 'local' && music.queueIndex === index"
                  :name="isPlaying ? 'pause' : 'play'"
                  :size="13"
                />
              </button>
            </li>
          </ul>
          <p v-else class="her-corner__empty-hint" style="font-size: 12px; padding: 6px 4px">
            本地队列暂无曲目。直接打开 QQ 音乐等外部播放器播放即可自动跟随显示歌名、封面与同步歌词。
          </p>
        </div>
      </div>
    </aside>
  </section>
</template>
