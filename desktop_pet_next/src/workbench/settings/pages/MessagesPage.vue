<!--
  消息页：QQ 通道接在哪、健康不健康，以及哪些会话被单独改过。
  「测一下」是真的去打一次 OneBot；不点就不发请求。
  「QQ 扫码登录」用的是本机 NapCat 的原生通道：检测、选目录、启动、打开登录页。
  打开登录页不等于登录成功，所以每次操作后都用返回值重新说一遍现场。
  群聊内容不搬进设置页。
-->
<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from "vue";
import type { SettingsData } from "../data";
import { maskAccount, readMessagesSettings, runSelfCheck, type MessagesView, type SelfCheckOutcome } from "../messages";
import QqGroupsSection from "./QqGroupsSection.vue";
import QqProfileForm from './QqProfileForm.vue';
import { readQqProfile, qqProfileReason, type QqProfile, type QqProfileInput } from '../qq-profile';
import {
  QQ_SETUP_ACTIONS,
  describeQqFailure,
  qqActionNotice,
  qqLoginEnabled,
  qqSetupHeadline,
  qqSetupSteps,
  qqSetupTone,
  readQqNative,
  type QqNativeState,
  type QqProfileAction,
  type QqSetupAction,
  type QqSetupPort,
} from "../qq";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
  /** Native QQ onboarding; absent keeps this page report-only. */
  qqPort?: QqSetupPort;
}>();

const view = ref<MessagesView | null>(null);
const loading = ref(false);
const error = ref("");
const checking = ref(false);
const check = ref<SelfCheckOutcome | null>(null);
const checkError = ref("");
const qq = ref<QqNativeState | null>(null);
const qqBusy = ref<QqSetupAction | QqProfileAction | "">("");
const profile = ref<QqProfile | null>(null);
const legacy = ref(false);
const canLaunch = computed(() => legacy.value || (!!profile.value?.enabled && !!profile.value.botQq && !profile.value.requiresRestart));
let disposed = false;
onBeforeUnmount(() => { disposed = true; });
const qqNotice = ref("");
const qqError = ref("");
const groupsSectionRef = ref<InstanceType<typeof QqGroupsSection> | null>(null);

// The folder picker stays open as long as the owner takes, so the page names
// what it is waiting for instead of showing an unexplained spinner.
const QQ_BUSY_LABEL: Record<QqSetupAction | QqProfileAction, string> = {
  profileStatus: '读取便携配置…', profileSave: '正在保存…', profileDisable: '正在关闭桥接…',
  detect: "检查中…",
  select: "等你在选择框里选目录…",
  start: "正在启动 NapCat…",
  openLogin: "正在启动 NapCat 并等登录页…",
};
const busyLabel = computed(() => (qqBusy.value ? QQ_BUSY_LABEL[qqBusy.value] : "本机 NapCat"));
const awaitingProfile = computed(() => !!profile.value && !canLaunch.value);
const qqSteps = computed(() => awaitingProfile.value ? qqSetupSteps(qq.value).slice(0, 1) : qqSetupSteps(qq.value));
const loginHeadline = computed(() => {
  if (!awaitingProfile.value || !qq.value?.ok || !qq.value.installed) return qqSetupHeadline(qq.value);
  return profile.value?.requiresRestart ? '已找到 NapCat，整份实例重启后才会应用新配置。' : '已找到 NapCat；先保存并启用机器人账号，再扫码。';
});

const ready = computed(() => props.connected && props.data !== null);
const live = computed(() => view.value);

async function load() {
  if (!props.data) return;
  loading.value = true;
  error.value = "";
  try {
    view.value = await readMessagesSettings(props.data);
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    loading.value = false;
  }
}

async function reloadAll() {
  await Promise.all([load(), groupsSectionRef.value?.refresh(true)]);
}

function handleGroupsChanged() {
  void load();
}

async function selfCheck() {
  if (!props.data || checking.value) return;
  checking.value = true;
  checkError.value = "";
  check.value = null;
  try {
    check.value = await runSelfCheck(props.data, profile.value?.botQq || live.value?.channel?.botAccount);
  } catch (failure) {
    checkError.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    checking.value = false;
  }
}

/**
 * One native action. The result replaces the shown state, so "就绪" always
 * comes from the desktop process rather than from what we asked for.
 */
async function runQq(action: QqSetupAction) {
  if (!props.qqPort || qqBusy.value) return;
  if ((action === 'start' || action === 'openLogin') && !canLaunch.value) return;
  qqBusy.value = action;
  qqNotice.value = "";
  qqError.value = "";
  try {
    const native = readQqNative(await props.qqPort.run(action));
    if (native.status !== 'cancelled') qq.value = native;
    qqNotice.value = qqActionNotice(action, native);
  } catch (failure) {
    const reason = failure instanceof Error ? failure.message : String(failure ?? "");
    qqError.value = reason ? describeQqFailure(reason) : "没能完成这一步。";
  } finally {
    qqBusy.value = "";
  }
}

async function readProfileAndDetect() {
  if (!props.qqPort || qqBusy.value) return;
  qqBusy.value = 'profileStatus';
  qqError.value = ''; qqNotice.value = '';
  try {
    const raw = await props.qqPort.run('profileStatus');
    const result = readQqProfile(raw);
    const reason = qqProfileReason(raw);
    legacy.value = !result && (reason === 'local_qq_profile_not_managed' || reason === 'local_qq_unknown_action');
    profile.value = result;
    if (!result && !legacy.value) { qqError.value = describeQqFailure(reason); return; }
  } catch {
    legacy.value = false; profile.value = null;
    qqError.value = '读不到当前实例的 QQ 配置，请重新检查。'; return;
  } finally { qqBusy.value = ''; }
  if (!disposed) await runQq('detect');
}

async function changeProfile(action: 'profileSave' | 'profileDisable', input?: QqProfileInput) {
  if (!props.qqPort || !profile.value || qqBusy.value) return;
  qqBusy.value = action; qqError.value = ''; qqNotice.value = ''; check.value = null;
  try {
    const raw = await props.qqPort.run(action, input);
    const result = readQqProfile(raw);
    if (!result) { qqError.value = describeQqFailure(qqProfileReason(raw)); return; }
    profile.value = result;
    qqNotice.value = action === 'profileDisable' ? '已保存关闭设置。' : '已保存这份便携实例的 QQ 配置。';
  } catch {
    profile.value = null;
    qqError.value = '未收到保存回执，请先点「重新检查」确认当前配置。';
  } finally { qqBusy.value = ''; }
}

onMounted(() => {
  load();
  // No connection means no binding to hand the native command, so nothing is asked.
  if (props.connected && props.qqPort) void readProfileAndDetect();
});
</script>

<template>
  <div class="messages-page">
    <p v-if="!ready" class="state-block">未连接后端，消息设置不可用。</p>

    <template v-else>
      <div class="summary" :data-tone="live?.tone ?? 'neutral'">
        <div class="summary-head">
          <h2>当前运行实例的 QQ 通道配置</h2>
          <button type="button" class="text-button" :disabled="loading" @click="reloadAll">
            {{ loading ? "读取中…" : "重新读取" }}
          </button>
        </div>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="live?.tone ?? 'neutral'" aria-hidden="true"></span>
          <strong>{{ loading && !live ? "正在读取…" : live?.summary ?? "未知" }}</strong>
        </p>
        <p v-if="error" class="note error" role="alert">{{ error }}</p>
      </div>

      <section v-if="qqPort" class="block">
        <header class="block-head">
          <h2>QQ 扫码登录</h2>
          <span class="block-meta">{{ busyLabel }}</span>
        </header>
        <QqProfileForm v-if="profile" :profile="profile" :busy="!!qqBusy || checking" :backend-port="qq?.backendPort ?? null"
          @save="changeProfile('profileSave', $event)" @disable="changeProfile('profileDisable')" />
        <strong v-if="profile">② 选择 NapCat 并扫码</strong>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="qqSetupTone(qq)" aria-hidden="true"></span>
          <strong>{{ loginHeadline }}</strong>
        </p>
        <ul v-if="qqSteps.length" class="rows">
          <li v-for="step in qqSteps" :key="step.label" class="list-row">
            <span class="list-main">{{ step.label }}</span>
            <span class="list-meta">{{ step.note }}</span>
            <span class="list-tag" :data-tone="step.ok ? 'ok' : 'warn'">
              {{ step.ok ? "就绪" : "未就绪" }}
            </span>
          </li>
        </ul>
        <div class="qq-actions">
          <button type="button" class="text-button" :disabled="!!qqBusy" @click="readProfileAndDetect">
            重新检查
          </button>
          <button type="button" class="text-button" :disabled="!!qqBusy || (!profile && !legacy)" @click="runQq(QQ_SETUP_ACTIONS.select)">
            选择 NapCat 目录
          </button>
          <button type="button" class="text-button" :disabled="!!qqBusy || !canLaunch || !qqLoginEnabled(qq)" @click="runQq(QQ_SETUP_ACTIONS.start)">
            只配置并启动
          </button>
          <!-- Enabled whenever a shell is known: clicking it starts NapCat if
               needed, so a stopped shell is no longer a dead button. -->
          <button
            type="button"
            class="primary-button"
            :disabled="!!qqBusy || !canLaunch || !qqLoginEnabled(qq)"
            @click="runQq(QQ_SETUP_ACTIONS.openLogin)"
          >
            扫码登录
          </button>
        </div>
        <p v-if="qqNotice" class="note" role="status">{{ qqNotice }}</p>
        <p v-if="qqError" class="note error" role="alert">{{ qqError }}</p>
        <p class="note">
          点「扫码登录」会像双击一样拉起这份 NapCat 的 launcher：它弹出的命令行窗口会打印日志并给出二维码，扫那里就行；登录页要是也起来了，会顺手在浏览器打开。目录不对就用「选择 NapCat 目录」指定你信任的那一份，选完就记住了。
        </p>
        <p class="note">
          这里会先备份、再改 Akane 自己那两项连接；不下载软件，也不会去关你正在用的 QQ。扫码由你完成，不会自动发测试消息。
        </p>
        <p class="note">拉起脚本和打开登录页都不等于登录成功。扫码后点「重新检查」核对连接配置；若仍不匹配，请先退出这份 NapCat，再点「只配置并启动」。然后做下面的通道自检。</p>
      </section>
      <p v-else class="note">
        这个客户端的窗口没有本机 QQ 接入通道，这里只报告后端读到的通道状态。
      </p>

      <section v-if="live && live.channel" class="block">
        <header class="block-head">
          <h2>连在哪</h2>
          <span class="block-meta">{{ live.channel.enabled ? "通道开着" : "通道关着" }}</span>
        </header>
        <ul class="rows">
          <li class="list-row">
            <span class="list-main">OneBot 地址</span>
            <span class="list-meta mono">{{ live.channel.onebotUrl || "没有填" }}</span>
          </li>
          <li class="list-row">
            <span class="list-main">机器人账号</span>
            <span class="list-meta mono">{{ live.channel.botAccount || "未知" }}</span>
          </li>
          <li class="list-row">
            <span class="list-main">主人账号</span>
            <span class="list-meta mono">{{ maskAccount(live.channel.masterAccount) || "未知" }}</span>
            <span class="list-tag" data-tone="neutral">中间位打码</span>
          </li>
          <li class="list-row">
            <span class="list-main">回复方式</span>
            <span class="list-meta mono">{{ live.channel.replyMode || "未知" }}</span>
          </li>
          <li class="list-row">
            <span class="list-main">状态持久化</span>
            <span class="list-tag" :data-tone="live.channel.statePersistence ? 'ok' : 'warn'">
              {{ live.channel.statePersistence ? "开着" : "关着" }}
            </span>
          </li>
        </ul>
      </section>

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>{{ profile ? '③ ' : '' }}通道自检</h2>
          <span class="block-meta">{{ check ? (check.ok ? '自检通过' : '自检未通过') : '尚未自检' }}</span>
        </header>
        <p class="note">
          点击后询问 OneBot 的登录信息和在线状态，不向 QQ 发消息。{{ profile?.requiresRestart ? '先重启整份便携实例，再测新配置。' : '' }}
        </p>
        <button type="button" class="primary-button" :disabled="checking || !!qqBusy || (!!profile && !canLaunch) || !live.channel?.enabled" @click="selfCheck">
          {{ checking ? "正在测…" : "运行通道自检" }}
        </button>
        <p v-if="checkError" class="note error" role="alert">{{ checkError }}</p>
        <p v-if="check && !check.ok" class="note error" role="alert">{{ check.reason || check.status || '没有读到有效诊断结果。' }}</p>
        <ul v-if="check" class="rows">
          <li v-for="item in check.checks" :key="item.label" class="list-row">
            <span class="list-main">{{ item.label }}</span>
            <span v-if="item.detail" class="list-meta">{{ item.detail }}</span>
            <span class="list-tag" :data-tone="item.ok === null ? 'neutral' : item.ok ? 'ok' : 'err'">
              {{ item.ok === null ? "没测" : item.ok ? "通过" : "没通过" }}
            </span>
          </li>
          <li v-if="check.nickname" class="list-row">
            <span class="list-main">账号昵称</span>
            <span class="list-meta">{{ check.nickname }}</span>
          </li>
        </ul>
        <p class="note">真实消息收发：未验证。即使自检通过，也不代表她收到了你的消息或成功回复；请从另一个 QQ 手动发一条私聊并核对回复。</p>
      </section>

      <QqGroupsSection v-if="props.data" ref="groupsSectionRef" :data="props.data" @changed="handleGroupsChanged" />

      <section v-if="live && live.overrides.length" class="block">
        <header class="block-head">
          <h2>单独改过的会话</h2>
          <span class="block-meta">{{ live.overrides.length }} 项</span>
        </header>
        <ul class="rows">
          <li v-for="item in live.overrides" :key="item.label" class="list-row">
            <span class="list-main">{{ item.label }}</span>
            <span class="list-tag" data-tone="neutral">{{ item.value }} 个</span>
          </li>
        </ul>
      </section>

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>还要知道的</h2>
        </header>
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
/* Same reason as the 角色 page: the row/summary rules are scoped inside the
   sibling pages, so this one carries its own copy instead of rendering bare text. */
.messages-page {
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
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}

.block-meta {
  color: var(--flow-muted);
  font-size: 13px;
}

.text-button {
  flex: 0 0 auto;
  padding: 2px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.text-button:disabled {
  cursor: default;
  opacity: 0.6;
}

.qq-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.verdict {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 18px;
}

.verdict-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--flow-muted);
}

.verdict-dot[data-tone="ok"] {
  background: var(--ok);
}

.verdict-dot[data-tone="warn"] {
  background: var(--warn);
}

.verdict-dot[data-tone="err"] {
  background: var(--err);
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.error {
  color: var(--err);
}

.rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.list-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.list-main {
  flex: 0 0 auto;
  font-weight: 500;
}

.list-meta {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--flow-muted);
  font-size: 13px;
}

.mono {
  font-family: var(--font-mono, "Cascadia Code", monospace);
}

.list-tag {
  flex: 0 0 auto;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.78));
  color: var(--flow-muted);
  font-size: 12px;
}

.list-tag[data-tone="ok"] {
  color: var(--ok);
}

.list-tag[data-tone="warn"] {
  color: var(--warn);
}

.list-tag[data-tone="err"] {
  color: var(--err);
}
</style>
