<script setup lang="ts">
import { computed, getCurrentInstance, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import type { RequestedMemoryRef, SessionView } from "../app/models";
import Icon from "../ui/WorkbenchIcon.vue";
import UsageSummary from "../trace/UsageSummary.vue";
import ModelSelector from './ModelSelector.vue';
import CustomPromptPanel from './CustomPromptPanel.vue';
import type { PromptApi } from '../app/custom-prompts';
import type { ModelSelectionApi } from '../app/model-selection';
import { draftKey, readDraft, writeDraft } from "../app/drafts";
import { exactRun } from '../app/recovery';
import {
  MAX_SELECTED_SKILLS,
  detectSlashSkillQuery,
  filterWorkbenchSkills,
  skillLabel,
  removeSlashSkillToken,
  type SlashSkillTrigger,
  type WorkbenchSkillItem,
} from "./composer-skills";
import {
  MAX_SELECTED_MEMORIES,
  formatMemoryChipLabel,
  memoryRefKey,
} from "../memory/composer-memories";
import {
  detectAtMemoryQuery,
  filterQuickMemoriesLocal,
  formatQuickMemoryMetaLine,
  formatQuickMemoryShortDate,
  removeAtMemoryToken,
  toRequestedMemoryRef,
  type AtMemoryTrigger,
  type QuickMemoryItem,
  type QuickMemoryNodeType,
} from "./composer-memories-trigger";

const props = defineProps<{
  session: SessionView;
  demo?: boolean;
  attachments?: string[];
  skills?: WorkbenchSkillItem[];
  skillsLoading?: boolean;
  skillsError?: string;
  selectedSkills?: string[];
  selectedMemories?: RequestedMemoryRef[];
  searchMemories?: (params: {
    query: string;
    nodeType: QuickMemoryNodeType;
    signal: AbortSignal;
  }) => Promise<QuickMemoryItem[]>;
  draftScope: string;
  uploading?: boolean;
  modelApi?: ModelSelectionApi;
  promptApi?: PromptApi;
}>();
const emit = defineEmits<{
  send: [text: string, accepted: (ok: boolean, error?: string, clearDraft?: boolean) => void];
  stop: [];
  goal: [];
  settings: [];
  attach: [];
  files: [files: File[]];
  clearAttachments: [];
  removeAttachment: [index: number];
  loadSkills: [];
  addSkill: [name: string];
  removeSkill: [name: string];
  addMemory: [memory: RequestedMemoryRef];
  removeMemory: [memory: Pick<RequestedMemoryRef, "memory_id" | "conversation">];
  openMemory: [];
}>();
// Submission ownership follows the same exact scope as the persisted draft.
// Switching away does not release the original request's duplicate-send guard.
const pendingKeys = reactive(new Set<string>());
const sendErrors = reactive(new Map<string, string>());
const currentKey = computed(() => draftKey(props.draftScope, props.session.id));
const pending = computed(() => pendingKeys.has(currentKey.value));
const sendError = computed(() => sendErrors.get(currentKey.value));
const draft = ref("");
const textarea = ref<HTMLTextAreaElement>();
const composerEl = ref<HTMLElement>();
const draftError = ref('');

// Slash & button skill menu state (scoped cleanly; resets on session switch).
const menuMode = ref<"closed" | "slash" | "button">("closed");
const slashTrigger = ref<SlashSkillTrigger | null>(null);
const dismissedSlashKey = ref<string | null>(null);
const activeIndex = ref(0);
const isComposing = ref(false);

// `@` & button quick memory picker state (mutually exclusive with skill menu).
const memoryMenuMode = ref<"closed" | "at" | "button">("closed");
const atTrigger = ref<AtMemoryTrigger | null>(null);
const dismissedAtKey = ref<string | null>(null);
const memoryNodeType = ref<QuickMemoryNodeType>("episodic");
const memoryItems = ref<QuickMemoryItem[]>([]);
const memoryLoading = ref(false);
const memoryError = ref("");
const memoryActiveIndex = ref(0);
const memoryCache = new Map<string, QuickMemoryItem[]>();
let memoryFetchTimer: number | undefined;
let memoryAbort: AbortController | undefined;
let memoryTicket = 0;

const selectedSkillList = computed(() => props.selectedSkills ?? []);
const skillLimitReached = computed(() => selectedSkillList.value.length >= MAX_SELECTED_SKILLS);
const selectedMemoryList = computed(() => props.selectedMemories ?? []);
const selectedMemoryKeys = computed(() => new Set(selectedMemoryList.value.map(memoryRefKey)));
const memoryLimitReached = computed(() => selectedMemoryList.value.length >= MAX_SELECTED_MEMORIES);
const activeQuery = computed(() => (menuMode.value === "slash" ? slashTrigger.value?.query ?? "" : ""));
const filteredSkills = computed(() => filterWorkbenchSkills(props.skills ?? [], activeQuery.value).map(item => {
  const label = skillLabel(item.name);
  const title = label === item.name ? label : `${label} · ${item.name}`;
  return { ...item, titleParts: splitMatch(title, activeQuery.value) };
}));
const menuOpen = computed(() => menuMode.value !== "closed" && !props.session.archived);
const activeMemoryQuery = computed(() => (memoryMenuMode.value === "at" ? atTrigger.value?.query ?? "" : ""));
const memoryMenuOpen = computed(() => memoryMenuMode.value !== "closed" && !props.session.archived);

const canStop = computed(() => props.demo ? ['running','queued'].includes(props.session.status)
  : exactRun(props.session) && !props.session.controlBusy && (props.session.recovery?.stage
    ? !!props.session.recovery.stoppable : ['running','queued'].includes(props.session.status)));
const attachmentOnly = computed(() => (!!props.attachments?.length || !!selectedSkillList.value.length || !!selectedMemoryList.value.length) && !draft.value.trim());
const primaryStop = computed(() => canStop.value && !draft.value.trim() && !props.attachments?.length && !selectedSkillList.value.length && !selectedMemoryList.value.length);

watch(
  currentKey,
  (key) => {
    const saved = readDraft(key);
    draft.value = saved.text;
    draftError.value = saved.error;
    closeMenu();
    closeMemoryMenu();
    memoryNodeType.value = "episodic";
  },
  { immediate: true, flush: 'sync' },
);
watch(draft, text => { draftError.value = writeDraft(currentKey.value, text); }, {flush:'sync'});
watch(draft, async () => {
  await nextTick();
  const el = textarea.value;
  if (el) { el.style.height = 'auto'; el.style.height = `${Math.min(180, el.scrollHeight)}px`; }
}, {immediate:true});
watch(filteredSkills, (list) => {
  if (!list.length) activeIndex.value = 0;
  else if (activeIndex.value >= list.length) activeIndex.value = 0;
});
watch(memoryItems, (list) => {
  if (!list.length) memoryActiveIndex.value = 0;
  else if (memoryActiveIndex.value >= list.length) memoryActiveIndex.value = 0;
});

function closeMenu(rememberSlash = false) {
  if (rememberSlash && menuMode.value === "slash" && slashTrigger.value) {
    dismissedSlashKey.value = `${slashTrigger.value.start}:${slashTrigger.value.query}`;
  } else {
    dismissedSlashKey.value = null;
  }
  menuMode.value = "closed";
  slashTrigger.value = null;
  activeIndex.value = 0;
}

function cancelMemoryFetch() {
  clearTimeout(memoryFetchTimer);
  memoryFetchTimer = undefined;
  memoryAbort?.abort();
  memoryAbort = undefined;
}

function closeMemoryMenu(rememberAt = false) {
  cancelMemoryFetch();
  memoryTicket++;
  if (rememberAt && memoryMenuMode.value === "at" && atTrigger.value) {
    dismissedAtKey.value = `${atTrigger.value.start}:${atTrigger.value.query}`;
  } else {
    dismissedAtKey.value = null;
  }
  memoryMenuMode.value = "closed";
  atTrigger.value = null;
  memoryLoading.value = false;
  memoryError.value = "";
  memoryActiveIndex.value = 0;
}

function memoryCacheKey(nodeType: QuickMemoryNodeType) {
  return `${currentKey.value}\u001f${nodeType}`;
}

function scheduleMemorySearch(immediate = false) {
  cancelMemoryFetch();
  const query = activeMemoryQuery.value.trim();
  const nodeType = memoryNodeType.value;
  const cacheKey = memoryCacheKey(nodeType);
  const cached = memoryCache.get(cacheKey);
  if (cached) {
    memoryItems.value = query
      ? filterQuickMemoriesLocal(cached, nodeType, query)
      : [...cached];
    memoryError.value = "";
  } else if (!query) {
    memoryItems.value = [];
  }
  if (!props.searchMemories) {
    memoryLoading.value = false;
    memoryError.value = "当前会话暂不支持快速检索回忆。";
    return;
  }
  const ticket = ++memoryTicket;
  const scopeKey = currentKey.value;
  memoryLoading.value = true;
  const run = async () => {
    const controller = new AbortController();
    memoryAbort = controller;
    try {
      const list = await props.searchMemories!({
        query,
        nodeType,
        signal: controller.signal,
      });
      if (ticket !== memoryTicket || currentKey.value !== scopeKey || !memoryMenuOpen.value) return;
      memoryItems.value = list;
      memoryError.value = "";
      if (!query) {
        memoryCache.set(cacheKey, list);
        if (memoryCache.size > 24) {
          const oldest = memoryCache.keys().next().value;
          if (oldest) memoryCache.delete(oldest);
        }
      }
    } catch (e) {
      if (ticket !== memoryTicket || currentKey.value !== scopeKey || !memoryMenuOpen.value) return;
      if ((e as { name?: string })?.name === "AbortError") return;
      if (!memoryItems.value.length) {
        memoryError.value = "暂未读取到当前会话的回忆列表。";
      }
    } finally {
      if (ticket === memoryTicket) {
        if (memoryAbort === controller) memoryAbort = undefined;
        memoryLoading.value = false;
      }
    }
  };
  if (immediate || !query) {
    void run();
  } else {
    memoryFetchTimer = window.setTimeout(() => {
      memoryFetchTimer = undefined;
      void run();
    }, 150);
  }
}

function syncSlashMenu() {
  if (props.session.archived || isComposing.value) return;
  const el = textarea.value;
  if (!el) return;
  const caret = el.selectionStart ?? draft.value.length;
  if (el.selectionStart !== el.selectionEnd) {
    if (menuMode.value === "slash") closeMenu();
    if (memoryMenuMode.value === "at") closeMemoryMenu();
    return;
  }
  const trigger = detectSlashSkillQuery(draft.value, caret);
  if (trigger) {
    if (memoryMenuMode.value !== "closed") closeMemoryMenu();
    const key = `${trigger.start}:${trigger.query}`;
    if (dismissedSlashKey.value === key) return;
    dismissedSlashKey.value = null;
    slashTrigger.value = trigger;
    if (menuMode.value !== "slash") {
      menuMode.value = "slash";
      activeIndex.value = 0;
      emit("loadSkills");
    }
    return;
  }
  dismissedSlashKey.value = null;
  if (menuMode.value === "slash") closeMenu();

  const memoryTrigger = detectAtMemoryQuery(draft.value, caret);
  if (!memoryTrigger) {
    dismissedAtKey.value = null;
    if (memoryMenuMode.value === "at") closeMemoryMenu();
    return;
  }
  const atKey = `${memoryTrigger.start}:${memoryTrigger.query}`;
  if (dismissedAtKey.value === atKey) return;
  dismissedAtKey.value = null;
  const queryChanged =
    memoryMenuMode.value !== "at" || atTrigger.value?.query !== memoryTrigger.query;
  atTrigger.value = memoryTrigger;
  if (memoryMenuMode.value !== "at") {
    memoryMenuMode.value = "at";
    memoryActiveIndex.value = 0;
  }
  if (queryChanged) scheduleMemorySearch(memoryTrigger.query === "");
}

function toggleSkillMenu() {
  if (props.session.archived) return;
  if (menuMode.value === "button") {
    closeMenu();
    return;
  }
  closeMemoryMenu();
  slashTrigger.value = null;
  dismissedSlashKey.value = null;
  menuMode.value = "button";
  activeIndex.value = 0;
  emit("loadSkills");
}

function toggleMemoryMenu() {
  if (props.session.archived) return;
  if (memoryMenuMode.value === "button") {
    closeMemoryMenu();
    return;
  }
  closeMenu();
  atTrigger.value = null;
  dismissedAtKey.value = null;
  memoryMenuMode.value = "button";
  memoryActiveIndex.value = 0;
  scheduleMemorySearch(true);
}

function switchMemoryNodeType(next: QuickMemoryNodeType) {
  if (memoryNodeType.value === next) return;
  memoryNodeType.value = next;
  memoryActiveIndex.value = 0;
  scheduleMemorySearch(true);
}

function isMemorySelected(item: QuickMemoryItem): boolean {
  return selectedMemoryKeys.value.has(memoryRefKey(item));
}

function chooseMemory(item: QuickMemoryItem) {
  const selected = isMemorySelected(item);
  if (selected) {
    emit("removeMemory", { memory_id: item.memory_id, conversation: item.conversation });
  } else if (!memoryLimitReached.value) {
    emit("addMemory", toRequestedMemoryRef(item));
  } else {
    return;
  }
  const trigger = memoryMenuMode.value === "at" ? atTrigger.value : null;
  closeMemoryMenu();
  if (trigger) {
    const cleaned = removeAtMemoryToken(draft.value, trigger);
    draft.value = cleaned.text;
    void nextTick(() => {
      const el = textarea.value;
      if (el) {
        el.focus();
        el.setSelectionRange(cleaned.caret, cleaned.caret);
      }
    });
  } else {
    void nextTick(() => textarea.value?.focus());
  }
}

function openFullMemoryJournal() {
  closeMemoryMenu();
  emit("openMemory");
}

function chooseSkill(item: WorkbenchSkillItem) {
  const alreadySelected = selectedSkillList.value.includes(item.name);
  if (alreadySelected) {
    if (menuMode.value === "button") emit("removeSkill", item.name);
  } else if (!skillLimitReached.value) {
    emit("addSkill", item.name);
  }
  const trigger = menuMode.value === "slash" ? slashTrigger.value : null;
  closeMenu();
  if (trigger) {
    const cleaned = removeSlashSkillToken(draft.value, trigger);
    draft.value = cleaned.text;
    void nextTick(() => {
      const el = textarea.value;
      if (el) {
        el.focus();
        el.setSelectionRange(cleaned.caret, cleaned.caret);
      }
    });
  } else {
    void nextTick(() => textarea.value?.focus());
  }
}

function splitMatch(name: string, query: string): { before: string; match: string; after: string } {
  const q = query.trim();
  if (!q) return { before: name, match: "", after: "" };
  const idx = name.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) return { before: name, match: "", after: "" };
  return {
    before: name.slice(0, idx),
    match: name.slice(idx, idx + q.length),
    after: name.slice(idx + q.length),
  };
}

function submit() {
  if (draft.value.trim() && !props.session.archived && !pending.value && !props.uploading) {
    closeMenu();
    closeMemoryMenu();
    const key = currentKey.value,
      text = draft.value;
    pendingKeys.add(key);
    sendErrors.delete(key);
    let settled = false;
    emit("send", text, (ok, error, clearDraft = true) => {
      if (settled) return;
      settled = true;
      pendingKeys.delete(key);
      if (!ok) { sendErrors.set(key, error || '发送失败，请重试。'); return; }
      if (!clearDraft) return;
      if (currentKey.value === key && draft.value === text) draft.value = "";
      else if (readDraft(key).text === text) {
        const saveError = writeDraft(key, '');
        if (saveError) sendErrors.set(key, saveError);
      }
    });
  }
}

function keydown(event: KeyboardEvent) {
  if (event.isComposing || isComposing.value) return;
  if (menuOpen.value) {
    const list = filteredSkills.value;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (list.length) activeIndex.value = (activeIndex.value + 1) % list.length;
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (list.length) activeIndex.value = (activeIndex.value - 1 + list.length) % list.length;
      return;
    }
    if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
      if (list.length) {
        event.preventDefault();
        chooseSkill(list[activeIndex.value] ?? list[0]);
        return;
      }
    }
    if (event.key === "Escape") {
      event.preventDefault();
      closeMenu(true);
      return;
    }
  }
  if (memoryMenuOpen.value) {
    const list = memoryItems.value;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (list.length) memoryActiveIndex.value = (memoryActiveIndex.value + 1) % list.length;
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (list.length) memoryActiveIndex.value = (memoryActiveIndex.value - 1 + list.length) % list.length;
      return;
    }
    if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
      if (list.length) {
        event.preventDefault();
        chooseMemory(list[memoryActiveIndex.value] ?? list[0]);
        return;
      }
    }
    if (event.key === "Escape") {
      event.preventDefault();
      closeMemoryMenu(true);
      return;
    }
  }
  if (
    event.key === "Backspace" &&
    !menuOpen.value &&
    !memoryMenuOpen.value &&
    (selectedMemoryList.value.length > 0 || selectedSkillList.value.length > 0) &&
    textarea.value &&
    textarea.value.selectionStart === 0 &&
    textarea.value.selectionEnd === 0
  ) {
    event.preventDefault();
    if (selectedMemoryList.value.length > 0) {
      const last = selectedMemoryList.value[selectedMemoryList.value.length - 1];
      emit("removeMemory", { memory_id: last.memory_id, conversation: last.conversation });
    } else {
      emit("removeSkill", selectedSkillList.value[selectedSkillList.value.length - 1]);
    }
    return;
  }
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    submit();
  }
}

function handleDocumentPointerDown(event: PointerEvent) {
  if (!menuOpen.value && !memoryMenuOpen.value) return;
  const target = event.target as Node | null;
  if (target && composerEl.value?.contains(target)) return;
  if (menuOpen.value) closeMenu();
  if (memoryMenuOpen.value) closeMemoryMenu();
}

function handleDocumentKeydown(event: KeyboardEvent) {
  if ((!menuOpen.value && !memoryMenuOpen.value) || event.key !== "Escape") return;
  event.preventDefault();
  if (menuOpen.value) closeMenu(true);
  if (memoryMenuOpen.value) closeMemoryMenu(true);
}

if (getCurrentInstance()) {
  onMounted(() => {
    document.addEventListener("pointerdown", handleDocumentPointerDown);
    document.addEventListener("keydown", handleDocumentKeydown);
  });
  onBeforeUnmount(() => {
    cancelMemoryFetch();
    document.removeEventListener("pointerdown", handleDocumentPointerDown);
    document.removeEventListener("keydown", handleDocumentKeydown);
  });
}

function paste(event: ClipboardEvent) {
  const files = Array.from(event.clipboardData?.files || []);
  if (!files.length || props.demo || props.session.archived) return;
  // Let mixed text paste normally; only consume a file-only clipboard event.
  if (!event.clipboardData?.getData('text/plain')) event.preventDefault();
  emit('files', files);
}
function attachmentIcon(name: string): string {
  return /\.(png|jpe?g|gif|webp|bmp|svg|avif)$/i.test(name.trim()) ? 'image' : 'file';
}

function focusInput() {
  void nextTick(() => {
    const el = textarea.value;
    if (!el) return;
    el.focus();
    const end = el.value.length;
    el.setSelectionRange(end, end);
  });
}

defineExpose({ focusInput });
</script>
<template>
  <div class="composer-area">
    <form ref="composerEl" class="composer" @submit.prevent="submit">
      <div
        v-if="menuOpen"
        class="composer-skill-popover"
        role="listbox"
        aria-label="选择要预载的技能"
      >
        <div class="composer-skill-popover-head">
          <span class="composer-skill-popover-title">
            <Icon name="sparkles" :size="13" />
            <span>{{ skillLimitReached ? `已选满 ${MAX_SELECTED_SKILLS} 个技能` : '预载技能' }}</span>
          </span>
          <span class="composer-skill-popover-hint">↑↓ 选择 · Enter 确认 · Esc 关闭</span>
        </div>
        <div v-if="skillsLoading && !filteredSkills.length" class="composer-skill-empty">正在读取当前会话可用技能…</div>
        <div v-else-if="skillsError && !filteredSkills.length" class="composer-skill-empty">{{ skillsError }}</div>
        <div v-else-if="!filteredSkills.length" class="composer-skill-empty">
          {{ activeQuery ? `没有匹配「${activeQuery}」的技能` : '当前会话暂无可预载技能' }}
        </div>
        <div v-else class="composer-skill-list">
          <button
            v-for="(item, index) in filteredSkills"
            :key="item.name"
            type="button"
            class="composer-skill-option"
            :class="{
              active: index === activeIndex,
              selected: selectedSkillList.includes(item.name),
              disabled: !selectedSkillList.includes(item.name) && skillLimitReached,
            }"
            role="option"
            :aria-selected="selectedSkillList.includes(item.name)"
            @mouseenter="activeIndex = index"
            @mousedown.prevent="chooseSkill(item)"
          >
            <Icon name="sparkles" :size="13" class="composer-skill-option-icon" />
            <span class="composer-skill-option-main">
              <span class="composer-skill-option-name">
                {{ item.titleParts.before }}<mark v-if="item.titleParts.match" class="composer-skill-match">{{ item.titleParts.match }}</mark>{{ item.titleParts.after }}
              </span>
              <span v-if="item.description" class="composer-skill-option-desc" :title="item.description">{{ item.description }}</span>
            </span>
            <Icon v-if="selectedSkillList.includes(item.name)" name="check" :size="13" class="composer-skill-option-check" />
          </button>
        </div>
      </div>

      <div
        v-if="memoryMenuOpen"
        class="composer-skill-popover composer-memory-popover"
        role="listbox"
        aria-label="选择要引用的回忆"
      >
        <div class="composer-skill-popover-head composer-memory-popover-head">
          <span class="composer-skill-popover-title">
            <Icon name="book" :size="13" />
            <span>{{ memoryLimitReached ? `已选满 ${MAX_SELECTED_MEMORIES} 段回忆` : '引用回忆' }}</span>
          </span>
          <div class="composer-memory-tabs" role="tablist" aria-label="回忆类型">
            <button
              type="button"
              role="tab"
              class="composer-memory-tab"
              :class="{ active: memoryNodeType === 'episodic' }"
              :aria-selected="memoryNodeType === 'episodic'"
              @mousedown.prevent="switchMemoryNodeType('episodic')"
            >时光</button>
            <button
              type="button"
              role="tab"
              class="composer-memory-tab"
              :class="{ active: memoryNodeType === 'semantic' }"
              :aria-selected="memoryNodeType === 'semantic'"
              @mousedown.prevent="switchMemoryNodeType('semantic')"
            >一直记得</button>
          </div>
        </div>
        <div v-if="memoryLoading && !memoryItems.length" class="composer-skill-empty">正在翻找这段回忆…</div>
        <div v-else-if="memoryError && !memoryItems.length" class="composer-skill-empty">{{ memoryError }}</div>
        <div v-else-if="!memoryItems.length" class="composer-skill-empty">
          {{ activeMemoryQuery ? `没有匹配「${activeMemoryQuery}」的回忆摘要` : (memoryNodeType === 'semantic' ? '当前会话暂无「一直记得」卡片' : '当前会话暂无可引用的阶段回忆') }}
        </div>
        <div v-else class="composer-skill-list">
          <button
            v-for="(item, index) in memoryItems"
            :key="`${item.conversation}:${item.memory_id}`"
            type="button"
            class="composer-skill-option composer-memory-option"
            :class="{
              active: index === memoryActiveIndex,
              selected: isMemorySelected(item),
              disabled: !isMemorySelected(item) && memoryLimitReached,
            }"
            role="option"
            :aria-selected="isMemorySelected(item)"
            @mouseenter="memoryActiveIndex = index"
            @mousedown.prevent="chooseMemory(item)"
          >
            <Icon name="book" :size="13" class="composer-skill-option-icon" />
            <span class="composer-skill-option-main">
              <span class="composer-memory-option-row">
                <span v-if="formatQuickMemoryShortDate(item)" class="composer-memory-option-date">{{ formatQuickMemoryShortDate(item) }}</span>
                <span class="composer-skill-option-name">
                  <template v-if="activeMemoryQuery">
                    {{ splitMatch(item.title, activeMemoryQuery).before }}<mark v-if="splitMatch(item.title, activeMemoryQuery).match" class="composer-skill-match">{{ splitMatch(item.title, activeMemoryQuery).match }}</mark>{{ splitMatch(item.title, activeMemoryQuery).after }}
                  </template>
                  <template v-else>{{ item.title }}</template>
                </span>
              </span>
              <span class="composer-skill-option-desc" :title="formatQuickMemoryMetaLine(item)">{{ formatQuickMemoryMetaLine(item) }}</span>
            </span>
            <Icon v-if="isMemorySelected(item)" name="check" :size="13" class="composer-skill-option-check" />
          </button>
        </div>
        <div class="composer-memory-popover-foot">
          <span class="composer-skill-popover-hint">↑↓ 选择 · Enter 挂上 · Esc 关闭</span>
          <button
            type="button"
            class="composer-memory-journal-link"
            @mousedown.prevent="openFullMemoryJournal"
          >翻完整手账</button>
        </div>
      </div>

      <div v-if="attachments?.length" class="composer-attachments">
        <span v-for="(name, index) in attachments" :key="index" class="attachment-chip" :title="name"><Icon :name="attachmentIcon(name)" :size="13" class="attachment-kind-icon" /><span class="attachment-name">{{ name }}</span><button
          type="button"
          class="icon-button" :aria-label="`移除附件 ${name}`"
          @click="emit('removeAttachment', index)"
        ><Icon name="close" :size="12" /></button></span>
      </div>

      <div v-if="selectedSkillList.length" class="composer-skill-row" aria-label="已选预载技能">
        <span
          v-for="name in selectedSkillList"
          :key="name"
          class="composer-skill-tag"
          :title="`随本条消息预载技能：${name}（行首按退格可移除）`"
        >
          <Icon name="sparkles" :size="12" class="composer-skill-tag-icon" />
          <span class="composer-skill-tag-name">{{ skillLabel(name) }}</span>
          <button
            type="button"
            class="composer-skill-tag-remove"
            :aria-label="`移除技能 ${skillLabel(name)}`"
            @click="emit('removeSkill', name)"
          ><Icon name="close" :size="11" /></button>
        </span>
      </div>

      <div v-if="selectedMemories?.length" class="composer-memory-row" aria-label="随消息引用的回忆">
        <span
          v-for="item in selectedMemories"
          :key="memoryRefKey(item)"
          class="composer-memory-tag"
          :title="`随本条消息带入回忆：${item.title || item.memory_id}`"
        >
          <Icon name="book" :size="12" class="composer-memory-tag-icon" />
          <span class="composer-memory-tag-name">{{ formatMemoryChipLabel(item) }}</span>
          <button
            type="button"
            class="composer-skill-tag-remove"
            :aria-label="`移除回忆 ${item.title || item.memory_id}`"
            @click="emit('removeMemory', { memory_id: item.memory_id, conversation: item.conversation })"
          ><Icon name="close" :size="11" /></button>
        </span>
      </div>

      <textarea
        ref="textarea"
        v-model="draft"
        :disabled="session.archived"
        :placeholder="
          session.archived
            ? '恢复会话后继续讨论'
            : selectedMemories?.length
              ? '顺着这段回忆说点什么吧…'
            : selectedSkillList.length
              ? '接着写下你的要求…'
              : session.kind === 'character'
                ? '跟她说点什么，输入 / 预载技能、@ 引用回忆，或拖入图片与文件…'
                : '发消息或交给它一个任务，输入 / 预载技能、@ 引用回忆…'
        "
        aria-label="消息内容"
        rows="1"
        @input="syncSlashMenu"
        @click="syncSlashMenu"
        @keyup="syncSlashMenu"
        @compositionstart="isComposing = true"
        @compositionend="isComposing = false; syncSlashMenu()"
        @keydown="keydown"
        @paste="paste"
      ></textarea>
      <div class="composer-toolbar">
        <button
          v-if="!demo"
          type="button"
          class="icon-button attachment-button"
          aria-label="添加附件"
          :disabled="uploading || session.archived"
          @click="emit('attach')"
        >
          <Icon name="plus" :size="17" /><span>附件</span>
        </button>
        <button
          type="button"
          class="icon-button skill-trigger-button"
          :class="{ active: menuOpen || selectedSkillList.length > 0 }"
          aria-label="预载技能"
          :aria-expanded="menuOpen"
          title="预载技能 (/)"
          :disabled="session.archived"
          @click="toggleSkillMenu"
        >
          <Icon name="sparkles" :size="16" />
        </button>
        <button
          type="button"
          class="icon-button memory-trigger-button"
          :class="{ active: memoryMenuOpen || selectedMemoryList.length > 0 }"
          aria-label="引用回忆"
          :aria-expanded="memoryMenuOpen"
          title="引用回忆 (@)"
          :disabled="session.archived"
          @click="toggleMemoryMenu"
        >
          <Icon name="book" :size="15" />
        </button>
        <button v-if="!demo" type="button" class="icon-button" aria-label="目标" title="目标" @click="emit('goal')"><Icon name="target" :size="18" /></button>
        <CustomPromptPanel v-if="!demo" :scope-key="currentKey" :api="promptApi" :archived="session.archived" @open="closeMenu(true); closeMemoryMenu(true)" />
        <span v-if="session.archived || pending" class="composer-note">{{ session.archived ? '已归档' : '正在提交' }}</span>
        <span v-else-if="attachmentOnly" class="composer-inline-hint" role="status">{{ attachments?.length ? '请填写消息后发送附件。' : '请填写消息内容后发送。' }}</span
        ><span class="composer-spacer"></span>
        <UsageSummary :usage="session.usage" :demo="demo" />
          <ModelSelector :session="session" :demo="demo" :scope-key="draftScope" :api="modelApi" @settings="emit('settings')" />
        <button
          v-if="canStop && !primaryStop"
          type="button"
          class="icon-button stop-button"
          :aria-label="demo ? '停止示例运行' : '停止当前运行'"
          title="停止当前运行"
          @click="emit('stop')"
        >
          <Icon name="stop" :size="15" /></button
        ><button
          :type="primaryStop ? 'button' : 'submit'"
          class="send-button"
          :class="{'primary-stop':primaryStop}"
          :disabled="primaryStop ? false : !draft.trim() || session.archived || pending || uploading"
          :aria-label="primaryStop ? (demo ? '停止示例运行' : '停止当前运行') : demo ? '发送示例消息' : '发送消息'"
          :title="attachmentOnly ? (attachments?.length ? '请填写消息后发送附件' : '请填写消息内容后发送') : primaryStop ? '停止当前运行' : canStop ? '发送插话（不停止当前运行）' : '发送消息'"
          @click="primaryStop && emit('stop')"
        >
          <Icon :name="primaryStop ? 'stop' : 'arrow'" :size="primaryStop ? 15 : 19" />
        </button>
      </div>
    </form>
    <p v-if="draftError" class="composer-error" role="status">{{ draftError }}</p>
    <p v-if="sendError" class="composer-error" role="status">{{ sendError }}</p>
  </div>
</template>
<style scoped>
.composer-toolbar { flex-wrap: wrap; gap: 8px; }
.attachment-button { display: inline-flex; align-items: center; justify-content: center; gap: 4px; width: auto; padding: 4px; font-size: 12px; }
.skill-trigger-button.active { color: var(--accent); background: var(--accent-soft); }
.memory-trigger-button.active { color: var(--accent); background: var(--accent-soft); }
.send-button, .stop-button { flex: none; }
@media(max-width: 600px) {
  .composer-toolbar { gap: 6px; }
  .attachment-button span { display: none; }
}
</style>
