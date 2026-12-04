<!--
  感知页：她能不能看屏幕、看多细、以及「适度主动」多久评估一次。

  两件事分开写，不合成一句：
  - 开关是「你要的」；抓屏状态与错误是「她实际在做的」。开关开着但抓屏失败是真实状态，
    这一页就写「开关是开的，但抓屏没有成功」，不写「已打开」。
  - 这些值住在桌宠窗口的运行时里，页面只经实时通道读写；后端设置目录不存它们，
    所以这里既不假装写进后端，也不显示后端的能力开关。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  PERCEPTION_FIELDS,
  PERCEPTION_SWITCH_COMMANDS,
  PROACTIVE_INTERVAL_RANGE,
  describeProactiveWake,
  describeScreenVision,
  planPerceptionChange,
  samePerceptionValue,
  type PerceptionFieldSpec,
  type PerceptionValues,
} from "../perception";
import {
  describePetFailure,
  readLiveDesk,
  waitForLive,
  type DeskLivePort,
  type LivePerception,
} from "../live";

const props = defineProps<{
  /** Live pet-window channel; absent keeps every switch out instead of faked. */
  livePort?: DeskLivePort;
}>();

const perception = ref<LivePerception | null>(null);
const liveMessage = ref("");
const busy = ref("");
const notice = ref("");
const noticeTone = ref<"ok" | "warn" | "err" | "neutral">("neutral");

const screen = computed(() => describeScreenVision(perception.value));
const proactive = computed(() => describeProactiveWake(perception.value));
const canControl = computed(() => Boolean(props.livePort) && perception.value !== null);
const fields = PERCEPTION_FIELDS;
const CLEAR_COMMAND = PERCEPTION_SWITCH_COMMANDS.clear;

/** Current values in the pet window's own normalization, for clamping edits. */
function currentValues(): PerceptionValues {
  const live = perception.value;
  return {
    screenVisionSampleIntervalSec: live?.sampleIntervalSec ?? null,
    screenVisionWindowSec: live?.windowSec ?? null,
    screenVisionMaxEdge: live?.maxEdge ?? null,
    screenVisionSheetCount: live?.sheetCount ?? null,
    screenVisionFrameCount: live?.frameCount ?? null,
    screenVisionPacking: live?.packing ?? "",
  } as unknown as PerceptionValues;
}

function message(failure: unknown) {
  return failure instanceof Error ? failure.message : String(failure ?? "");
}

function say(text: string, tone: "ok" | "warn" | "err" | "neutral" = "neutral") {
  notice.value = text;
  noticeTone.value = tone;
}

function switchLabel(value: boolean | null) {
  if (value === null) return "桌宠窗口没报这项";
  return value ? "开着" : "关着";
}

function reported(value: number | null, unit = "") {
  return value === null ? "没报这项" : `${value}${unit}`;
}

function fieldValue(spec: PerceptionFieldSpec): number | string | null {
  const live = perception.value;
  if (!live) return null;
  switch (spec.key) {
    case "screenVisionSampleIntervalSec":
      return live.sampleIntervalSec;
    case "screenVisionWindowSec":
      return live.windowSec;
    case "screenVisionMaxEdge":
      return live.maxEdge;
    case "screenVisionSheetCount":
      return live.sheetCount;
    case "screenVisionFrameCount":
      return live.frameCount;
    case "screenVisionPacking":
      return live.packing || null;
    default:
      return null;
  }
}

function applySnapshot(raw: Record<string, unknown>) {
  const desk = readLiveDesk(raw);
  if (!desk.available || !desk.perception) {
    perception.value = null;
    liveMessage.value = desk.message;
    return;
  }
  perception.value = desk.perception;
  liveMessage.value = "";
}

let stopLive: (() => void) | null = null;

async function startLive() {
  if (!props.livePort) {
    liveMessage.value = "这一版的桌宠窗口没有开放实时通道，这一页只能看，不能改。";
    return;
  }
  try {
    stopLive = await props.livePort.subscribe(applySnapshot);
    // The pet window pushes on change only, so a page opened after the last
    // change would stay blank. Ask once; the answer is the snapshot.
    void props.livePort.command("requestSnapshot").catch(() => undefined);
  } catch (failure) {
    liveMessage.value = `没能订上桌宠窗口的实时状态：${message(failure)}`;
  }
}

async function setSwitch(
  command: string,
  field: "enabled" | "proactiveEnabled",
  label: string,
  next: boolean,
) {
  if (!props.livePort) return;
  busy.value = command;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(command, next);
    if (!receipt.ok) {
      const now = switchLabel(perception.value?.[field] ?? null);
      say(
        `${label}没改成功：${describePetFailure(receipt.reason, receipt.status)}（桌宠窗口现在报「${now}」）`,
        "err",
      );
      return;
    }
    // A receipt only proves the command ran. Capture can still fail afterwards,
    // so the switch state and the error are read back separately.
    const waited = await waitForLive({
      read: () => perception.value,
      accept: (value) => value[field] === next,
    });
    if (!waited.ok) {
      say(
        `${label}命令执行了，但桌宠窗口仍报「${switchLabel(waited.value?.[field] ?? null)}」，没有真的生效。`,
        "warn",
      );
      return;
    }
    const failed = next && field === "enabled" ? perception.value?.error ?? "" : "";
    if (failed) {
      say(`${label}打开了，但抓屏没成功：${failed}`, "err");
      return;
    }
    say(`${label}${next ? "已打开" : "已关闭"}。`, "ok");
  } catch (failure) {
    say(`${label}没改成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

async function commitField(spec: PerceptionFieldSpec, raw: unknown) {
  if (!props.livePort) return;
  const plan = planPerceptionChange(currentValues(), spec.key, raw);
  if (plan.issue) {
    // The pet window would reject this combination; saying so beats sending a
    // request whose failure looks like a bug.
    say(`${spec.label}没有改：${plan.issue}`, "err");
    return;
  }
  busy.value = spec.command;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(spec.command, plan.value);
    if (!receipt.ok) {
      say(`${spec.label}没改成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    const waited = await waitForLive({
      read: () => perception.value,
      accept: () => samePerceptionValue(fieldValue(spec), plan.value),
    });
    if (!waited.ok) {
      say(
        `${spec.label}命令执行了，但桌宠窗口报的是「${String(fieldValue(spec) ?? "空")}」，没有落到 ${String(plan.value)}。`,
        "warn",
      );
      return;
    }
    say(
      plan.clamped
        ? `${spec.label}已设为 ${String(plan.value)}${spec.unit ?? ""}（桌宠窗口只接受这个范围）。`
        : `${spec.label}已设为 ${String(plan.value)}${spec.unit ?? ""}。`,
      "ok",
    );
  } catch (failure) {
    say(`${spec.label}没改成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

async function commitInterval(raw: unknown) {
  if (!props.livePort) return;
  const value = Math.round(
    Math.min(PROACTIVE_INTERVAL_RANGE.max, Math.max(PROACTIVE_INTERVAL_RANGE.min, Number(raw))),
  );
  busy.value = PERCEPTION_SWITCH_COMMANDS.proactiveInterval;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(PERCEPTION_SWITCH_COMMANDS.proactiveInterval, value);
    if (!receipt.ok) {
      say(`评估间隔没改成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    const waited = await waitForLive({
      read: () => perception.value,
      accept: (live) => live.proactiveIntervalSec === value,
    });
    if (!waited.ok) {
      const shown = waited.value?.proactiveIntervalSec ?? null;
      say(
        `评估间隔命令执行了，但桌宠窗口报的是 ${reported(shown, " 秒")}，不是请求的 ${value} 秒。`,
        "warn",
      );
      return;
    }
    say(`评估间隔已设为 ${value} 秒。`, "ok");
  } catch (failure) {
    say(`评估间隔没改成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

async function clearFrames() {
  if (!props.livePort) return;
  busy.value = CLEAR_COMMAND;
  notice.value = "";
  try {
    const receipt = await props.livePort.command(PERCEPTION_SWITCH_COMMANDS.clear);
    if (!receipt.ok) {
      say(`清空画面没成功：${describePetFailure(receipt.reason, receipt.status)}`, "err");
      return;
    }
    if (perception.value?.frameBufferSize === null) {
      say("清空命令执行了，但桌宠窗口没有回报画面缓存大小，无法确认是否已清空。", "warn");
      return;
    }
    const waited = await waitForLive({
      read: () => perception.value,
      accept: (live) => live.frameBufferSize === 0,
    });
    if (!waited.ok) {
      say(
        `清空命令执行了，但桌宠窗口仍报攒着 ${waited.value?.frameBufferSize ?? 0} 张画面。`,
        "warn",
      );
      return;
    }
    say("攒下的画面已清空。", "ok");
  } catch (failure) {
    say(`清空画面没成功：${message(failure)}`, "err");
  } finally {
    busy.value = "";
  }
}

onMounted(() => {
  void startLive();
});

onBeforeUnmount(() => {
  stopLive?.();
  stopLive = null;
});
</script>

<template>
  <div class="perception-page">
    <section class="summary" :data-tone="screen.tone">
      <div class="summary-head">
        <h2>看屏幕（窥屏）</h2>
        <span class="block-meta">{{ perception ? "桌宠窗口的实时状态" : "实时状态未到" }}</span>
      </div>
      <p class="note">开启后，桌宠会定时采样屏幕。「适度主动」只控制她是否定期考虑搭话，不会替你打开屏幕共享。</p>
      <p v-if="liveMessage" class="note warn">{{ liveMessage }}</p>
      <p class="verdict">
        <span class="verdict-dot" :data-tone="screen.tone" aria-hidden="true"></span>
        <strong>{{ screen.head }}</strong>
      </p>
      <p v-if="screen.detail" class="note">{{ screen.detail }}</p>
      <div v-if="perception" class="actions">
        <button
          v-if="perception.enabled !== null"
          type="button"
          class="text-button"
          :aria-pressed="perception.enabled"
          :disabled="!canControl || busy !== ''"
          @click="
            setSwitch(
              PERCEPTION_SWITCH_COMMANDS.screenVision,
              'enabled',
              '看屏幕',
              !perception.enabled,
            )
          "
        >
          {{
            busy === PERCEPTION_SWITCH_COMMANDS.screenVision
              ? "改中…"
              : perception.enabled
                ? "关掉看屏幕"
                : "打开看屏幕"
          }}
        </button>
        <button
          v-if="perception.enabled"
          type="button"
          class="text-button"
          :disabled="!canControl || busy !== ''"
          @click="clearFrames"
        >
          {{ busy === CLEAR_COMMAND ? "清空中…" : "清空攒下的画面" }}
        </button>
      </div>
      <ul v-if="perception" class="rows">
        <li class="list-row">
          <span class="list-main">抓屏状态</span>
          <span class="list-meta">
            {{ perception.status || "桌宠窗口没报这一项" }}
            <template v-if="perception.error">· {{ perception.error }}</template>
          </span>
        </li>
        <li class="list-row">
          <span class="list-main">攒着的画面</span>
          <span class="list-meta">
            {{
              perception.frameBufferSize === null
                ? "桌宠窗口没报这一项"
                : `${perception.frameBufferSize} 张`
            }}
          </span>
        </li>
        <li class="list-row">
          <span class="list-main">画面怎么送</span>
          <span class="list-meta">
            {{
              perception.packing === "frames"
                ? "逐帧单独发送"
                : perception.packing === "contact_sheet"
                  ? "拼成一张联系表"
                  : "桌宠窗口没报这一项"
            }}
          </span>
        </li>
      </ul>
      <p
        v-if="notice"
        class="note"
        :class="noticeTone === 'err' ? 'error' : noticeTone === 'warn' ? 'warn' : ''"
      >
        {{ notice }}
      </p>
    </section>

    <section class="block">
      <header class="block-head">
        <h2>看得多细</h2>
        <span class="block-meta">改的是桌宠窗口的运行时</span>
      </header>
      <p v-if="!perception" class="note warn">还没收到桌宠窗口的状态，这一页暂时没有可改的值。</p>
      <ul v-else class="rows">
        <li v-for="spec in fields" :key="spec.key" class="list-row">
          <span class="list-main">{{ spec.label }}</span>
          <span class="list-meta">{{ spec.hint }}</span>
          <template v-if="fieldValue(spec) === null">
            <span class="list-tag">没报这项</span>
          </template>
          <template v-else-if="spec.kind === 'choice'">
            <select
              class="select"
              :aria-label="spec.label"
              :value="String(fieldValue(spec))"
              :disabled="!canControl || busy !== ''"
              @change="commitField(spec, ($event.target as HTMLSelectElement).value)"
            >
              <option v-for="choice in spec.choices" :key="choice.value" :value="choice.value">
                {{ choice.label }}
              </option>
            </select>
          </template>
          <template v-else>
            <input
              class="number"
              type="number"
              :aria-label="spec.label"
              :min="spec.min"
              :max="spec.max"
              :step="spec.step"
              :value="String(fieldValue(spec))"
              :disabled="!canControl || busy !== ''"
              @change="commitField(spec, ($event.target as HTMLInputElement).value)"
            />
            <span class="list-tag">
              {{ busy === spec.command ? "改中…" : (spec.unit ?? "") }}
            </span>
          </template>
        </li>
        <li class="list-row">
          <span class="list-main">取值范围</span>
          <span class="list-meta">
            采样间隔 0.5–30 秒 · 回看窗口 5–300 秒 · 长边 640–1920 px ·
            帧数 1–5 张 · 拼图 1–4 张
          </span>
        </li>
      </ul>
    </section>

    <section class="block" :data-tone="proactive.tone">
      <header class="block-head">
        <h2>适度主动</h2>
        <span class="block-meta">{{ perception ? "桌宠窗口的实时状态" : "实时状态未到" }}</span>
      </header>
      <p class="verdict">
        <span class="verdict-dot" :data-tone="proactive.tone" aria-hidden="true"></span>
        <strong>{{ proactive.head }}</strong>
      </p>
      <p v-if="proactive.detail" class="note">{{ proactive.detail }}</p>
      <ul v-if="perception" class="rows">
        <li v-if="perception.proactiveEnabled !== null" class="list-row">
          <span class="list-main">自主开口</span>
          <span class="list-meta">开着时她会自己判断要不要说话，不会强制开口</span>
          <button
            type="button"
            class="text-button"
            :aria-pressed="perception.proactiveEnabled"
            :disabled="!canControl || busy !== ''"
            @click="
              setSwitch(
                PERCEPTION_SWITCH_COMMANDS.proactiveWake,
                'proactiveEnabled',
                '适度主动',
                !perception.proactiveEnabled,
              )
            "
          >
            {{
              busy === PERCEPTION_SWITCH_COMMANDS.proactiveWake
                ? "改中…"
                : perception.proactiveEnabled
                  ? "关掉"
                  : "打开"
            }}
          </button>
        </li>
        <li v-if="perception.proactiveIntervalSec !== null" class="list-row">
          <span class="list-main">评估间隔</span>
          <span class="list-meta">
            {{ PROACTIVE_INTERVAL_RANGE.min }}–{{ PROACTIVE_INTERVAL_RANGE.max }} 秒
          </span>
          <input
            class="number"
            type="number"
            aria-label="主动评估间隔"
            :min="PROACTIVE_INTERVAL_RANGE.min"
            :max="PROACTIVE_INTERVAL_RANGE.max"
            step="5"
            :value="String(perception.proactiveIntervalSec)"
            :disabled="!canControl || busy !== ''"
            @change="commitInterval(($event.target as HTMLInputElement).value)"
          />
          <span class="list-tag">
            {{
              busy === PERCEPTION_SWITCH_COMMANDS.proactiveInterval
                ? "改中…"
                : `${perception.proactiveIntervalSec} 秒`
            }}
          </span>
        </li>
        <li v-if="perception.proactiveLastOutcome" class="list-row">
          <span class="list-main">上次评估</span>
          <span class="list-meta">{{ perception.proactiveLastOutcome }}</span>
        </li>
      </ul>
    </section>

    <section class="block">
      <header class="block-head">
        <h2>这一页的界线</h2>
      </header>
      <ul class="rows">
        <li class="list-row">
          <span class="list-meta">
            看屏幕和适度主动住在桌宠窗口里，不写后端配置；关掉桌宠窗口就没有这一路画面。
          </span>
        </li>
        <li class="list-row">
          <span class="list-meta">
            抓屏失败时这里会写「开关是开的，但抓屏没有成功」，不会显示成已生效。
          </span>
        </li>
        <li class="list-row">
          <span class="list-meta">
            画面怎么送只改呈现方式，不改模型、提示词、工具目录或缓存家族。
          </span>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette keep showing through. */
.perception-page {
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

.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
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

.number,
.select {
  flex: 0 0 auto;
  max-width: 130px;
  padding: 2px 6px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.9));
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.number:disabled,
.select:disabled {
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
