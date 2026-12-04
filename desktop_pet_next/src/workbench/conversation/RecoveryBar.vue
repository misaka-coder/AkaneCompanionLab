<script setup lang="ts">
import { computed } from 'vue';
import type { SessionView } from '../app/models';
import { exactRun, recoveryLabels, retryTime } from '../app/recovery';
const props = defineProps<{ session: SessionView }>();
const emit = defineEmits<{ continue: []; stop: [] }>();
const recovery = computed(() => props.session.recovery);
const label = computed(() => recoveryLabels[recovery.value?.stage || ''] || recovery.value?.stage || '');
const nextRetry = computed(() => retryTime(recovery.value?.next_retry_at));
const actionable = computed(() => exactRun(props.session) && !props.session.controlBusy);
const maintenanceLabels: Record<string, string> = { queued:'已排队', requesting_summary:'正在请求摘要', receiving_summary:'正在接收摘要', validating_summary:'正在验证摘要', waiting_for_turn:'等待当前轮结束', retrying:'正在重试', waiting_service:'等待服务恢复', needs_attention:'需要处理', compacted:'压缩已提交', cancelled:'已取消', idle:'空闲', unavailable:'不可用' };
const maintenance = computed(() => props.session.maintenance);
</script>
<template>
  <section v-if="recovery?.stage || session.controlError || maintenance?.state && maintenance.state !== 'idle'" class="recovery-bar" aria-label="运行恢复状态" role="status">
    <div v-if="recovery?.stage">
      <strong>{{ label }}</strong>
      <span v-if="recovery.reason"> · {{ recovery.reason }}</span>
      <span v-if="typeof recovery.actual_attempts === 'number'"> · SDK 实际准入 {{ recovery.actual_attempts }} 次（非 HTTP 次数）</span>
      <span v-if="nextRetry"> · 服务端预计重试时间 {{ nextRetry }}（不保证自动执行）</span>
      <p v-if="recovery.last_failure">最近失败：{{ recovery.last_failure.kind || '未知类型' }}<template v-if="recovery.last_failure.message"> · {{ recovery.last_failure.message }}</template></p>
      <p v-if="recovery.continue_block_reason">继续受限：{{ recovery.continue_block_reason }}</p>
    </div>
    <div class="recovery-actions">
      <button v-if="recovery?.continuable" class="text-button" :disabled="!actionable" @click="emit('continue')">继续原运行</button>
      <button v-if="recovery?.stoppable" class="text-button" :disabled="!actionable" @click="emit('stop')">停止原运行</button>
      <span v-if="session.controlBusy">请求处理中；以状态复读为准…</span>
    </div>
    <p v-if="session.controlError" class="composer-error">{{ session.controlError }}</p>
    <div v-if="maintenance?.state && maintenance.state !== 'idle'" class="maintenance-status" aria-label="上下文维护状态">
      <strong>上下文维护 · {{ maintenance.state === 'compacted' && maintenance.committed !== true ? '压缩状态待确认' : maintenanceLabels[maintenance.state] || maintenance.state }}</strong>
      <span v-if="maintenance.last_reason"> · {{ maintenance.last_reason }}</span>
      <span v-if="typeof maintenance.actual_attempts === 'number'"> · SDK 实际准入 {{ maintenance.actual_attempts }} 次</span>
      <p v-if="retryTime(maintenance.next_attempt_at)">服务端下次尝试时间 {{ retryTime(maintenance.next_attempt_at) }}（不保证自动执行）</p>
      <p v-if="maintenance.history_preserved === true">原始历史已保留。</p>
      <p v-if="maintenance.state === 'compacted' && maintenance.committed === true">摘要已完整提交。</p>
      <p v-else>尚未确认摘要完整提交；维护状态不代表模型回复成功。</p>
    </div>
  </section>
</template>
