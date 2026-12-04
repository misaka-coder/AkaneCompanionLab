import { reactive } from 'vue';

export interface PromptFields { title: string; text: string; keep_on_compaction: boolean }
export interface PromptItem extends PromptFields { id: string; revision: number }
export interface PromptSnapshot {
  ok: true; templates: PromptItem[]; active: PromptItem[]; templates_revision: number; active_revision: number;
}
type PromptChange = ({ action: 'apply' | 'save_template' } & PromptFields)
  | ({ action: 'update'; id: string } & PromptFields) | { action: 'end' | 'delete_template'; id: string };
export interface PromptApi {
  read(): Promise<PromptSnapshot>;
  write(input: PromptChange & { expected_revision: number }): Promise<{ ok: boolean }>;
}
const isRevision = (v: unknown) => Number.isSafeInteger(v) && Number(v) >= 0;
function validRows(rows: PromptItem[]) {
  return Array.isArray(rows) && rows.every(r => r && typeof r.id === 'string' && r.id && typeof r.title === 'string'
    && typeof r.text === 'string' && typeof r.keep_on_compaction === 'boolean' && isRevision(r.revision));
}
const empty = (): PromptFields => ({ title: '', text: '', keep_on_compaction: false });

/** One ephemeral editor. No prompt text goes into the message draft, local storage or a send callback. */
export function createPromptEditor() {
  const state = reactive({ snapshot: null as PromptSnapshot | null, draft: empty(), editing: '',
    editRevision: -1, busy: false, error: '', notice: '' });
  let api: PromptApi | undefined, epoch = 0;
  function reset(next?: PromptApi) {
    epoch++; api = next;
    Object.assign(state, { snapshot: null, draft: empty(), editing: '', editRevision: -1, busy: false, error: '', notice: '' });
  }
  function choose(row?: PromptItem, active = false) {
    if (state.busy) return;
    state.draft = row ? { title: row.title, text: row.text, keep_on_compaction: row.keep_on_compaction } : empty();
    state.editing = active && row ? row.id : ''; state.editRevision = active && row ? row.revision : -1;
    state.notice = row && !active ? '已填入草稿，尚未应用。' : '';
  }
  async function load(port: PromptApi, ticket: number) {
    try {
      const s = await port.read();
      if (ticket !== epoch) return;
      if (!s || s.ok !== true || !isRevision(s.active_revision) || !isRevision(s.templates_revision)
        || !validRows(s.active) || !validRows(s.templates)) throw Error('invalid_snapshot');
      state.snapshot = s;
      // A refreshed collection revision must not permit overwriting another window's edit.
      if (state.editing && !s.active.some(r => r.id === state.editing && r.revision === state.editRevision)) {
        state.editing = ''; state.editRevision = -1;
        state.notice += ' 原提示已变化，草稿仍保留；如需修改，请重新选择。';
      }
    } catch (e) {
      if (ticket === epoch) {
        state.snapshot = null;
        state.error = (e as {code?: unknown})?.code === 'custom_prompt_generation_unavailable'
          ? '暂时无法核对记忆压缩状态，请稍后重新读取。' : '无法读取自定义提示，请重新读取。';
      }
    }
  }
  async function refresh() {
    if (!api || state.busy) return;
    const ticket = epoch; state.busy = true; state.error = '';
    try { await load(api, ticket); } finally { if (ticket === epoch) state.busy = false; }
  }
  async function write(change: PromptChange) {
    if (!api || state.busy || !state.snapshot) return;
    const port = api, ticket = epoch;
    const isTemplate = change.action === 'save_template' || change.action === 'delete_template';
    const revision = isTemplate ? state.snapshot.templates_revision : state.snapshot.active_revision;
    state.busy = true; state.error = ''; state.notice = '';
    try {
      const ack = await port.write({ ...change, expected_revision: revision });
      if (ticket !== epoch) return;
      if (ack?.ok !== true) throw Error('invalid_receipt');
      state.notice = { save_template: '已存为常用，未改变本会话提示。', delete_template: '已删除常用模板，不影响已应用的提示。',
        apply: '已应用到当前会话。', update: '已更新当前会话提示。', end: '已结束这条提示。' }[change.action];
      if (['apply', 'update'].includes(change.action) || (change.action === 'end' && state.editing === change.id)) {
        state.draft = empty(); state.editing = ''; state.editRevision = -1;
      }
    } catch (e) {
      if (ticket !== epoch) return;
      const err = e as { code?: unknown; outcome?: unknown };
      state.notice = ['custom_prompt_revision_conflict', 'custom_prompt_not_current', 'custom_prompt_generation_changed'].includes(String(err?.code))
        ? '列表已变化，操作未生效。请核对重新读取的内容。'
        : err?.code === 'custom_prompt_limit_exceeded' ? '已达上限：可存 32 条模板；每个会话最多启用 8 条，正文合计不超过 8000 字。'
        : err?.code === 'custom_prompt_generation_unavailable' ? '暂时无法核对记忆压缩状态，请稍后重试。'
        : err?.outcome === 'rejected' ? '操作被拒绝，请核对权限、条目数量和长度。'
        : '操作结果未确认，请核对重新读取的内容；不会自动重发。';
    } finally {
      if (ticket === epoch) { await load(port, ticket); if (ticket === epoch) state.busy = false; }
    }
  }
  function submit(asTemplate = false) {
    const text = state.draft.text.trim(), title = state.draft.title.trim() || Array.from(text.split('\n')[0]).slice(0, 32).join('');
    if (!text || Array.from(text).length > 4000 || !title || Array.from(title).length > 80) return;
    const fields = { title, text, keep_on_compaction: state.draft.keep_on_compaction };
    return write(asTemplate ? { action: 'save_template', ...fields } : state.editing
      ? { action: 'update', id: state.editing, ...fields } : { action: 'apply', ...fields });
  }
  return { state, reset, choose, refresh, submit,
    end: (id: string) => write({ action: 'end', id }), remove: (id: string) => write({ action: 'delete_template', id }) };
}
