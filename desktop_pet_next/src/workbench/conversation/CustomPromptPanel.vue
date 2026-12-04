<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref, watch } from 'vue';
import { createPromptEditor, type PromptApi } from '../app/custom-prompts';

const props = defineProps<{ scopeKey: string; api?: PromptApi; archived?: boolean }>();
const emit = defineEmits<{ open: [] }>();
const editor = createPromptEditor(), { state } = editor;
const opened = ref(false), deleting = ref(''), root = ref<HTMLElement>();
const locked = computed(() => state.busy || !state.snapshot || !!props.archived);
watch(() => [props.scopeKey, props.api, props.archived] as const, () => {
  editor.reset(props.api); opened.value = false; deleting.value = '';
}, { immediate: true, flush: 'sync' });
function close() { opened.value = false; deleting.value = ''; }
function toggle() {
  if (opened.value) { close(); return; }
  opened.value = true; emit('open'); void editor.refresh();
}
function outside(e: PointerEvent) { if (!root.value?.contains(e.target as Node)) close(); }
function escape(e: KeyboardEvent) { if (opened.value && e.key === 'Escape' && !e.isComposing) close(); }
onMounted(() => { document.addEventListener('pointerdown', outside); document.addEventListener('keydown', escape); });
onScopeDispose(() => {
  editor.reset(); document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', escape);
});
</script>
<template>
  <div ref="root" class="prompt-control">
    <button type="button" class="icon-button prompt-trigger" aria-label="自定义提示" title="管理当前会话的自定义提示"
      :aria-expanded="opened" :disabled="!api || archived" @mousedown.prevent @click="toggle">提示</button>
    <section v-if="opened" class="prompt-panel" aria-label="自定义提示面板">
      <header><strong>自定义提示</strong><button type="button" aria-label="关闭提示面板" @click="close">关闭</button></header>
      <p class="hint">提示只对当前会话生效，不会发送消息。</p>
      <div v-if="state.snapshot" class="prompt-group">
        <h4>已启用 <small>{{ state.snapshot.active.length }} / 8</small></h4>
        <p v-if="!state.snapshot.active.length" class="hint">这个会话还没有启用提示。</p>
        <div v-for="r in state.snapshot.active" :key="r.id" class="prompt-item">
          <div class="row-main"><b>{{ r.title }}</b><small>{{ r.keep_on_compaction ? '二级压缩后保留' : '二级压缩时结束' }}</small></div>
          <button type="button" :disabled="locked" @click="editor.choose(r, true)">修改</button>
          <button type="button" :disabled="locked" @click="editor.end(r.id)">结束</button>
        </div>
      </div>
      <div class="prompt-group">
        <h4>{{ state.editing ? '修改已启用的提示' : '写一条提示' }}<button v-if="state.editing" type="button" :disabled="state.busy" @click="editor.choose()">取消修改</button></h4>
        <input v-model="state.draft.title" aria-label="提示名称" placeholder="名称（可选）" maxlength="80" :disabled="state.busy" @keydown.enter.prevent />
        <textarea v-model="state.draft.text" aria-label="提示内容" placeholder="例如：讨论设计时，先给出一个可执行的方案。" rows="3" maxlength="4000" :disabled="state.busy" />
        <label class="keep"><input v-model="state.draft.keep_on_compaction" type="checkbox" :disabled="state.busy" @keydown.enter.prevent />二级记忆压缩后仍保留这条提示</label>
        <div class="actions"><button type="button" class="primary" :disabled="locked || !state.draft.text.trim()" @click="editor.submit()">{{ state.editing ? '保存修改' : '应用到本会话' }}</button>
          <button type="button" :disabled="locked || !state.draft.text.trim()" @click="editor.submit(true)">存为常用</button></div>
      </div>
      <details v-if="state.snapshot" class="prompt-group">
        <summary>常用模板（{{ state.snapshot.templates.length }}）</summary>
        <p v-if="!state.snapshot.templates.length" class="hint">将草稿「存为常用」后，就能在这里选用。</p>
        <div v-for="r in state.snapshot.templates" :key="r.id" class="prompt-item">
          <div class="row-main"><b>{{ r.title }}</b><small>{{ r.text }}</small></div>
          <button type="button" :disabled="locked" @click="editor.choose(r); deleting = ''">选用</button>
          <template v-if="deleting === r.id"><button type="button" :disabled="locked" @click="deleting = ''; editor.remove(r.id)">确认删除</button><button type="button" @click="deleting = ''">取消</button></template>
          <button v-else type="button" :disabled="locked" @click="deleting = r.id">删除</button>
        </div>
      </details>
      <p v-if="state.busy" role="status" class="hint">正在同步…</p>
      <p v-if="state.notice" role="status">{{ state.notice }}</p>
      <p v-if="state.error" role="alert">{{ state.error }} <button type="button" :disabled="state.busy" @click="editor.refresh()">重新读取</button></p>
    </section>
  </div>
</template>
<style scoped>
.prompt-trigger { font: inherit; font-size: 12px; width: auto; padding-inline: 5px; }
.prompt-trigger[aria-expanded="true"] { color: var(--accent); background: var(--accent-soft); }
.prompt-panel { box-sizing: border-box; position: absolute; bottom: calc(100% + 6px); left: 0; width: min(410px, 100%); max-height: min(58vh, 530px); overflow: auto; overscroll-behavior: contain; padding: 12px 14px; border: 1px solid var(--line-strong); border-radius: 12px; color: var(--text); background: var(--surface); box-shadow: 0 6px 24px var(--shadow); z-index: 21; font-size: 12px; line-height: 1.6; }
.prompt-panel header, .prompt-panel h4, .prompt-item, .actions, .keep { display: flex; align-items: center; gap: 6px; }
.prompt-panel header, .prompt-panel h4 { justify-content: space-between; }
.prompt-panel header strong { font-size: 15px; }
.prompt-panel h4, .prompt-panel p { margin: 3px 0; }
.prompt-panel small, .hint { color: var(--muted); font-weight: normal; }
.prompt-panel button { flex: none; border: 1px solid var(--line); border-radius: 6px; color: var(--text); background: transparent; padding: 3px 7px; font: inherit; cursor: pointer; }
.prompt-panel .primary, .prompt-panel button:hover { background: var(--accent-soft); }
.prompt-panel button:disabled { opacity: .55; cursor: default; }
.prompt-group { margin-top: 8px; padding-top: 7px; border-top: 1px solid var(--line); }
.prompt-group summary { cursor: pointer; font-weight: 600; }
.prompt-item { margin-top: 4px; }
.row-main { flex: 1; min-width: 0; }
.row-main b, .row-main small { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.prompt-group > input, .prompt-group textarea { box-sizing: border-box; width: 100%; min-width: 0; margin: 4px 0 0; padding: 6px 8px; color: var(--text); border: 1px solid var(--line); border-radius: 6px; background: transparent; font: inherit; }
.keep { margin: 4px 0 8px; }
.keep input { accent-color: var(--accent); }
</style>
