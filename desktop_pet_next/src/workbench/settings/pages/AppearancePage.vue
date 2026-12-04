<!--
  外观页：桌宠窗口画多大、多透，穿哪套衣服，试哪个表情。

  四个值分两处来源，页面不猜哪个更权威：
  - 大小、透明度是窗口状态，住在桌宠窗口里，只经实时通道读写。
  - 服装与表情属于角色资源，列表来自与角色页同一次 `/resource-manifest` 读取，
    当前值来自实时快照（`state.outfit` 与 `currentExpression`）。

  不把「收到命令回执」写成「已生效」：窗口会夹范围、也会因为正在回话而拒绝试听，
  所以每次改完都等快照报出同一个值，报不出来就如实说它现在是什么。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import type { SettingsData } from "../data";
import type { SettingsIdentity } from "../capabilities";
import {
  APPEARANCE_COMMANDS,
  APPEARANCE_RANGES,
  OPACITY_CHOICES,
  SCALE_CHOICES,
  describePreviewFailure,
  expressionChoices,
  outfitChoices,
  percentOf,
  sameOpacity,
  sameScale,
  scaleFromPercent,
  opacityFromPercent,
  type AppearanceChoice,
} from "../appearance";
import { readCharacterSettings } from "../character";
import {
  describePetFailure,
  readLiveDesk,
  waitForLive,
  type DeskLivePort,
  type LiveAppearance,
} from "../live";

const props = defineProps<{
  /** Live pet-window channel; absent keeps every control out instead of faked. */
  livePort?: DeskLivePort;
  data: SettingsData | null;
  identity?: SettingsIdentity;
}>();

const appearance = ref<LiveAppearance | null>(null);
const liveMessage = ref("");
const busy = ref("");
const notice = ref("");
const noticeTone = ref<"ok" | "warn" | "err" | "neutral">("neutral");

const outfits = ref<AppearanceChoice[]>([]);
const outfitEmotions = ref<{ id: string; emotions: string[] }[]>([]);
const packLabel = ref("");
const outfitsMessage = ref("");
const chosenExpression = ref("");

const canControl = computed(() => Boolean(props.livePort) && appearance.value !== null);
const scalePercent = computed(() => percentOf(appearance.value?.scale ?? null));
const opacityPercent = computed(() => percentOf(appearance.value?.opacity ?? null));
const draggingScale = ref<number | null>(null);
const draggingOpacity = ref<number | null>(null);
const scaleMinPercent = computed(() => percentOf(APPEARANCE_RANGES.scaleMin) ?? 75);
const scaleMaxPercent = computed(() => percentOf(APPEARANCE_RANGES.scaleMax) ?? 145);
const opacityMinPercent = computed(() => percentOf(APPEARANCE_RANGES.opacityMin) ?? 55);
const opacityMaxPercent = computed(() => percentOf(APPEARANCE_RANGES.opacityMax) ?? 100);
const displayScalePercent = computed(() => draggingScale.value ?? scalePercent.value);
const displayOpacityPercent = computed(() => draggingOpacity.value ?? opacityPercent.value);
const scaleSliderValue = computed(() => displayScalePercent.value ?? 100);
const opacitySliderValue = computed(() => displayOpacityPercent.value ?? 100);
const expressions = computed(() =>
  expressionChoices(outfitEmotions.value, appearance.value?.outfit ?? ""),
);
const expressionChoicesForSelect = computed(() => {
  if (expressions.value.length) return expressions.value;
  const current = appearance.value?.expressionId ?? "";
  return current ? [current] : [];
});

function message(failure: unknown) {
  return failure instanceof Error ? failure.message : String(failure ?? "");
}

function say(text: string, tone: "ok" | "warn" | "err" | "neutral" = "neutral") {
  notice.value = text;
  noticeTone.value = tone;
}

function reported(value: number | null, unit = "") {
  return value === null ? "桌宠窗口没报这项" : `${value}${unit}`;
}

/** Outfit names live on the window's own manifest; ids are what the command takes. */
async function loadOutfits() {
  if (!props.data) {
    outfitsMessage.value = "没连上后端，读不到这个角色包的服装与表情。";
    return;
  }
  try {
    const view = await readCharacterSettings(props.data, props.identity);
    outfitEmotions.value = view.outfits.map((outfit) => ({
      id: outfit.id,
      emotions: [...outfit.emotions],
    }));
    const names = new Map(view.petWindow.outfits.map((outfit) => [outfit.id, outfit.name]));
    outfits.value = outfitChoices(view.outfits, (id) => names.get(id) ?? "");
    packLabel.value = view.current?.name ?? view.petWindow.packId;
    outfitsMessage.value = outfits.value.length
      ? ""
      : "这个角色包的立绘资源里没有可切换的服装。";
  } catch (failure) {
    outfitsMessage.value = `服装列表没读到：${message(failure)}`;
  }
}

function applySnapshot(raw: Record<string, unknown>) {
  const desk = readLiveDesk(raw);
  if (!desk.available || !desk.appearance) {
    appearance.value = null;
    liveMessage.value = desk.message;
    return;
  }
  appearance.value = desk.appearance;
  liveMessage.value = "";
}

let stopLive: (() => void) | null = null;

async function startLive() {
  if (!props.livePort) {
    liveMessage.value = "这一版的桌宠窗口没有开放实时通道，大小与透明度只能看，不能改。";
    return;
  }
  try {
    stopLive = await props.livePort.subscribe(applySnapshot);
    void props.livePort.command("requestSnapshot").catch(() => undefined);
  } catch (failure) {
    liveMessage.value = `没能订上桌宠窗口的实时状态：${message(failure)}`;
  }
}

function onScaleSliderInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  if (Number.isFinite(value)) draggingScale.value = value;
}

function onScaleSliderChange(event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  if (!Number.isFinite(value)) {
    draggingScale.value = null;
    return;
  }
  draggingScale.value = value;
  void commitScale(value);
}

function onOpacitySliderInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  if (Number.isFinite(value)) draggingOpacity.value = value;
}

function onOpacitySliderChange(event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  if (!Number.isFinite(value)) {
    draggingOpacity.value = null;
    return;
  }
  draggingOpacity.value = value;
  void commitOpacity(value);
}

async function commitScale(percent: number) {
  if (!props.livePort || !Number.isFinite(percent)) {
    draggingScale.value = null;
    return;
  }
  const plan = scaleFromPercent(percent);
  busy.value = APPEARANCE_COMMANDS.scale;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(APPEARANCE_COMMANDS.scale, plan.value);
    if (!receipt.ok) {
      say(`大小没改成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    const waited = await waitForLive({
      read: () => appearance.value,
      accept: (value) => sameScale(value.scale, plan.value),
    });
    const shown = percentOf(waited.value?.scale ?? null);
    if (waited.ok) {
      say(
        plan.clamped
          ? `已设为 ${shown}%（桌宠窗口只接受 ${percentOf(APPEARANCE_RANGES.scaleMin)}–${percentOf(APPEARANCE_RANGES.scaleMax)}%）`
          : `已设为 ${shown}%`,
        "ok",
      );
    } else {
      say(`桌宠窗口现在报的大小是 ${shown === null ? "没报" : `${shown}%`}，没变成请求的 ${percent}%。`, "warn");
    }
  } catch (failure) {
    say(`大小没改成功：${message(failure)}`, "err");
  } finally {
    draggingScale.value = null;
    busy.value = "";
  }
}

async function commitOpacity(percent: number) {
  if (!props.livePort || !Number.isFinite(percent)) {
    draggingOpacity.value = null;
    return;
  }
  const plan = opacityFromPercent(percent);
  busy.value = APPEARANCE_COMMANDS.opacity;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(APPEARANCE_COMMANDS.opacity, plan.value);
    if (!receipt.ok) {
      say(`透明度没改成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    const waited = await waitForLive({
      read: () => appearance.value,
      accept: (value) => sameOpacity(value.opacity, plan.value),
    });
    const shown = percentOf(waited.value?.opacity ?? null);
    if (waited.ok) {
      say(
        plan.clamped
          ? `透明度已设为 ${shown}%（桌宠窗口只接受 ${percentOf(APPEARANCE_RANGES.opacityMin)}–${percentOf(APPEARANCE_RANGES.opacityMax)}%）`
          : `透明度已设为 ${shown}%`,
        "ok",
      );
    } else {
      say(
        `桌宠窗口现在报的透明度是 ${shown === null ? "没报" : `${shown}%`}，没变成请求的 ${percent}%。`,
        "warn",
      );
    }
  } catch (failure) {
    say(`透明度没改成功：${message(failure)}`, "err");
  } finally {
    draggingOpacity.value = null;
    busy.value = "";
  }
}

async function chooseOutfit(outfitId: string) {
  if (!props.livePort) return;
  busy.value = APPEARANCE_COMMANDS.outfit;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(APPEARANCE_COMMANDS.outfit, outfitId);
    if (!receipt.ok) {
      say(`换服装没成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    const waited = await waitForLive({
      read: () => appearance.value,
      accept: (value) => value.outfit === outfitId,
    });
    if (waited.ok) say(`已换成 ${outfitId}。`, "ok");
    else {
      const now = waited.value?.outfit ?? "";
      say(`桌宠窗口现在报的服装是 ${now || "没报"}，没换成 ${outfitId}。`, "warn");
    }
  } catch (failure) {
    say(`换服装没成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

async function previewExpression() {
  if (!props.livePort) return;
  const emotion = chosenExpression.value || appearance.value?.expressionId || "";
  if (!emotion) {
    say("先选一个表情再试听。", "warn");
    return;
  }
  busy.value = APPEARANCE_COMMANDS.expression;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(APPEARANCE_COMMANDS.expression, emotion);
    if (!receipt.ok) {
      const copy = describePreviewFailure(receipt.reason, receipt.status);
      say(copy || `试听没成功：${describePetFailure(receipt.reason, receipt.status)}`, "warn");
      return;
    }
    // A preview is transient: the window may fall back to its own expression as
    // soon as it finishes, so this only claims the command was taken.
    say(`已经把 ${emotion} 试给她看了一次。`, "ok");
  } catch (failure) {
    say(`试听没成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

onMounted(() => {
  void loadOutfits();
  void startLive();
});

onBeforeUnmount(() => {
  stopLive?.();
  stopLive = null;
});
</script>

<template>
  <div class="appearance-page">
    <p v-if="liveMessage" class="note warn">{{ liveMessage }}</p>
    <p v-if="notice" class="note" :class="noticeTone">{{ notice }}</p>

    <section class="block">
      <header class="block-head">
        <h2>现在画成什么样</h2>
        <span class="block-meta">{{ appearance ? "桌宠窗口的实时状态" : "实时状态未到" }}</span>
      </header>
      <dl v-if="appearance" class="status-grid">
        <div class="status-cell">
          <dt>大小</dt>
          <dd>{{ reported(displayScalePercent, "%") }}</dd>
        </div>
        <div class="status-cell">
          <dt>透明度</dt>
          <dd>{{ reported(displayOpacityPercent, "%") }}</dd>
        </div>
        <div class="status-cell">
          <dt>服装</dt>
          <dd>{{ appearance.outfit || "未上报" }}</dd>
        </div>
        <div class="status-cell">
          <dt>当前表情</dt>
          <dd>{{ appearance.expressionName || "未上报" }}</dd>
        </div>
      </dl>
    </section>

    <section class="block">
      <header class="block-head">
        <h2>大小与透明度</h2>
        <span class="block-meta">改的是这个窗口，不写后端配置</span>
      </header>
      <div class="tune-list">
        <div class="tune-item">
          <div class="tune-head">
            <span class="list-main">大小</span>
            <span class="tune-hint">{{ scaleMinPercent }}–{{ scaleMaxPercent }}% · 拖动或选快捷档位</span>
            <span class="tune-number-wrap">
              <input
                class="number"
                type="number"
                aria-label="桌宠大小百分比"
                :min="scaleMinPercent"
                :max="scaleMaxPercent"
                step="1"
                :value="displayScalePercent === null ? '' : String(displayScalePercent)"
                :disabled="!canControl || busy !== ''"
                @change="commitScale(Number(($event.target as HTMLInputElement).value))"
              />
              <span class="list-tag">{{ busy === APPEARANCE_COMMANDS.scale ? "改中…" : "%" }}</span>
            </span>
          </div>
          <div class="tune-controls">
            <input
              class="tune-slider"
              type="range"
              aria-label="拖动调整桌宠大小"
              :min="scaleMinPercent"
              :max="scaleMaxPercent"
              step="1"
              :value="scaleSliderValue"
              :disabled="!canControl || busy !== ''"
              @input="onScaleSliderInput"
              @change="onScaleSliderChange"
            />
            <div class="preset-group" role="group" aria-label="桌宠大小快捷档位">
              <button
                v-for="choice in SCALE_CHOICES"
                :key="`scale-${choice}`"
                type="button"
                class="preset-chip"
                :class="{ active: sameScale(appearance?.scale ?? null, choice) }"
                :aria-pressed="sameScale(appearance?.scale ?? null, choice)"
                :disabled="!canControl || busy !== ''"
                @click="commitScale(choice * 100)"
              >
                {{ percentOf(choice) }}%
              </button>
            </div>
          </div>
        </div>

        <div class="tune-item">
          <div class="tune-head">
            <span class="list-main">透明度</span>
            <span class="tune-hint">{{ opacityMinPercent }}–{{ opacityMaxPercent }}% · 低于 100% 会透出桌面</span>
            <span class="tune-number-wrap">
              <input
                class="number"
                type="number"
                aria-label="桌宠透明度百分比"
                :min="opacityMinPercent"
                :max="opacityMaxPercent"
                step="1"
                :value="displayOpacityPercent === null ? '' : String(displayOpacityPercent)"
                :disabled="!canControl || busy !== ''"
                @change="commitOpacity(Number(($event.target as HTMLInputElement).value))"
              />
              <span class="list-tag">{{ busy === APPEARANCE_COMMANDS.opacity ? "改中…" : "%" }}</span>
            </span>
          </div>
          <div class="tune-controls">
            <input
              class="tune-slider"
              type="range"
              aria-label="拖动调整桌宠透明度"
              :min="opacityMinPercent"
              :max="opacityMaxPercent"
              step="1"
              :value="opacitySliderValue"
              :disabled="!canControl || busy !== ''"
              @input="onOpacitySliderInput"
              @change="onOpacitySliderChange"
            />
            <div class="preset-group" role="group" aria-label="桌宠透明度快捷档位">
              <button
                v-for="choice in OPACITY_CHOICES"
                :key="`opacity-${choice}`"
                type="button"
                class="preset-chip"
                :class="{ active: sameOpacity(appearance?.opacity ?? null, choice) }"
                :aria-pressed="sameOpacity(appearance?.opacity ?? null, choice)"
                :disabled="!canControl || busy !== ''"
                @click="commitOpacity(choice * 100)"
              >
                {{ percentOf(choice) }}%
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section class="block">
      <header class="block-head">
        <h2>服装</h2>
        <span class="block-meta">{{ packLabel || "角色包未读到" }}</span>
      </header>
      <p v-if="outfitsMessage" class="note">{{ outfitsMessage }}</p>
      <ul v-else class="rows">
        <li v-for="outfit in outfits" :key="outfit.id" class="list-row">
          <span class="list-main">{{ outfit.name }}</span>
          <span class="list-meta">{{ outfit.id }}</span>
          <span v-if="appearance?.outfit === outfit.id" class="pill-current">当前</span>
          <button
            v-else
            type="button"
            class="chip-action"
            :disabled="!canControl || busy !== ''"
            @click="chooseOutfit(outfit.id)"
          >
            {{ busy === APPEARANCE_COMMANDS.outfit ? "换中…" : "换上" }}
          </button>
        </li>
      </ul>
    </section>

    <section class="block">
      <header class="block-head">
        <h2>表情试听</h2>
        <span class="block-meta">只是试给她看一次，不改默认表情</span>
      </header>
      <ul class="rows">
        <li class="list-row">
          <span class="list-main">表情</span>
          <select
            v-model="chosenExpression"
            class="select"
            aria-label="要试听的表情"
            :disabled="!canControl || busy !== ''"
          >
            <option value="">{{ appearance?.expressionId ? `当前（${appearance.expressionName}）` : "选一个" }}</option>
            <option v-for="emotion in expressionChoicesForSelect" :key="emotion" :value="emotion">
              {{ emotion }}
            </option>
          </select>
          <button
            type="button"
            class="chip-action primary"
            :disabled="!canControl || busy !== ''"
            @click="previewExpression"
          >
            {{ busy === APPEARANCE_COMMANDS.expression ? "试听中…" : "试听" }}
          </button>
        </li>
        <li class="list-row">
          <span class="list-meta">
            表情列表来自当前这套服装的立绘资源；她正在回话时试听会被拒绝，等回复说完再试。
          </span>
        </li>
      </ul>
    </section>

    <section class="block">
      <details class="boundary-disclosure">
        <summary>
          <span>这一页的界线</span>
          <span class="block-meta">桌宠窗口、角色包与书桌外观的区别</span>
        </summary>
        <ul class="rows boundary-rows">
          <li class="list-row">
            <span class="list-meta">
              大小与透明度住在桌宠窗口里，不写后端配置；关掉桌宠窗口这一页就没有可改的对象。
            </span>
          </li>
          <li class="list-row">
            <span class="list-meta">
              换服装与角色包是两件事：这一页换的是当前角色的衣服，换角色在「角色」页。
            </span>
          </li>
          <li class="list-row">
            <span class="list-meta">
              书桌自己的配色与背景在侧栏「外观」里，不在设置中——那里改的是工作台，不是她。
            </span>
          </li>
        </ul>
      </details>
    </section>
  </div>
</template>

<style scoped>
.appearance-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 940px;
  color: var(--text);
  font-size: 15px;
  line-height: 1.75;
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

.block-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.block-head h2 {
  flex: 1;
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

.status-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 8px;
  margin: 0;
}

.status-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.status-cell dt {
  margin: 0;
  font-size: 11.5px;
  color: var(--flow-muted);
}

.status-cell dd {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
  overflow-wrap: anywhere;
}

.tune-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.tune-item {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.tune-item:first-child {
  padding-top: 0;
  border-top: 0;
}

.tune-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.tune-hint {
  flex: 1 1 160px;
  color: var(--flow-muted);
  font-size: 12.5px;
}

.tune-number-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.tune-controls {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.tune-slider {
  flex: 1 1 180px;
  min-width: 140px;
  margin: 0;
  cursor: pointer;
}

.tune-slider:disabled {
  opacity: 0.5;
  cursor: default;
}

.preset-group {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
  padding: 3px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.preset-chip {
  flex: none;
  padding: 4px 10px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--flow-muted);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.25;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}

.preset-chip:hover:not(:disabled) {
  color: var(--text);
  background: var(--accent-soft);
}

.preset-chip.active {
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.5);
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.18);
  color: var(--text);
  font-weight: 600;
}

.preset-chip:disabled {
  cursor: default;
  opacity: 0.5;
}

.pill-current {
  flex: none;
  padding: 2px 10px;
  border: 1px solid rgba(var(--accent-rgb, 168, 132, 79), 0.42);
  border-radius: 999px;
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.14);
  color: var(--accent);
  font-size: 12px;
  font-weight: 500;
}

.chip-action {
  flex: none;
  padding: 4px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.chip-action.primary {
  border-color: rgba(var(--accent-rgb, 168, 132, 79), 0.52);
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.16);
  font-weight: 500;
}

.chip-action:hover:not(:disabled) {
  border-color: var(--line-strong);
}

.chip-action.primary:hover:not(:disabled) {
  border-color: var(--accent);
  background: rgba(var(--accent-rgb, 168, 132, 79), 0.24);
}

.chip-action:disabled {
  cursor: default;
  opacity: 0.55;
}

.boundary-disclosure summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
  list-style: none;
}

.boundary-disclosure summary::-webkit-details-marker {
  display: none;
}

.boundary-disclosure summary::before {
  content: "▸";
  margin-right: 6px;
  color: var(--muted);
  display: inline-block;
  transition: transform 0.15s ease;
}

.boundary-disclosure[open] summary::before {
  transform: rotate(90deg);
}

.boundary-disclosure summary > span:first-child {
  flex: 1;
}

.boundary-rows {
  margin-top: 8px;
}

.number,
.select {
  flex: 0 0 auto;
  padding: 4px 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.9));
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.select {
  min-width: 156px;
  max-width: 240px;
}

.number {
  width: 68px;
  text-align: right;
}

.number:disabled,
.select:disabled {
  opacity: 0.55;
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.ok {
  color: var(--ok, #4f8a63);
}

.note.warn {
  color: var(--warn, #b38429);
}

.note.err {
  color: var(--err, #b1504a);
}
</style>
