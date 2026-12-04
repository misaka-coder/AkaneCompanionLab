<script setup lang="ts">
import { computed } from 'vue';
import type { UsageView } from '../app/models';

const props = defineProps<{ usage?: UsageView; demo?: boolean }>();

const hasInput = computed(() => {
  const u = props.usage;
  return Boolean(u && u.requests > 0 && u.input_reported > 0 && u.input_tokens != null);
});

const hasOutput = computed(() => {
  const u = props.usage;
  return Boolean(u && u.requests > 0 && u.output_reported > 0 && u.output_tokens != null);
});

const reportedTotal = computed(() => {
  const u = props.usage;
  if (!u || !hasInput.value || !hasOutput.value) return null;
  return (u.input_tokens ?? 0) + (u.output_tokens ?? 0);
});

const cacheRatio = computed(() => {
  const u = props.usage;
  if (!u || u.cache_reported <= 0) return null;
  if (typeof u.cache_ratio === 'number' && Number.isFinite(u.cache_ratio)) return u.cache_ratio;
  if (u.cached_tokens != null && u.cache_input_tokens != null && u.cache_input_tokens > 0) {
    return u.cached_tokens / u.cache_input_tokens;
  }
  return null;
});

const cachePercent = computed(() =>
  cacheRatio.value == null ? null : `${(cacheRatio.value * 100).toFixed(1)}%`,
);

const coverageNote = computed(() => {
  const u = props.usage;
  if (!u || u.requests <= 0) return '';
  const parts: string[] = [];
  if (u.input_reported < u.requests || u.output_reported < u.requests) {
    if (u.input_reported === u.output_reported) {
      const missing = u.requests - u.input_reported;
      parts.push(`${missing.toLocaleString()} 次请求未上报用量`);
    } else {
      parts.push(
        `已上报：输入 ${u.input_reported.toLocaleString()}/${u.requests.toLocaleString()} · 输出 ${u.output_reported.toLocaleString()}/${u.requests.toLocaleString()} 次`,
      );
    }
  }
  if (u.cache_reported > 0 && u.cache_reported < u.requests) {
    parts.push(`缓存覆盖 ${u.cache_reported.toLocaleString()}/${u.requests.toLocaleString()} 次`);
  }
  return parts.join(' · ');
});

function compact(value: number) {
  if (value >= 1_000_000_000) return `${(value / 1_000_000_000).toFixed(2)}B`;
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

const summaryText = computed(() => {
  if (props.demo) return 'tokens · 示例';
  const u = props.usage;
  if (!u || u.requests <= 0) return '暂无 token 统计';
  const base =
    reportedTotal.value != null
      ? `${compact(reportedTotal.value)} tokens`
      : hasInput.value
        ? `输入 ${compact(u.input_tokens!)} tokens`
        : hasOutput.value
          ? `输出 ${compact(u.output_tokens!)} tokens`
          : 'tokens 未报告';
  return cachePercent.value && (reportedTotal.value != null || hasInput.value)
    ? `${base} · 缓存 ${cachePercent.value}`
    : base;
});
</script>
<template>
  <details class="usage-summary">
    <summary aria-label="查看 token 统计"><span aria-hidden="true">◔</span> {{ summaryText }}</summary>
    <div class="usage-popover">
      <template v-if="demo">
        <strong>布局示例 · 非真实用量</strong>
        <div class="usage-note">未请求模型，没有实际 token 统计。</div>
      </template>
      <template v-else-if="!usage || usage.requests <= 0">
        <strong>本会话累计 · 暂无模型请求</strong>
        <div class="usage-note">发出消息后会在这里汇总真实上报的 token 用量。</div>
      </template>
      <template v-else>
        <strong>本会话累计 · {{ usage.requests.toLocaleString() }} 次请求</strong>
        <dl class="usage-grid">
          <dt>合计</dt>
          <dd class="mono">{{ reportedTotal != null ? `${reportedTotal.toLocaleString()} tokens` : '部分字段未报告' }}</dd>
          <dt>输入 / 输出</dt>
          <dd class="mono">
            {{ hasInput ? usage.input_tokens!.toLocaleString() : '未报告' }} / {{ hasOutput ? usage.output_tokens!.toLocaleString() : '未报告' }}
          </dd>
          <dt>缓存命中</dt>
          <dd>
            <template v-if="cachePercent != null">
              <strong class="mono">{{ cachePercent }}</strong>
              <span
                v-if="usage.cached_tokens != null && usage.cache_input_tokens != null"
                class="usage-sub mono"
                :title="`${usage.cached_tokens.toLocaleString()} / ${usage.cache_input_tokens.toLocaleString()} 输入 token`"
              >
                （{{ compact(usage.cached_tokens) }} / {{ compact(usage.cache_input_tokens) }}）
              </span>
            </template>
            <template v-else>未报告</template>
          </dd>
        </dl>
        <div v-if="coverageNote" class="usage-note">{{ coverageNote }}</div>
      </template>
    </div>
  </details>
</template>
<style scoped>
.usage-summary { flex: 0 1 auto; position: relative; min-height: 0; margin: 0; font-size: 11px; color: var(--muted); }
.usage-summary summary { display: flex; align-items: center; gap: 5px; white-space: nowrap; cursor: pointer; list-style: none; }
.usage-summary summary::-webkit-details-marker { display: none; }
.usage-popover { position: absolute; bottom: calc(100% + 12px); right: 0; left: auto; width: min(310px, 78vw); box-sizing: border-box; line-height: 1.65; z-index: 20; white-space: normal; padding: 12px 14px; border: 1px solid var(--line-strong); border-radius: 10px; background: var(--surface); box-shadow: 0 4px 20px var(--shadow); color: var(--text); }
.usage-popover > strong { display: block; font-size: 12px; font-weight: 600; margin-bottom: 8px; }
.usage-grid { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 4px 12px; margin: 0; font-size: 11.5px; }
.usage-grid dt { color: var(--muted); white-space: nowrap; }
.usage-grid dd { margin: 0; text-align: right; color: var(--text); word-break: break-word; }
.usage-sub { color: var(--muted); font-size: 11px; }
.usage-note { margin-top: 8px; padding-top: 7px; border-top: 1px solid var(--line); font-size: 11px; color: var(--muted); line-height: 1.5; }
.mono { font-variant-numeric: tabular-nums; }
</style>
