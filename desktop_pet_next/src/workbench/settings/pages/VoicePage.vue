<!--
  声音页：她能不能出声、用哪个服务、有哪些声线。

  两种事实分开呈现：
  - 开关、麦克风、音量属于桌宠窗口的运行时，走实时快照读写，是这一页顶部真正的控件；
  - 服务与声线的参数归能力页管理，这里只列真实状态，免得同一项有两个编辑面。

  写入只证明「桌宠窗口执行了命令」，不证明「运行时采纳了」。所以每个开关改完
  都要等快照报出新值才算生效；等不到就如实说没生效，不显示成功。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { SettingsData } from "../data";
import type { SettingsIdentity } from "../capabilities";
import type { VoiceBindingPort } from "../../transport/api";
import {
  base64AudioToBlob,
  bindCharacterVoice,
  clearCharacterVoice,
  readCurrentCharacterVoice,
  readVoiceSettings,
  runProviderTtsTest,
  type CharacterVoiceBinding,
  type VoiceView,
} from "../voice";
import {
  describePetFailure,
  readLiveDesk,
  sameVolume,
  volumeFromPercent,
  volumePercent,
  waitForLive,
  type DeskLivePort,
  type LiveVoice,
} from "../live";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
  identity?: SettingsIdentity;
  /** Live pet-window channel; absent keeps the switches out instead of faked. */
  livePort?: DeskLivePort;
  /** Native character voice binding; absent hides bind/clear controls honestly. */
  voiceBindPort?: VoiceBindingPort;
}>();

const view = ref<VoiceView | null>(null);
const failures = ref<string[]>([]);
const loading = ref(false);
const error = ref("");

const liveVoice = ref<LiveVoice | null>(null);
const liveMessage = ref("");
const busy = ref("");
const liveNotice = ref("");
const liveNoticeTone = ref<"ok" | "warn" | "err" | "neutral">("neutral");
const volumeDraft = ref<number | null>(null);
const volumeDragging = ref(false);
const charBinding = ref<CharacterVoiceBinding | null>(null);
const voiceActionBusy = ref("");
const voiceActionNotice = ref("");
const voiceActionTone = ref<"ok" | "warn" | "err" | "neutral">("neutral");
const previewPlayingKey = ref("");
let previewAudio: HTMLAudioElement | null = null;
let previewObjectUrl = "";
let previewEpoch = 0;

const ready = computed(() => props.connected && props.data !== null);
const live = computed(() => (view.value?.available ? view.value : null));
const canControl = computed(() => Boolean(props.livePort) && liveVoice.value !== null);
const activePackId = computed(() => props.identity?.characterPackId?.trim() || "");
const canBindVoice = computed(() => Boolean(props.voiceBindPort && activePackId.value));
/** The pet window stores 0-1; the slider and the label talk in whole percent. */
const volume = computed(
  () => volumeDraft.value ?? volumePercent(liveVoice.value?.volume ?? null) ?? 0,
);

function message(failure: unknown) {
  return failure instanceof Error ? failure.message : String(failure ?? "");
}

function say(text: string, tone: "ok" | "warn" | "err" | "neutral" = "neutral") {
  liveNotice.value = text;
  liveNoticeTone.value = tone;
}

function sayVoiceAction(text: string, tone: "ok" | "warn" | "err" | "neutral" = "neutral") {
  voiceActionNotice.value = text;
  voiceActionTone.value = tone;
}

function stopAudioPreview() {
  previewEpoch += 1;
  previewPlayingKey.value = "";
  if (previewAudio) {
    previewAudio.pause();
    previewAudio.src = "";
    previewAudio = null;
  }
  if (previewObjectUrl) {
    URL.revokeObjectURL(previewObjectUrl);
    previewObjectUrl = "";
  }
}

/** A switch we cannot read must not be drawn as if it were off. */
function switchLabel(value: boolean | null) {
  if (value === null) return "桌宠窗口没报这项";
  return value ? "开着" : "关着";
}

function applySnapshot(raw: Record<string, unknown>) {
  const desk = readLiveDesk(raw);
  if (!desk.available) {
    liveVoice.value = null;
    liveMessage.value = desk.message;
    return;
  }
  liveVoice.value = desk.voice;
  liveMessage.value = "";
  // A pushed value is the truth, but not while the thumb is under the pointer:
  // a snapshot arriving mid-drag would yank the slider back.
  if (!volumeDragging.value && busy.value !== "setVoiceVolume") volumeDraft.value = null;
}

let stopLive: (() => void) | null = null;

async function startLive() {
  if (!props.livePort) {
    liveMessage.value = "这一版的桌宠窗口没有开放实时通道，开关暂时不可用。";
    return;
  }
  try {
    stopLive = await props.livePort.subscribe(applySnapshot);
    // The pet window pushes on change only, so a page opened after the last
    // change would stay blank. Ask once; the answer is the snapshot, not the
    // receipt, so an unreached reply is not an error here.
    void props.livePort.command("requestSnapshot").catch(() => undefined);
  } catch (failure) {
    liveMessage.value = `没能订上桌宠窗口的实时状态：${message(failure)}`;
  }
}

async function load() {
  if (!props.data) return;
  loading.value = true;
  error.value = "";
  try {
    const result = await readVoiceSettings(props.data, props.identity);
    view.value = result.view;
    failures.value = result.failures;
    if (!result.view.available) error.value = result.view.message;
  } catch (failure) {
    view.value = null;
    failures.value = [];
    error.value = message(failure);
  } finally {
    loading.value = false;
  }
  await loadCharacterBinding();
}

async function loadCharacterBinding() {
  if (!props.voiceBindPort || !activePackId.value) {
    charBinding.value = null;
    return;
  }
  try {
    charBinding.value = await readCurrentCharacterVoice(props.voiceBindPort, activePackId.value);
  } catch {
    charBinding.value = null;
  }
}

async function testServiceOrProfile(providerId: string, profileId = "", label = "") {
  if (!props.data) return;
  const key = profileId ? `profile:${providerId}:${profileId}` : `service:${providerId}`;
  if (previewPlayingKey.value === key) {
    stopAudioPreview();
    sayVoiceAction("试听已停止。", "neutral");
    return;
  }
  stopAudioPreview();
  const token = previewEpoch;
  voiceActionBusy.value = `tts:${key}`;
  sayVoiceAction(`正在请求「${label || profileId || providerId}」合成试听…`, "neutral");
  try {
    const result = await runProviderTtsTest(
      props.data,
      {
        providerId,
        voiceProfileId: profileId || undefined,
        characterPackId: activePackId.value || undefined,
      },
      props.identity,
    );
    if (token !== previewEpoch) return;
    const blob = base64AudioToBlob(result.audioBase64, result.mediaType);
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    previewObjectUrl = url;
    previewAudio = audio;
    previewPlayingKey.value = key;
    audio.addEventListener("ended", () => {
      if (token === previewEpoch) stopAudioPreview();
    });
    audio.addEventListener("error", () => {
      if (token === previewEpoch) {
        stopAudioPreview();
        sayVoiceAction("音频播放失败。", "err");
      }
    });
    await audio.play();
    if (token !== previewEpoch) return;
    const targetName = result.voiceProfileName || result.voiceProfileId || label || providerId;
    sayVoiceAction(`正在播放「${targetName}」试听（${result.audioBytes} 字节）。`, "ok");
  } catch (failure) {
    if (token !== previewEpoch) return;
    stopAudioPreview();
    sayVoiceAction(`试听失败：${message(failure)}`, "err");
  } finally {
    if (voiceActionBusy.value === `tts:${key}`) voiceActionBusy.value = "";
  }
}

async function assignProfile(providerId: string, profileId: string, profileName: string) {
  if (!props.voiceBindPort || !activePackId.value) return;
  voiceActionBusy.value = `bind:${providerId}:${profileId}`;
  try {
    const updated = await bindCharacterVoice(props.voiceBindPort, activePackId.value, providerId, profileId);
    if (updated) charBinding.value = updated;
    else await loadCharacterBinding();
    sayVoiceAction(`已将当前角色声线设为「${profileName || profileId}」，并通知桌宠刷新。`, "ok");
  } catch (failure) {
    sayVoiceAction(`绑定声线失败：${message(failure)}`, "err");
  } finally {
    voiceActionBusy.value = "";
  }
}

async function unbindCharacterVoice() {
  if (!props.voiceBindPort || !activePackId.value) return;
  voiceActionBusy.value = "unbind";
  try {
    const updated = await clearCharacterVoice(props.voiceBindPort, activePackId.value);
    if (updated) charBinding.value = updated;
    else await loadCharacterBinding();
    sayVoiceAction("已清除当前角色的绑定声线，恢复默认声线。", "ok");
  } catch (failure) {
    sayVoiceAction(`清除绑定失败：${message(failure)}`, "err");
  } finally {
    voiceActionBusy.value = "";
  }
}

async function setSwitch(
  command: string,
  field: "enabled" | "inputEnabled",
  label: string,
  next: boolean,
) {
  if (!props.livePort) return;
  busy.value = command;
  liveNotice.value = "";
  try {
    const receipt = await props.livePort.command(command, next);
    if (!receipt.ok) {
      const now = switchLabel(liveVoice.value?.[field] ?? null);
      say(
        `${label}没改成功：${describePetFailure(receipt.reason, receipt.status)}（桌宠窗口现在报「${now}」）`,
        "err",
      );
      return;
    }
    const waited = await waitForLive({
      read: () => liveVoice.value,
      accept: (value) => value[field] === next,
    });
    if (!waited.ok) {
      say(
        `${label}命令执行了，但桌宠窗口仍报「${switchLabel(waited.value?.[field] ?? null)}」，没有真的生效。`,
        "warn",
      );
      return;
    }
    say(`${label}${next ? "已打开" : "已关闭"}。`, "ok");
  } catch (failure) {
    say(`${label}没改成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

async function commitVolume(next: number) {
  if (!props.livePort) return;
  const target = volumeFromPercent(next);
  busy.value = "setVoiceVolume";
  liveNotice.value = "";
  volumeDraft.value = Math.round(volumePercent(target) ?? 0);
  try {
    const receipt = await props.livePort.command("setVoiceVolume", target);
    if (!receipt.ok) {
      say(`音量没改成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    const waited = await waitForLive({
      read: () => liveVoice.value,
      accept: (value) => sameVolume(value.volume, target),
    });
    if (!waited.ok) {
      const shown = volumePercent(waited.value?.volume ?? null);
      say(
        typeof shown === "number"
          ? `桌宠窗口把音量落成了 ${shown}%，不是请求的 ${Math.round(target * 100)}%。`
          : "桌宠窗口没有回报新的音量。",
        "warn",
      );
      return;
    }
    say(`音量已设为 ${Math.round(target * 100)}%。`, "ok");
  } catch (failure) {
    say(`音量没改成功：${message(failure)}`, "err");
  } finally {
    volumeDraft.value = null;
    volumeDragging.value = false;
    busy.value = "";
  }
}

function onVolumeInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  if (!Number.isFinite(value)) return;
  volumeDragging.value = true;
  volumeDraft.value = Math.round(value);
}

async function runTts(command: "testTts" | "stopTts") {
  if (!props.livePort) return;
  const label = command === "testTts" ? "试听" : "停止";
  busy.value = command;
  liveNotice.value = "";
  try {
    const receipt = await props.livePort.command(command, undefined, {
      timeoutMs: command === "testTts" ? 12000 : 4000,
    });
    if (!receipt.ok) {
      say(`${label}没成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    say(command === "testTts" ? "试听已经在桌宠窗口播放。" : "语音已停止。", "ok");
  } catch (failure) {
    say(`${label}没成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

onMounted(() => {
  void load();
  void startLive();
});

watch(activePackId, () => {
  void loadCharacterBinding();
});

onBeforeUnmount(() => {
  stopAudioPreview();
  stopLive?.();
  stopLive = null;
});
</script>

<template>
  <div class="voice-page">
    <p v-if="!ready" class="state-block">
      未连接后端，语音服务与声线读不到；下面这些开关仍然改的是桌宠窗口。
    </p>

    <section class="block">
      <header class="block-head">
        <h2>她现在出不出声</h2>
        <span class="block-meta">
          {{ liveVoice ? "桌宠窗口的实时状态" : "实时状态未到" }}
        </span>
      </header>
      <p v-if="liveMessage" class="note warn">{{ liveMessage }}</p>
      <p v-if="liveVoice && liveVoice.enabled === null" class="note warn">
        桌宠窗口没有回报语音开关，这一版不显示开关。
      </p>
      <ul v-if="liveVoice" class="rows">
        <li v-if="liveVoice.enabled !== null" class="list-row">
          <span class="list-main">语音输出</span>
          <span class="list-meta">
            {{
              liveVoice.speaking
                ? "正在说话"
                : liveVoice.enabled
                  ? "开着，她可以出声"
                  : "关着，只用文字"
            }}
          </span>
          <button
            type="button"
            class="text-button"
            :aria-pressed="liveVoice.enabled"
            :disabled="!canControl || busy !== ''"
            @click="
              setSwitch('setVoiceEnabled', 'enabled', '语音输出', !liveVoice.enabled)
            "
          >
            {{ busy === "setVoiceEnabled" ? "改中…" : liveVoice.enabled ? "关掉" : "打开" }}
          </button>
        </li>
        <li v-if="liveVoice.inputEnabled !== null" class="list-row">
          <span class="list-main">麦克风</span>
          <span class="list-meta">
            {{ liveVoice.inputEnabled ? "开着，她听得到你说话" : "关着，只听文字" }}
          </span>
          <button
            type="button"
            class="text-button"
            :aria-pressed="liveVoice.inputEnabled"
            :disabled="!canControl || busy !== ''"
            @click="
              setSwitch('setVoiceInputEnabled', 'inputEnabled', '麦克风', !liveVoice.inputEnabled)
            "
          >
            {{
              busy === "setVoiceInputEnabled"
                ? "改中…"
                : liveVoice.inputEnabled
                  ? "关掉"
                  : "打开"
            }}
          </button>
        </li>
        <li v-if="liveVoice.volume !== null" class="list-row">
          <span class="list-main">音量</span>
          <input
            class="slider"
            type="range"
            min="0"
            max="100"
            step="1"
            aria-label="语音音量"
            :value="volume"
            :disabled="!canControl || busy !== ''"
            @input="onVolumeInput"
            @change="commitVolume(volume)"
          />
          <span class="list-tag">
            {{ busy === "setVoiceVolume" ? "改中…" : `${volume}%` }}
          </span>
        </li>
        <li class="list-row">
          <span class="list-main">试一下</span>
          <span class="list-meta">
            {{
              liveVoice.ttsActive
                ? `正在播放${liveVoice.queueLength > 0 ? `，还有 ${liveVoice.queueLength} 段排队` : ""}`
                : "在桌宠窗口放一小段语音，确认她真的能出声"
            }}
          </span>
          <button
            type="button"
            class="text-button"
            :disabled="!canControl || busy !== ''"
            @click="runTts('testTts')"
          >
            {{ busy === "testTts" ? "播放中…" : "试听" }}
          </button>
          <button
            type="button"
            class="text-button"
            :disabled="!canControl || busy !== ''"
            @click="runTts('stopTts')"
          >
            停止
          </button>
        </li>
        <li v-if="liveVoice.serviceEnabled !== null" class="list-row">
          <span class="list-main">语音服务</span>
          <span class="list-meta">{{ liveVoice.serviceEndpoint || "没有服务地址" }}</span>
          <span class="list-tag" :data-tone="liveVoice.serviceEnabled ? 'ok' : 'err'">
            {{ liveVoice.serviceEnabled ? "可用" : "已关闭" }}
          </span>
        </li>
      </ul>
      <p
        v-if="liveNotice"
        class="note"
        :class="liveNoticeTone === 'err' ? 'error' : liveNoticeTone === 'warn' ? 'warn' : ''"
      >
        {{ liveNotice }}
      </p>
    </section>

    <template v-if="ready">
      <div class="summary" :data-tone="live?.tone ?? 'neutral'">
        <div class="summary-head">
          <h2>用哪个服务、有哪些声线</h2>
          <button type="button" class="text-button" :disabled="loading" @click="load">
            {{ loading ? "读取中…" : "重新读取" }}
          </button>
        </div>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="live?.tone ?? 'neutral'" aria-hidden="true"></span>
          <strong>{{ loading && !live ? "正在读取…" : live?.summary ?? "未知" }}</strong>
        </p>
        <p v-if="error" class="note error" role="alert">{{ error }}</p>
        <p v-for="item in failures" :key="item" class="note warn">{{ item }}</p>
        <p
          v-if="voiceActionNotice"
          class="note"
          :class="voiceActionTone === 'err' ? 'error' : voiceActionTone === 'warn' ? 'warn' : ''"
        >
          {{ voiceActionNotice }}
        </p>
      </div>

      <section v-if="live && live.tts.length" class="block">
        <header class="block-head">
          <h2>语音合成</h2>
          <span class="block-meta">{{ live.tts.length }} 个服务</span>
        </header>
        <ul class="rows">
          <li v-for="service in live.tts" :key="service.id" class="list-row">
            <span class="list-main">{{ service.name }}</span>
            <span class="list-meta">
              {{ service.endpoint || "没有服务地址" }}
              <template v-if="service.usedBy">· 用于{{ service.usedBy }}</template>
            </span>
            <span v-if="service.reason" class="list-meta">{{ service.reason }}</span>
            <span class="list-tag" :data-tone="service.tone">{{ service.statusLabel }}</span>
            <button
              type="button"
              class="text-button"
              :disabled="voiceActionBusy !== '' && voiceActionBusy !== `tts:service:${service.id}`"
              @click="testServiceOrProfile(service.id, '', service.name)"
            >
              {{
                previewPlayingKey === `service:${service.id}`
                  ? "停止"
                  : voiceActionBusy === `tts:service:${service.id}`
                    ? "合成中…"
                    : "试听"
              }}
            </button>
          </li>
        </ul>
      </section>

      <section v-if="live && live.asr.length" class="block">
        <header class="block-head">
          <h2>语音识别</h2>
          <span class="block-meta">{{ live.asr.length }} 个服务</span>
        </header>
        <ul class="rows">
          <li v-for="service in live.asr" :key="service.id" class="list-row">
            <span class="list-main">{{ service.name }}</span>
            <span class="list-meta">
              {{ service.endpoint || "没有服务地址" }}
              <template v-if="service.usedBy">· 用于{{ service.usedBy }}</template>
            </span>
            <span v-if="service.reason" class="list-meta">{{ service.reason }}</span>
            <span class="list-tag" :data-tone="service.tone">{{ service.statusLabel }}</span>
          </li>
        </ul>
      </section>

      <section v-if="live && live.groups.length" class="block">
        <header class="block-head">
          <h2>可用声线</h2>
          <span class="block-meta">{{ live.profileTotal }} 个</span>
          <button
            v-if="canBindVoice && charBinding?.profileId"
            type="button"
            class="text-button"
            :disabled="voiceActionBusy !== ''"
            @click="unbindCharacterVoice"
          >
            {{ voiceActionBusy === "unbind" ? "清除中…" : "清除当前角色绑定" }}
          </button>
        </header>
        <p v-if="canBindVoice" class="note">
          当前角色（{{ charBinding?.packName || activePackId }}）：
          <template v-if="charBinding?.profileId">
            已绑定 <strong>{{ charBinding.profileId }}</strong>（{{ charBinding.provider || "未知服务" }}）
          </template>
          <template v-else>未单独绑定声线（走默认声线）</template>
        </p>
        <div v-for="group in live.groups" :key="group.providerId" class="profile-group">
          <p class="group-head">{{ group.providerName }} · {{ group.profiles.length }} 个</p>
          <ul class="rows">
            <li v-for="profile in group.profiles" :key="profile.id" class="list-row">
              <span class="list-main">{{ profile.name }}</span>
              <span class="list-meta">{{ profile.detail || "没有参考音频" }}</span>
              <span
                v-if="charBinding?.profileId === profile.id && (!charBinding?.provider || charBinding.provider === profile.providerId)"
                class="list-tag"
                data-tone="ok"
              >
                当前角色使用中
              </span>
              <span class="list-tag" :data-tone="profile.emotionSamples > 0 ? 'ok' : 'neutral'">
                {{ profile.emotionSamples > 0 ? `${profile.emotionSamples} 个情绪样本` : "无情绪样本" }}
              </span>
              <button
                type="button"
                class="text-button"
                :disabled="voiceActionBusy !== '' && voiceActionBusy !== `tts:profile:${profile.providerId}:${profile.id}`"
                @click="testServiceOrProfile(profile.providerId, profile.id, profile.name)"
              >
                {{
                  previewPlayingKey === `profile:${profile.providerId}:${profile.id}`
                    ? "停止"
                    : voiceActionBusy === `tts:profile:${profile.providerId}:${profile.id}`
                      ? "合成中…"
                      : "试听"
                }}
              </button>
              <button
                v-if="canBindVoice"
                type="button"
                class="text-button"
                :disabled="
                  voiceActionBusy !== '' ||
                  (charBinding?.profileId === profile.id &&
                    (!charBinding?.provider || charBinding.provider === profile.providerId))
                "
                @click="assignProfile(profile.providerId, profile.id, profile.name)"
              >
                {{
                  voiceActionBusy === `bind:${profile.providerId}:${profile.id}`
                    ? "绑定中…"
                    : charBinding?.profileId === profile.id &&
                        (!charBinding?.provider || charBinding.provider === profile.providerId)
                      ? "已绑定"
                      : "设给当前角色"
                }}
              </button>
            </li>
          </ul>
        </div>
      </section>

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>这一页的界线</h2>
        </header>
        <p class="note">本页可改她出不出声、试听语音服务/声线，以及为当前角色绑定声线；服务地址与档案参数仍由能力页或配置文件管理。</p>
        <ul class="rows">
          <li v-for="note in live.notes" :key="note" class="list-row">
            <span class="list-meta">{{ note }}</span>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette keep showing through. */
.voice-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 940px;
  color: var(--text);
  font-size: 15px;
  line-height: 1.75;
}

.state-block {
  margin: 0;
  padding: 18px 20px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
  color: var(--flow-muted);
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.summary,
.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

.summary-head,
.block-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.summary-head h2,
.block-head h2 {
  flex: 1;
}

.verdict {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
}

.verdict-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--flow-muted);
  flex: none;
}

.verdict-dot[data-tone="ok"] {
  background: var(--ok, #4f8a63);
}

.verdict-dot[data-tone="warn"] {
  background: var(--warn, #b38429);
}

.verdict-dot[data-tone="err"] {
  background: var(--err, #b1504a);
}

.text-button {
  flex: none;
  border: 0;
  background: none;
  padding: 0;
  color: var(--flow-muted);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.text-button:hover:not(:disabled) {
  color: var(--text);
}

.text-button:disabled {
  cursor: default;
  opacity: 0.55;
}

.slider {
  flex: 1 1 auto;
  min-width: 0;
  max-width: 260px;
  accent-color: var(--accent, var(--flow-muted));
}

.slider:disabled {
  opacity: 0.55;
}

.block-meta {
  color: var(--flow-muted);
  font-size: 12.5px;
}

.rows {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}

.list-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 7px 0;
  border-top: 1px solid var(--line);
}

.rows .list-row:first-child {
  border-top: 0;
}

.list-main {
  flex: 0 0 auto;
  font-weight: 500;
}

.list-meta {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--flow-muted);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.list-tag {
  flex: none;
  font-size: 12px;
  color: var(--flow-muted);
}

.list-tag[data-tone="ok"] {
  color: var(--ok, #4f8a63);
}

.list-tag[data-tone="warn"] {
  color: var(--warn, #b38429);
}

.list-tag[data-tone="err"] {
  color: var(--err, #b1504a);
}

.profile-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.group-head {
  margin: 0;
  font-size: 13px;
  color: var(--flow-muted);
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.warn {
  color: var(--warn, #b38429);
}

.note.error {
  color: var(--err, #b1504a);
}
</style>
