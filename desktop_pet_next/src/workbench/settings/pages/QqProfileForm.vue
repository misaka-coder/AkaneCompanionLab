<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { validateQqProfile, type QqProfile, type QqProfileInput } from '../qq-profile';

const props = defineProps<{ profile: QqProfile; busy: boolean; backendPort: number | null }>();
const emit = defineEmits<{ save: [QqProfileInput]; disable: [] }>();
const bot = ref('');
const master = ref('');
const port = ref('');
// Rechecks with the same saved values must not erase a draft.
watch(() => [props.profile.botQq, props.profile.masterQq, props.profile.onebotPort] as const, ([b, m, p], before) => {
  if (!before || b !== before[0] || m !== before[1] || p !== before[2]) {
    bot.value = b; master.value = m; port.value = String(p);
  }
}, { immediate: true });
const input = computed<QqProfileInput>(() => ({ botQq: bot.value.trim(), masterQq: master.value.trim(), onebotPort: /^\d+$/.test(port.value) ? Number(port.value) : 0 }));
const problem = computed(() => validateQqProfile(input.value, props.backendPort));
function save() { if (!props.busy && !problem.value) emit('save', input.value); }
</script>

<template>
  <form class="profile-form" @submit.prevent="save">
    <strong>① 设置这份便携实例</strong>
    <p>{{ !profile.enabled ? 'QQ 桥接已设为关闭；只有点「保存并启用」才会开启。' : profile.botQq ? `已保存机器人 QQ：${profile.botQq}` : '尚未设置机器人 QQ。请填准备在 NapCat 登录的账号，不是你和她聊天用的账号。' }}</p>
    <div class="profile-fields">
      <label>机器人 QQ 号<input v-model="bot" inputmode="numeric" maxlength="20" :disabled="busy" required autocomplete="off" /></label>
      <label>主人 QQ 号（可选）<input v-model="master" type="password" inputmode="numeric" maxlength="20" :disabled="busy" autocomplete="off" /></label>
      <label>OneBot 本机端口<input v-model="port" inputmode="numeric" maxlength="5" :disabled="busy" required autocomplete="off" /></label>
    </div>
    <p>书桌会配置本机连接和密钥，不需要手改 .env。主人 QQ 只填你自己的账号。</p>
    <p v-if="problem" class="hint">{{ problem }}</p>
    <div class="profile-actions">
      <button type="submit" class="primary-button" :disabled="busy || !!problem">保存并启用</button>
      <button v-if="profile.enabled" type="button" class="quiet" :disabled="busy" @click="emit('disable')">关闭 QQ 桥接</button>
    </div>
    <p v-if="profile.requiresRestart" class="restart" role="status">配置已保存，当前进程未切换。请停止整份便携实例，再从原包重新启动；仅刷新书桌或重启后端不会生效。</p>
  </form>
</template>

<style scoped>
.profile-form { display: grid; gap: 8px; padding-bottom: 12px; border-bottom: 1px solid var(--line); }
.profile-form p { margin: 0; color: var(--flow-muted); font-size: 13px; }
.profile-fields, .profile-actions { display: flex; flex-wrap: wrap; gap: 8px 12px; }
.profile-fields label { display: grid; gap: 3px; font-size: 13px; min-width: 0; }
.profile-fields input, .quiet { font: inherit; color: var(--text); background: var(--desk-field-bg); border: 1px solid var(--line); border-radius: 8px; padding: 5px 9px; }
.profile-form .restart { color: var(--warn); }
</style>
