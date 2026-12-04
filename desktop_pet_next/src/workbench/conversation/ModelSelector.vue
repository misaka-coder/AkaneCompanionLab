<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import type { SessionView } from '../app/models';
import { createModelSelection, type ModelSelectionApi } from '../app/model-selection';
const props = defineProps<{ session: SessionView; demo?: boolean; scopeKey: string; api?: ModelSelectionApi }>();
const emit = defineEmits<{ settings: [] }>();
const opened = ref(false), query = ref('');
const selection = createModelSelection();
const { state } = selection;
const isAgent = computed(() => props.session.kind === 'agent');
const available = computed(() => isAgent.value && !props.demo && !!props.api);
let generation = 0;
watch(() => [props.scopeKey, props.session.id, props.session.kind, props.demo, props.api] as const, () => {
  generation++; opened.value = false; query.value = '';
  selection.reset(available.value ? props.api : undefined, props.session.id);
}, { immediate: true, flush: 'sync' });
onScopeDispose(() => { generation++; selection.reset(); });
function close() { generation++; opened.value = false; }
async function toggle() {
  generation++; opened.value = !opened.value; query.value = '';
  if (opened.value && available.value) await selection.refresh();
}
async function choose(model: string) {
  const current = generation;
  if (await selection.choose(model) && current === generation) close();
}
function configure() { if (!props.demo) { close(); emit('settings'); } }
const triggerLabel = computed(() => state.snapshot
  ? (state.snapshot.override_model || `跟随默认 · ${state.snapshot.effective_model || '未配置'}`)
  : `最近实际 · ${props.session.model || '未报告'}`);
const filtered = computed(() => state.models.filter(model => model.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase())));
const disabled = computed(() => !state.snapshot || state.reading || state.loadingOptions || state.saving || state.uncertain);
</script>
<template>
  <div class="model-control" @keydown.esc.stop="close">
    <button type="button" class="model-trigger" :aria-expanded="opened" aria-label="模型与切换设置"
      :title="isAgent ? '选择模型，仅新运行生效' : 'Bot 共享模型配置'" @click="toggle">
      <span class="model-label">{{ triggerLabel }}</span><span class="model-chevron" aria-hidden="true">⌄</span>
    </button>
    <div v-if="opened" class="model-popover" role="region" aria-label="模型选择">
      <template v-if="!demo && isAgent && api">
        <header><strong>选择模型</strong><span class="model-caution">仅新运行生效</span></header>
        <input v-model="query" type="search" aria-label="搜索模型" placeholder="搜索模型…" />
        <p v-if="state.reading || state.loadingOptions" role="status">正在加载模型…</p>
        <p v-if="state.saving" role="status">正在保存…</p>
        <div class="model-options" role="group" aria-label="可用模型">
          <button type="button" class="model-option" :disabled="disabled" :aria-pressed="state.snapshot?.override_model === ''" @click="choose('')">
            <span>跟随默认 <small>动态继承{{ state.snapshot?.default_model ? ` · ${state.snapshot.default_model}` : '' }}</small></span>
            <span v-if="state.snapshot?.override_model === ''" class="model-check" aria-hidden="true">✓</span>
          </button>
          <button v-for="model in filtered" :key="model" type="button" class="model-option" :disabled="disabled" :aria-pressed="state.snapshot?.override_model === model" @click="choose(model)">
            <span>{{ model }}</span><span v-if="state.snapshot?.override_model === model" class="model-check" aria-hidden="true">✓</span>
          </button>
        </div>
        <p v-if="!state.loadingOptions && state.candidateRef && !filtered.length" class="model-caution">{{ state.models.length ? '没有匹配的模型' : '暂无可用候选，仍可跟随默认' }}</p>
        <p v-if="state.readError" class="model-error" role="alert">读取失败：{{ state.readError }}</p>
        <p v-if="state.optionsError" class="model-error" role="alert">候选读取失败：{{ state.optionsError }}</p>
        <p v-if="state.saveError" class="model-error" role="alert">保存未确认：{{ state.saveError }}</p>
        <p v-if="state.notice && state.saveError" role="status">{{ state.notice }}</p>
        <p v-if="state.uncertain" class="model-error">结果仍未知，请重新加载核对；不会自动重发。</p>
        <button v-if="state.readError || state.optionsError || state.saveError" type="button" class="model-settings" :disabled="state.reading || state.loadingOptions || state.saving" @click="selection.refresh()">重新加载</button>
      </template>
      <template v-else>
        <p class="model-caution">{{ demo ? '示例不连接模型服务。' : isAgent ? '独立选模暂不可用。' : '角色使用 Bot 共享配置，不是独立会话设置。' }}</p>
        <button v-if="!isAgent || demo" type="button" class="model-settings" :disabled="demo" @click="configure">打开模型配置…</button>
      </template>
    </div>
  </div>
</template>
<style scoped>
.model-control { position: relative; min-width: 0; flex: 0 1 auto; }
.model-trigger { display: flex; align-items: center; gap: 6px; max-width: 220px; min-height: 28px; padding: 4px 8px; font: inherit; font-size: 11px; color: var(--muted); border: 1px solid var(--line); border-radius: 7px; background: transparent; cursor: pointer; }
.model-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.model-chevron { flex: none; }
.model-popover { position: absolute; bottom: calc(100% + 12px); right: 0; width: min(350px, 76vw); max-height: min(620px, 70vh); overflow: auto; box-sizing: border-box; padding: 12px; border: 1px solid var(--line-strong); border-radius: 10px; background: var(--surface); color: var(--text); box-shadow: 0 4px 20px var(--shadow); font-size: 12px; line-height: 1.7; z-index: 21; }
.model-popover header { display: flex; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.model-popover p { margin: 6px 0; overflow-wrap: anywhere; }
.model-popover input { box-sizing: border-box; width: 100%; padding: 7px 9px; border: 1px solid var(--line); border-radius: 6px; color: var(--text); background: transparent; font: inherit; }
.model-options { margin-top: 8px; }
.model-option { display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%; padding: 8px; text-align: left; border: 0; border-radius: 6px; background: transparent; color: var(--text); font: inherit; cursor: pointer; overflow-wrap: anywhere; }
.model-option:hover, .model-option[aria-pressed="true"] { background: var(--accent-soft); }
.model-option small { display: block; color: var(--muted); }
.model-check { flex: none; color: var(--accent); }
.model-settings { padding: 5px 9px; border: 1px solid var(--line); border-radius: 6px; background: var(--accent-soft); color: var(--text); cursor: pointer; }
button:disabled { opacity: .6; cursor: default; }
.model-caution { color: var(--muted); font-size: 11px; }
.model-error { color: var(--danger, #ad4141); }
@media(max-width: 760px) { .model-trigger { max-width: 145px; } }
</style>
