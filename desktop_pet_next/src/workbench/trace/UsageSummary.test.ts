import { createSSRApp } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { describe, expect, it } from 'vitest';
import UsageSummary from './UsageSummary.vue';
import type { UsageView } from '../app/models';

const usage: UsageView = {
  requests: 2,
  input_reported: 2,
  output_reported: 2,
  cache_reported: 0,
  input_tokens: 8200,
  output_tokens: 4200,
  cached_tokens: null,
  cache_input_tokens: null,
  cache_ratio: null,
};

const render = (data?: UsageView, demo = false) =>
  renderToString(createSSRApp(UsageSummary, { usage: data, demo }));

describe('Composer token summary', () => {
  it('renders a compact total in the summary and clean details in the popover', async () => {
    const html = await render(usage);
    const summary = html.match(/<summary[^>]*>(.*?)<\/summary>/s)?.[1] ?? '';
    expect(summary).toContain('12.4k tokens');
    expect(summary).not.toContain('输入');
    expect(html).toContain('本会话累计 · 2 次请求');
    expect(html).toContain('12,400 tokens');
    expect(html).toContain('8,200');
    expect(html).toContain('4,200');
    expect(html).not.toContain('上下文占用与费用');
    expect(html).not.toContain('未上报用量');
  });

  it('still reports summed tokens and cache hit percentage when a few requests omit usage', async () => {
    const partial: UsageView = {
      requests: 3609,
      input_reported: 3567,
      output_reported: 3567,
      cache_reported: 3562,
      input_tokens: 594_837_755,
      output_tokens: 4_034_673,
      cached_tokens: 519_220_084,
      cache_input_tokens: 594_066_492,
      cache_ratio: 519_220_084 / 594_066_492,
    };
    const html = await render(partial);
    const summary = html.match(/<summary[^>]*>(.*?)<\/summary>/s)?.[1] ?? '';
    expect(summary).toContain('598.9M tokens · 缓存 87.4%');
    expect(summary).not.toContain('未完整报告');
    expect(html).toContain('598,872,428 tokens');
    expect(html).toContain('87.4%');
    expect(html).toContain('42 次请求未上报用量');
    expect(html).toContain('缓存覆盖 3,562/3,609 次');
  });

  it('handles single-sided reports, empty sessions, zero totals and demo mode honestly', async () => {
    const inputOnly = await render({ ...usage, output_reported: 0, output_tokens: null });
    expect(inputOnly).toContain('输入 8.2k tokens');
    expect(inputOnly).toContain('部分字段未报告');
    expect(inputOnly).toContain('输入 2/2 · 输出 0/2 次');

    expect(await render()).toContain('暂无 token 统计');
    expect(await render({ ...usage, requests: 0, input_reported: 0, output_reported: 0, input_tokens: null, output_tokens: null })).toContain('暂无 token 统计');
    expect(await render({ ...usage, input_reported: 0, output_reported: 0, input_tokens: null, output_tokens: null })).toContain('tokens 未报告');
    expect(await render({ ...usage, input_tokens: 0, output_tokens: 0 })).toContain('0 tokens');

    const demoHtml = await render(usage, true);
    expect(demoHtml).toContain('非真实用量');
    expect(demoHtml).not.toContain('12.4k');
  });
});
