<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import Icon from "../ui/WorkbenchIcon.vue";
import type { RequestedMemoryRef } from "../app/models";
import {
  buildMonthWindows,
  cardMatchesMood,
  collectMoodOptions,
  DEMO_EPISODIC_CARDS,
  DEMO_MEMORY_CONVERSATIONS,
  DEMO_MEMORY_COVERAGE,
  DEMO_MEMORY_DETAILS,
  DEMO_MEMORY_DIALOGUE,
  DEMO_MEMORY_LINKED_CARDS,
  DEMO_SEMANTIC_CARDS,
  extractCardLead,
  formatCoverageLabel,
  formatTimeSpan,
  getCardMoodBadges,
  groupCardsByDay,
  isHighlightImportance,
  monthBounds,
  normalizeCardDetail,
  normalizeCardSummary,
  type MemoryCardDetail,
  type MemoryCardSummary,
  type MemoryConversationItem,
  type MemoryCoverage,
  type MemoryDialogueEntry,
  type MemoryMonthWindow,
  type WorkbenchMemoryApi,
} from "./memory-format";
import {
  buildMemorySnapshotKey,
  clearMemorySnapshots,
  getMemorySnapshot,
  setMemorySnapshot,
} from "./memory-cache";

const props = defineProps<{
  memoryApi?: WorkbenchMemoryApi;
  characterName: string;
  activeAgentId?: string;
  activeAgentName?: string;
  demo?: boolean;
}>();

const emit = defineEmits<{
  backToChat: [];
  openAppearance: [];
  chatAboutMemory: [payload: { memory: RequestedMemoryRef; targetScope: ScopeTarget }];
}>();

type MemoryTab = "episodic" | "semantic";
type ScopeTarget = "character" | "agent";

const activeTab = ref<MemoryTab>("episodic");
const scopeTarget = ref<ScopeTarget>("character");
const conversations = ref<MemoryConversationItem[]>([]);
const selectedConversation = ref("current");
const searchDraft = ref("");
const committedQuery = ref("");
const activeMonth = ref("");
const activeMood = ref("");

const coverage = ref<MemoryCoverage | null>(null);
const cards = ref<MemoryCardSummary[]>([]);
const cardsLoading = ref(false);
const cardsLoadingMore = ref(false);
const cardsError = ref("");
const cardsRestartNeeded = ref(false);
const cardsUnavailable = ref(false);
const nextCursor = ref<string | null>(null);
const pageComplete = ref(true);

// Selected episodic card & right-pane detail
const selectedCardId = ref("");
const mobileDetailOpen = ref(false);
const detailCache = reactive<Record<string, MemoryCardDetail>>({});
const detailLoading = reactive<Record<string, boolean>>({});
const detailError = reactive<Record<string, string>>({});

// Dialogue sources per episodic card
const dialogueCache = reactive<Record<string, MemoryDialogueEntry[]>>({});
const dialogueOpen = reactive<Record<string, boolean>>({});
const dialogueLoading = reactive<Record<string, boolean>>({});
const dialogueError = reactive<Record<string, string>>({});
const dialogueCursor = reactive<Record<string, string | null>>({});
const dialogueComplete = reactive<Record<string, boolean>>({});

// Semantic card extras (expanded facts + linked episodic cards)
const semanticFactsExpanded = reactive<Record<string, boolean>>({});
const linkedCardsCache = reactive<Record<string, MemoryCardSummary[]>>({});
const linkedOpen = reactive<Record<string, boolean>>({});
const linkedLoading = reactive<Record<string, boolean>>({});
const linkedError = reactive<Record<string, string>>({});

let convController: AbortController | null = null;
let listController: AbortController | null = null;
const detailControllers = new Map<string, AbortController>();
let sourcesController: AbortController | null = null;
let searchTimer: ReturnType<typeof setTimeout> | undefined;
let scopeVersion = 0;

const hasWorkingScope = computed(() => !props.demo && Boolean(props.activeAgentId));
const requestAgentId = computed(() =>
  scopeTarget.value === "agent" && props.activeAgentId ? props.activeAgentId : "",
);

const pageTitle = computed(() =>
  scopeTarget.value === "agent"
    ? `${props.activeAgentName || "工作助手"}的回忆录`
    : `${props.characterName || "她"}的记忆`,
);

const currentConversationLabel = computed(() => {
  const found = conversations.value.find((item) => item.conversation === selectedConversation.value);
  if (found?.display_name) return found.display_name;
  return scopeTarget.value === "agent" ? props.activeAgentName || "当前工作会话" : "主人私聊";
});

const coverageSubtitle = computed(() => {
  const cov = formatCoverageLabel(coverage.value);
  if (cov) return `${currentConversationLabel.value} · ${cov}`;
  return `${currentConversationLabel.value} · 窗边时光手账`;
});

const monthWindows = computed<MemoryMonthWindow[]>(() => buildMonthWindows(coverage.value, 8));
const moodOptions = computed(() => collectMoodOptions(cards.value, detailCache));
const filteredCards = computed(() => {
  if (!activeMood.value) return cards.value;
  return cards.value.filter((card) =>
    cardMatchesMood(card, detailCache[card.memory_id], activeMood.value),
  );
});
const dayGroups = computed(() => groupCardsByDay(filteredCards.value));

const activeCardSummary = computed<MemoryCardSummary | null>(() => {
  const pool = filteredCards.value;
  if (!pool.length) return null;
  return pool.find((card) => card.memory_id === selectedCardId.value) ?? dayGroups.value[0]?.cards[0] ?? pool[0] ?? null;
});

const activeDetail = computed<MemoryCardDetail | null>(() => {
  const id = activeCardSummary.value?.memory_id;
  if (!id) return null;
  return detailCache[id] ?? null;
});

const activeMoodBadges = computed(() => {
  if (!activeCardSummary.value) return [];
  return getCardMoodBadges(activeCardSummary.value, activeDetail.value);
});

function currentSnapshotKey() {
  return buildMemorySnapshotKey({
    scopeTarget: scopeTarget.value,
    agentId: requestAgentId.value,
    conversation: selectedConversation.value,
    tab: activeTab.value,
    month: activeMonth.value,
    query: committedQuery.value,
  });
}

function saveSnapshot() {
  if (props.demo || !props.memoryApi) return;
  const details: Record<string, MemoryCardDetail> = {};
  for (const card of cards.value) {
    if (detailCache[card.memory_id]) details[card.memory_id] = detailCache[card.memory_id];
  }
  setMemorySnapshot(currentSnapshotKey(), {
    conversations: [...conversations.value],
    coverage: coverage.value ? { ...coverage.value } : null,
    cards: [...cards.value],
    nextCursor: nextCursor.value,
    pageComplete: pageComplete.value,
    selectedCardId: selectedCardId.value,
    details,
  });
}

function hydrateFromSnapshot(): boolean {
  if (props.demo || !props.memoryApi) return false;
  const snap = getMemorySnapshot(currentSnapshotKey());
  if (!snap) return false;
  if (snap.conversations.length) conversations.value = [...snap.conversations];
  coverage.value = snap.coverage ? { ...snap.coverage } : null;
  cards.value = [...snap.cards];
  nextCursor.value = snap.nextCursor;
  pageComplete.value = snap.pageComplete;
  selectedCardId.value = snap.selectedCardId;
  for (const [id, detail] of Object.entries(snap.details)) {
    detailCache[id] = detail;
  }
  return true;
}

function clearRecord(obj: Record<string, any>) {
  for (const key of Object.keys(obj)) delete obj[key];
}

function abortAll() {
  convController?.abort();
  listController?.abort();
  for (const controller of detailControllers.values()) controller.abort();
  detailControllers.clear();
  sourcesController?.abort();
  convController = null;
  listController = null;
  sourcesController = null;
  clearTimeout(searchTimer);
}

function resetCaches() {
  clearRecord(detailCache);
  clearRecord(detailLoading);
  clearRecord(detailError);
  clearRecord(dialogueCache);
  clearRecord(dialogueOpen);
  clearRecord(dialogueLoading);
  clearRecord(dialogueError);
  clearRecord(dialogueCursor);
  clearRecord(dialogueComplete);
  clearRecord(semanticFactsExpanded);
  clearRecord(linkedCardsCache);
  clearRecord(linkedOpen);
  clearRecord(linkedLoading);
  clearRecord(linkedError);
}

async function loadConversations() {
  scopeVersion += 1;
  const version = scopeVersion;
  abortAll();
  resetCaches();
  conversations.value = [];
  selectedConversation.value = "current";
  cards.value = [];
  cardsLoading.value = false;
  cardsLoadingMore.value = false;
  cardsRestartNeeded.value = false;
  cardsError.value = "";
  nextCursor.value = null;
  pageComplete.value = true;
  selectedCardId.value = "";
  mobileDetailOpen.value = false;
  activeMonth.value = "";
  coverage.value = null;
  cardsUnavailable.value = false;

  if (props.demo) {
    conversations.value = [...DEMO_MEMORY_CONVERSATIONS];
    selectedConversation.value = "current";
    await loadCards({ reset: true });
    return;
  }

  if (!props.memoryApi) {
    clearMemorySnapshots();
    conversations.value = [];
    cards.value = [];
    cardsUnavailable.value = true;
    return;
  }

  const hydrated = hydrateFromSnapshot();
  convController = new AbortController();
  const signal = convController.signal;
  cardsError.value = "";

  // Fire conversations directory and default "current" cards in parallel
  // instead of blocking first paint behind a serial round-trip waterfall.
  const cardsTask = loadCards({ reset: true, silent: hydrated });
  try {
    const data = await props.memoryApi.conversations(requestAgentId.value, signal);
    if (version !== scopeVersion || signal.aborted) return;
    if (data?.status === "unavailable") {
      listController?.abort();
      conversations.value = [];
      cards.value = [];
      cardsUnavailable.value = true;
      cardsLoading.value = false;
      return;
    }
    const rawItems = Array.isArray(data?.items) ? data.items : [];
    const items: MemoryConversationItem[] = rawItems
      .filter((item: any) => item && typeof item.conversation === "string")
      .map((item: any) => ({
        conversation: String(item.conversation),
        display_name: String(item.display_name || item.conversation),
        current: Boolean(item.current),
      }));
    conversations.value = items.length
      ? items
      : [
          {
            conversation: "current",
            display_name: scopeTarget.value === "agent" ? props.activeAgentName || "当前工作会话" : "主人私聊",
            current: true,
          },
        ];
    const currentItem = conversations.value.find((item) => item.current) ?? conversations.value[0];
    if (currentItem.conversation !== selectedConversation.value) {
      selectedConversation.value = currentItem.conversation;
      await loadCards({ reset: true });
    } else {
      await cardsTask;
      saveSnapshot();
    }
  } catch (error) {
    if (version !== scopeVersion || (error as { name?: string })?.name === "AbortError") return;
    await cardsTask;
    if (!cards.value.length && !cardsUnavailable.value) {
      cardsLoading.value = false;
      cardsError.value = "暂时未能读取可读记忆范围，请稍后再试。";
    }
  }
}

async function loadCards(options: { reset: boolean; keepSelectionId?: string; silent?: boolean }) {
  const version = scopeVersion;
  listController?.abort();
  const controller = new AbortController();
  listController = controller;

  if (options.reset) {
    if (!options.silent) cardsLoading.value = true;
    cardsError.value = "";
    cardsRestartNeeded.value = false;
    cardsUnavailable.value = false;
    if (!options.silent) {
      nextCursor.value = null;
      pageComplete.value = true;
    }
  } else {
    cardsLoadingMore.value = true;
    cardsError.value = "";
  }

  if (props.demo) {
    const source = activeTab.value === "semantic" ? DEMO_SEMANTIC_CARDS : DEMO_EPISODIC_CARDS;
    const query = committedQuery.value.trim().toLowerCase();
    const monthKey = activeMonth.value;
    const filtered = source.filter((card) => {
      if (activeTab.value === "episodic" && monthKey) {
        const endDate = card.period_end_at.slice(0, 7);
        const startDate = card.period_start_at.slice(0, 7);
        if (endDate !== monthKey && startDate !== monthKey) return false;
      }
      if (!query) return true;
      return (
        card.title.toLowerCase().includes(query) ||
        card.hint.toLowerCase().includes(query) ||
        card.topics.some((t) => t.toLowerCase().includes(query))
      );
    });
    coverage.value = DEMO_MEMORY_COVERAGE;
    cards.value = filtered;
    pageComplete.value = true;
    nextCursor.value = null;
    cardsLoading.value = false;
    cardsLoadingMore.value = false;
    if (activeTab.value === "episodic") {
      const targetId =
        (options.keepSelectionId && filtered.some((c) => c.memory_id === options.keepSelectionId)
          ? options.keepSelectionId
          : "") ||
        (filtered.some((c) => c.memory_id === selectedCardId.value) ? selectedCardId.value : "") ||
        groupCardsByDay(filtered)[0]?.cards[0]?.memory_id ||
        "";
      selectedCardId.value = targetId;
      if (targetId) void loadDetail(targetId);
    } else {
      for (const item of filtered) void loadDetail(item.memory_id);
    }
    return;
  }

  if (!props.memoryApi) {
    cardsLoading.value = false;
    cardsLoadingMore.value = false;
    cardsUnavailable.value = true;
    return;
  }

  const queryParams: Record<string, string | number | boolean> = {
    conversation: selectedConversation.value,
    node_type: activeTab.value,
    page_size: activeTab.value === "semantic" ? 24 : 30,
  };
  if (!options.reset && nextCursor.value) {
    queryParams.cursor = nextCursor.value;
  } else {
    if (committedQuery.value.trim()) {
      queryParams.q = committedQuery.value.trim();
    }
    if (activeTab.value === "episodic" && activeMonth.value) {
      const win = monthBounds(activeMonth.value);
      if (win) {
        queryParams.date_from = win.dateFrom;
        queryParams.date_to = win.dateTo;
      }
    }
  }

  try {
    const data = await props.memoryApi.cards(requestAgentId.value, queryParams, controller.signal);
    if (version !== scopeVersion || controller.signal.aborted) return;
    if (data?.status === "restart_required") {
      cardsRestartNeeded.value = true;
      nextCursor.value = null;
      return;
    }
    if (data?.status === "unavailable") {
      cards.value = [];
      cardsUnavailable.value = true;
      return;
    }
    if (data?.coverage && typeof data.coverage === "object") {
      coverage.value = {
        earliest_date: typeof data.coverage.earliest_date === "string" ? data.coverage.earliest_date : null,
        latest_date: typeof data.coverage.latest_date === "string" ? data.coverage.latest_date : null,
        total_cards: typeof data.coverage.total_cards === "number" ? data.coverage.total_cards : null,
      };
    }
    const incoming: MemoryCardSummary[] = Array.isArray(data?.cards)
      ? data.cards
          .filter((item: any) => item && typeof item === "object" && item.memory_id)
          .map((item: any) => {
            const summary = normalizeCardSummary(item);
            if (item.detail && typeof item.detail === "object") {
              detailCache[summary.memory_id] = normalizeCardDetail(item.detail);
            }
            return summary;
          })
      : [];
    if (data?.initial_detail && typeof data.initial_detail === "object" && data.initial_detail.memory_id) {
      const normalized = normalizeCardDetail(data.initial_detail);
      detailCache[normalized.memory_id] = normalized;
    }

    if (options.reset) {
      cards.value = incoming;
    } else {
      const seen = new Set(cards.value.map((c) => c.memory_id));
      cards.value = [...cards.value, ...incoming.filter((c) => !seen.has(c.memory_id))];
    }
    pageComplete.value = data?.page_complete !== false;
    nextCursor.value = typeof data?.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;

    if (activeTab.value === "episodic") {
      const targetId =
        (options.keepSelectionId && cards.value.some((c) => c.memory_id === options.keepSelectionId)
          ? options.keepSelectionId
          : "") ||
        (cards.value.some((c) => c.memory_id === selectedCardId.value) ? selectedCardId.value : "") ||
        groupCardsByDay(cards.value)[0]?.cards[0]?.memory_id ||
        "";
      selectedCardId.value = targetId;
      if (targetId && !detailCache[targetId]) void loadDetail(targetId);
    } else {
      void hydrateSemanticDetails(incoming.map((item) => item.memory_id), version);
    }
    saveSnapshot();
  } catch (error) {
    if (version !== scopeVersion || (error as { name?: string })?.name === "AbortError") return;
    if (!options.silent || !cards.value.length) {
      cardsError.value = "翻阅记忆时出了点小状况，请稍后重试。";
    }
  } finally {
    if (listController === controller) {
      cardsLoading.value = false;
      cardsLoadingMore.value = false;
    }
  }
}

async function hydrateSemanticDetails(ids: string[], version: number) {
  const queue = ids.filter((id) => !detailCache[id] && !detailLoading[id]).slice(0, 12);
  if (!queue.length) return;
  const concurrency = Math.min(4, queue.length);
  let cursor = 0;
  async function worker() {
    while (cursor < queue.length) {
      if (version !== scopeVersion || activeTab.value !== "semantic") return;
      const id = queue[cursor];
      cursor += 1;
      await loadDetail(id);
    }
  }
  await Promise.all(Array.from({ length: concurrency }, () => worker()));
  if (version === scopeVersion) saveSnapshot();
}

async function loadDetail(memoryId: string) {
  if (!memoryId) return;
  if (detailCache[memoryId]) return;
  if (props.demo) {
    const found = DEMO_MEMORY_DETAILS[memoryId];
    if (found) detailCache[memoryId] = found;
    return;
  }
  if (!props.memoryApi || detailControllers.has(memoryId)) return;

  const version = scopeVersion;
  const controller = new AbortController();
  detailControllers.set(memoryId, controller);

  detailLoading[memoryId] = true;
  detailError[memoryId] = "";
  try {
    const data = await props.memoryApi.card(
      requestAgentId.value,
      {
        conversation: selectedConversation.value,
        memory_id: memoryId,
      },
      controller.signal,
    );
    if (version !== scopeVersion || controller.signal.aborted) return;
    if (data?.card && typeof data.card === "object") {
      detailCache[memoryId] = normalizeCardDetail(data.card);
      saveSnapshot();
    } else {
      detailError[memoryId] = "这段记忆的详细内容暂时无法读取。";
    }
  } catch (error) {
    if (version !== scopeVersion || (error as { name?: string })?.name === "AbortError") return;
    detailError[memoryId] = "读取这段记忆时遇到一点问题，可以点击重试。";
  } finally {
    if (detailControllers.get(memoryId) === controller) {
      detailControllers.delete(memoryId);
      detailLoading[memoryId] = false;
    }
  }
}

async function toggleDialogue(memoryId: string) {
  if (!memoryId) return;
  if (dialogueOpen[memoryId]) {
    dialogueOpen[memoryId] = false;
    return;
  }
  dialogueOpen[memoryId] = true;
  if (dialogueCache[memoryId]) return;
  await loadMoreDialogue(memoryId, true);
}

async function loadMoreDialogue(memoryId: string, initial = false) {
  if (!memoryId) return;
  if (props.demo) {
    dialogueCache[memoryId] = DEMO_MEMORY_DIALOGUE[memoryId] ?? [
      {
        source_id: `${memoryId}-fallback`,
        role: "assistant",
        speaker: props.characterName || "她",
        time_label: activeDetail.value?.period_start_at || "",
        timestamp: null,
        text: "这一段记忆在预览示例里暂未附带更多逐句原话，接入真实后端后会按需展开。",
      },
    ];
    dialogueComplete[memoryId] = true;
    dialogueCursor[memoryId] = null;
    return;
  }
  if (!props.memoryApi) return;

  const version = scopeVersion;
  sourcesController?.abort();
  const controller = new AbortController();
  sourcesController = controller;

  dialogueLoading[memoryId] = true;
  dialogueError[memoryId] = "";
  const params: Record<string, string | number | boolean> = {
    conversation: selectedConversation.value,
    memory_id: memoryId,
    page_size: 24,
  };
  if (!initial && dialogueCursor[memoryId]) {
    params.cursor = dialogueCursor[memoryId]!;
  }

  try {
    const data = await props.memoryApi.sources(requestAgentId.value, params, controller.signal);
    if (version !== scopeVersion || controller.signal.aborted) return;
    const rawItems = Array.isArray(data?.items) ? data.items : [];
    const parsed: MemoryDialogueEntry[] = rawItems
      .filter((item: any) => item && typeof item.text === "string" && item.text.trim())
      .map((item: any) => ({
        source_id: String(item.source_id || ""),
        role: String(item.role || "assistant"),
        speaker: String(item.speaker || (item.role === "user" ? "我" : props.characterName || "她")),
        time_label: String(item.time_label || ""),
        timestamp: typeof item.timestamp === "number" ? item.timestamp : null,
        text: String(item.text).trim(),
      }));
    const existing = initial ? [] : dialogueCache[memoryId] ?? [];
    const seen = new Set(existing.map((item) => item.source_id));
    dialogueCache[memoryId] = [...existing, ...parsed.filter((item) => !item.source_id || !seen.has(item.source_id))];
    dialogueComplete[memoryId] = data?.page_complete !== false;
    dialogueCursor[memoryId] = typeof data?.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
  } catch (error) {
    if (version !== scopeVersion || (error as { name?: string })?.name === "AbortError") return;
    dialogueError[memoryId] = "未能翻出当时的对话原话，请稍后重试。";
  } finally {
    if (sourcesController === controller) {
      dialogueLoading[memoryId] = false;
    }
  }
}

async function toggleLinkedCards(memoryId: string) {
  if (!memoryId) return;
  if (linkedOpen[memoryId]) {
    linkedOpen[memoryId] = false;
    return;
  }
  linkedOpen[memoryId] = true;
  if (linkedCardsCache[memoryId]) return;

  if (props.demo) {
    linkedCardsCache[memoryId] = DEMO_MEMORY_LINKED_CARDS[memoryId] ?? [];
    return;
  }
  if (!props.memoryApi) return;

  const version = scopeVersion;
  linkedLoading[memoryId] = true;
  linkedError[memoryId] = "";
  try {
    const data = await props.memoryApi.sources(requestAgentId.value, {
      conversation: selectedConversation.value,
      memory_id: memoryId,
      page_size: 20,
    });
    if (version !== scopeVersion) return;
    const raw = Array.isArray(data?.cards) ? data.cards : [];
    linkedCardsCache[memoryId] = raw
      .filter((item: any) => item && typeof item === "object" && item.memory_id)
      .map((item: any) => normalizeCardSummary(item));
  } catch {
    if (version !== scopeVersion) return;
    linkedError[memoryId] = "暂时未能追溯关联的时光手账。";
  } finally {
    if (version === scopeVersion) linkedLoading[memoryId] = false;
  }
}

function selectCard(memoryId: string) {
  selectedCardId.value = memoryId;
  mobileDetailOpen.value = true;
  saveSnapshot();
  void loadDetail(memoryId);
}

async function jumpToEpisodicCard(card: MemoryCardSummary) {
  const version = scopeVersion;
  activeTab.value = "episodic";
  activeMonth.value = "";
  committedQuery.value = "";
  searchDraft.value = "";
  selectedCardId.value = card.memory_id;
  mobileDetailOpen.value = true;
  const loading = loadCards({ reset: true, keepSelectionId: card.memory_id });
  const controller = listController;
  await loading;
  if (version !== scopeVersion || listController !== controller || !mobileDetailOpen.value) return;
  if (!cards.value.some((c) => c.memory_id === card.memory_id)) {
    cards.value = [card, ...cards.value];
  }
  selectedCardId.value = card.memory_id;
  void loadDetail(card.memory_id);
}

function switchTab(tab: MemoryTab) {
  if (activeTab.value === tab) return;
  activeTab.value = tab;
  activeMood.value = "";
  mobileDetailOpen.value = false;
  const hydrated = hydrateFromSnapshot();
  void loadCards({ reset: true, silent: hydrated });
}

function switchScope(target: ScopeTarget) {
  if (scopeTarget.value === target) return;
  scopeTarget.value = target;
  void loadConversations();
}

function switchConversation(selector: string) {
  if (selectedConversation.value === selector) return;
  scopeVersion += 1;
  abortAll();
  selectedConversation.value = selector;
  activeMonth.value = "";
  activeMood.value = "";
  coverage.value = null;
  cards.value = [];
  cardsLoadingMore.value = false;
  resetCaches();
  selectedCardId.value = "";
  mobileDetailOpen.value = false;
  const hydrated = hydrateFromSnapshot();
  void loadCards({ reset: true, silent: hydrated });
}

function selectMonth(monthKey: string) {
  if (monthKey && !monthBounds(monthKey)) return;
  if (activeMonth.value === monthKey) return;
  activeMonth.value = monthKey;
  activeMood.value = "";
  selectedCardId.value = "";
  void loadCards({ reset: true });
}

function toggleMood(label: string) {
  activeMood.value = activeMood.value === label ? "" : label;
  const first = filteredCards.value[0];
  if (first && !filteredCards.value.some((c) => c.memory_id === selectedCardId.value)) {
    selectedCardId.value = first.memory_id;
    if (activeTab.value === "episodic" && !detailCache[first.memory_id]) {
      void loadDetail(first.memory_id);
    }
  }
}

function chatAboutCard(card: MemoryCardSummary, detail?: MemoryCardDetail | null) {
  const memory: RequestedMemoryRef = {
    memory_id: card.memory_id,
    conversation: selectedConversation.value || "current",
    title: (detail?.title || card.title || "").trim(),
    period_label: (detail?.period_label || card.period_start_at || formatTimeSpan(card) || "").trim(),
    node_type: card.node_type,
  };
  emit("chatAboutMemory", { memory, targetScope: scopeTarget.value });
}

function applySearchImmediate() {
  clearTimeout(searchTimer);
  const next = searchDraft.value.trim();
  if (next === committedQuery.value) return;
  committedQuery.value = next;
  selectedCardId.value = "";
  void loadCards({ reset: true });
}

function clearSearch() {
  searchDraft.value = "";
  applySearchImmediate();
}

function clearFilters() {
  clearTimeout(searchTimer);
  activeMonth.value = "";
  activeMood.value = "";
  searchDraft.value = "";
  committedQuery.value = "";
  selectedCardId.value = "";
  void loadCards({ reset: true });
}

watch(searchDraft, (value) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    const trimmed = value.trim();
    if (trimmed !== committedQuery.value) {
      committedQuery.value = trimmed;
      selectedCardId.value = "";
      void loadCards({ reset: true });
    }
  }, 360);
});

watch(
  () => [props.demo, props.memoryApi, props.activeAgentId] as const,
  () => {
    if (!hasWorkingScope.value && scopeTarget.value === "agent") {
      scopeTarget.value = "character";
    }
    void loadConversations();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  scopeVersion += 1;
  abortAll();
});
</script>

<template>
  <section
    class="her-memory"
    :class="{ 'is-mobile-detail': mobileDetailOpen && activeTab === 'episodic' }"
    aria-label="她的记忆"
  >
    <div class="her-memory__scrim" aria-hidden="true"></div>

    <header class="hm-topbar">
      <div class="hm-brand">
        <div class="hm-brand-row">
          <h1 class="hm-title">{{ pageTitle }}</h1>
          <span v-if="demo" class="hm-demo-pill">预览示例</span>
        </div>
        <p class="hm-subtitle">{{ coverageSubtitle }}</p>
      </div>

      <div class="hm-tabs" role="tablist" aria-label="记忆浏览模式">
        <button
          type="button"
          role="tab"
          class="hm-tab"
          :class="{ active: activeTab === 'episodic' }"
          :aria-selected="activeTab === 'episodic'"
          @click="switchTab('episodic')"
        >
          <Icon name="book" :size="14" />
          <span>时光手账</span>
        </button>
        <button
          type="button"
          role="tab"
          class="hm-tab"
          :class="{ active: activeTab === 'semantic' }"
          :aria-selected="activeTab === 'semantic'"
          @click="switchTab('semantic')"
        >
          <Icon name="sparkles" :size="14" />
          <span>一直记得</span>
        </button>
      </div>

      <div class="hm-controls">
        <div v-if="hasWorkingScope" class="hm-scope-switch" role="group" aria-label="记忆视角">
          <button
            type="button"
            class="hm-scope-chip"
            :class="{ active: scopeTarget === 'character' }"
            @click="switchScope('character')"
          >{{ characterName || '她' }}</button>
          <button
            type="button"
            class="hm-scope-chip"
            :class="{ active: scopeTarget === 'agent' }"
            @click="switchScope('agent')"
          >{{ activeAgentName || '当前助手' }}</button>
        </div>

        <label class="hm-search" aria-label="检索回忆关键词">
          <Icon name="search" :size="14" class="hm-search-icon" />
          <input
            v-model="searchDraft"
            type="search"
            class="hm-search-input"
            placeholder="翻找关键词…"
            @keydown.enter.prevent="applySearchImmediate"
          />
          <button
            v-if="searchDraft"
            type="button"
            class="hm-search-clear"
            aria-label="清空搜索"
            @click="clearSearch"
          >
            <Icon name="close" :size="12" />
          </button>
        </label>

        <div
          v-if="conversations.length > 1"
          class="hm-conv-pills"
          role="group"
          aria-label="记忆来源"
        >
          <button
            v-for="item in conversations"
            :key="item.conversation"
            type="button"
            class="hm-conv-pill"
            :class="{ active: item.conversation === selectedConversation }"
            @click="switchConversation(item.conversation)"
          >{{ item.display_name }}</button>
        </div>

        <button
          type="button"
          class="hm-icon-action"
          title="书桌外观与壁纸"
          aria-label="书桌外观与壁纸"
          @click="emit('openAppearance')"
        >
          <Icon name="appearance" :size="16" />
        </button>
      </div>
    </header>

    <div v-if="cardsRestartNeeded" class="hm-banner" role="status">
      <span>手账目录刚刚完成了新一次整理，刷新即可同步最新页码。</span>
      <button type="button" class="hm-ghost-btn" @click="loadCards({ reset: true })">重新翻阅</button>
    </div>

    <!-- Mode 1: 时光手账 (Episodic split-pane journal) -->
    <div v-if="activeTab === 'episodic'" class="hm-journal">
      <aside class="hm-rail-col" aria-label="时光书签列表">
        <div v-if="!demo || monthWindows.length > 1" class="hm-months" role="group" aria-label="按月筛选">
          <input
            v-if="!demo"
            type="month"
            class="hm-month-pill"
            aria-label="选择记忆月份"
            :value="activeMonth"
            @change="selectMonth(($event.target as HTMLInputElement).value)"
          />
          <button
            type="button"
            class="hm-month-pill"
            :class="{ active: !activeMonth }"
            @click="selectMonth('')"
          >全部近况</button>
          <button
            v-for="win in monthWindows"
            :key="win.key"
            type="button"
            class="hm-month-pill"
            :class="{ active: activeMonth === win.key }"
            :title="win.label"
            @click="selectMonth(win.key)"
          >{{ win.shortLabel }}</button>
        </div>

        <div v-if="moodOptions.length" class="hm-mood-filter" role="group" aria-label="按记忆情绪筛选">
          <button
            type="button"
            class="hm-mood-chip"
            :class="{ active: !activeMood }"
            @click="toggleMood('')"
          >全部情绪</button>
          <button
            v-for="opt in moodOptions"
            :key="opt.label"
            type="button"
            class="hm-mood-chip"
            :class="[`tone-${opt.tone}`, { active: activeMood === opt.label }]"
            @click="toggleMood(opt.label)"
          >
            <span class="hm-mood-dot" aria-hidden="true"></span>
            <span>{{ opt.label }}</span>
            <span class="hm-mood-count">{{ opt.count }}</span>
          </button>
        </div>

        <div class="hm-rail-scroll">
          <div v-if="cardsLoading && !cards.length" class="hm-state-card">
            <p class="hm-state-title">正在轻翻手账…</p>
            <p class="hm-state-note">正在从记忆里拾起这一段时光</p>
          </div>
          <div v-else-if="cardsError && !cards.length" class="hm-state-card">
            <p class="hm-state-title">{{ cardsError }}</p>
            <button type="button" class="hm-ghost-btn" @click="loadCards({ reset: true })">再试一次</button>
          </div>
          <div v-else-if="cardsUnavailable" class="hm-state-card">
            <p class="hm-state-title">手账本暂未连通</p>
            <p class="hm-state-note">连上正在运行的书桌后端后，这里会缓缓摊开她记住的片段。</p>
            <button type="button" class="hm-ghost-btn" @click="emit('backToChat')">回到对话</button>
          </div>
          <div v-else-if="!cards.length" class="hm-state-card">
            <p class="hm-state-title">
              {{ committedQuery ? `没有翻到关于「${committedQuery}」的片段` : '这一页还留着白' }}
            </p>
            <p class="hm-state-note">
              {{
                committedQuery
                  ? '换个关键词试试，或清空筛选回到全部时光。'
                  : '刚聊过的事还在手边，整理后会轻轻落进这本手账里。'
              }}
            </p>
            <button v-if="committedQuery || activeMonth" type="button" class="hm-ghost-btn" @click="clearFilters">
              清除筛选
            </button>
          </div>
          <div v-else-if="!filteredCards.length" class="hm-state-card">
            <p class="hm-state-title">这一页里暂时没有带着「{{ activeMood }}」的片段</p>
            <p class="hm-state-note">切换别的记忆情绪，或先回到全部手账看看。</p>
            <button type="button" class="hm-ghost-btn" @click="toggleMood('')">显示全部情绪</button>
          </div>

          <template v-else>
            <section v-for="group in dayGroups" :key="group.dateKey" class="hm-day-group">
              <div class="hm-day-head">
                <span class="hm-day-num">{{ group.dayNumber }}</span>
                <span class="hm-day-meta">
                  <span class="hm-day-month">{{ group.monthLabel }}</span>
                  <span v-if="group.weekdayLabel" class="hm-day-week">{{ group.weekdayLabel }}</span>
                </span>
              </div>

              <div class="hm-day-cards">
                <button
                  v-for="card in group.cards"
                  :key="card.memory_id"
                  type="button"
                  class="hm-bookmark"
                  :class="{
                    selected: card.memory_id === activeCardSummary?.memory_id,
                    featured: isHighlightImportance(card.importance),
                  }"
                  @click="selectCard(card.memory_id)"
                >
                  <div class="hm-bookmark-top">
                    <span class="hm-bookmark-time">{{ formatTimeSpan(card) }}</span>
                    <span
                      v-if="isHighlightImportance(card.importance)"
                      class="hm-star-dot"
                      title="尤为难忘的一段记忆"
                    >
                      <Icon name="sparkles" :size="11" />
                    </span>
                  </div>
                  <div class="hm-bookmark-title">{{ card.title }}</div>
                  <p v-if="extractCardLead(card)" class="hm-bookmark-lead">{{ extractCardLead(card) }}</p>
                  <div v-if="card.topics.length" class="hm-tag-row">
                    <span v-for="topic in card.topics.slice(0, 3)" :key="topic" class="hm-tag">{{ topic }}</span>
                  </div>
                </button>
              </div>
            </section>

            <div v-if="!pageComplete && nextCursor" class="hm-more-row">
              <button
                type="button"
                class="hm-ghost-btn"
                :disabled="cardsLoadingMore"
                @click="loadCards({ reset: false })"
              >
                {{ cardsLoadingMore ? '正在翻页…' : '翻到更早的回忆' }}
              </button>
            </div>
          </template>
        </div>
      </aside>

      <article class="hm-sheet-col" aria-label="摊开的回忆页面">
        <div v-if="!activeCardSummary" class="hm-sheet hm-sheet-empty">
          <div class="hm-sheet-empty-inner">
            <Icon name="book" :size="28" class="hm-sheet-empty-icon" />
            <p class="hm-sheet-empty-title">在左侧挑一张书签，摊开那一页时光</p>
            <p class="hm-sheet-empty-note">每一段整理好的回忆，都替你安安静静收在这里。</p>
          </div>
        </div>

        <div v-else class="hm-sheet">
          <div class="hm-sheet-mobile-bar">
            <button type="button" class="hm-ghost-btn" @click="mobileDetailOpen = false">
              ← 返回手账目录
            </button>
          </div>

          <div class="hm-sheet-head">
            <div class="hm-sheet-meta">
              <span class="hm-sheet-date">
                {{ activeDetail?.period_label || activeCardSummary.period_start_at || formatTimeSpan(activeCardSummary) }}
              </span>
              <span v-if="activeCardSummary.source_turn_count" class="hm-sheet-turns">
                · 约 {{ activeCardSummary.source_turn_count }} 轮交流
              </span>
            </div>

            <div class="hm-sheet-head-right">
              <div v-if="activeMoodBadges.length" class="hm-moods" aria-label="记忆情绪余温">
                <span
                  v-for="badge in activeMoodBadges"
                  :key="badge.key"
                  class="hm-mood"
                  :class="`tone-${badge.tone}`"
                >{{ badge.label }}</span>
              </div>
              <button
                type="button"
                class="hm-recall-btn"
                title="把这段回忆作为书签带入对话（随下一条消息自然想起，不会自动发送）"
                @click="chatAboutCard(activeCardSummary, activeDetail)"
              >
                <Icon name="chat" :size="13" />
                <span>聊起这段</span>
              </button>
            </div>
          </div>

          <h2 class="hm-sheet-title">{{ activeDetail?.title || activeCardSummary.title }}</h2>
          <div class="hm-sheet-rule" aria-hidden="true"></div>

          <div v-if="detailLoading[activeCardSummary.memory_id] && !activeDetail" class="hm-detail-loading">
            正在展开这一页手账…
          </div>
          <div v-else-if="detailError[activeCardSummary.memory_id] && !activeDetail" class="hm-detail-error">
            <p>{{ detailError[activeCardSummary.memory_id] }}</p>
            <button type="button" class="hm-ghost-btn" @click="loadDetail(activeCardSummary.memory_id)">重新读取</button>
          </div>
          <template v-else-if="activeDetail">
            <p v-if="activeDetail.summary" class="hm-sheet-summary">{{ activeDetail.summary }}</p>

            <section v-if="activeDetail.key_events.length" class="hm-section">
              <h3 class="hm-section-label">那段时光记下的事</h3>
              <ul class="hm-event-list">
                <li v-for="(ev, idx) in activeDetail.key_events" :key="idx">{{ ev }}</li>
              </ul>
            </section>

            <section v-if="activeDetail.core_facts.length" class="hm-section">
              <h3 class="hm-section-label">留下的记忆便签</h3>
              <div class="hm-fact-notes">
                <p v-for="(fact, idx) in activeDetail.core_facts" :key="idx" class="hm-fact-note">{{ fact }}</p>
              </div>
            </section>

            <div v-if="activeDetail.topics.length || activeDetail.entities.length" class="hm-sheet-tags">
              <span v-for="t in [...activeDetail.topics, ...activeDetail.entities].slice(0, 8)" :key="t" class="hm-tag">
                # {{ t }}
              </span>
            </div>

            <section v-if="activeDetail.has_sources" class="hm-dialogue-box">
              <button
                type="button"
                class="hm-dialogue-toggle"
                :aria-expanded="Boolean(dialogueOpen[activeDetail.memory_id])"
                @click="toggleDialogue(activeDetail.memory_id)"
              >
                <Icon name="chat" :size="14" />
                <span>{{ dialogueOpen[activeDetail.memory_id] ? '合上当时的原话' : '翻看当时的几句原话' }}</span>
                <Icon
                  name="chevron"
                  :size="13"
                  class="hm-dialogue-chevron"
                  :class="{ open: dialogueOpen[activeDetail.memory_id] }"
                />
              </button>

              <div v-if="dialogueOpen[activeDetail.memory_id]" class="hm-dialogue-body">
                <div v-if="dialogueLoading[activeDetail.memory_id] && !(dialogueCache[activeDetail.memory_id]?.length)" class="hm-dialogue-state">
                  正在翻找当时的对话记录…
                </div>
                <div v-else-if="dialogueError[activeDetail.memory_id]" class="hm-dialogue-state">
                  <span>{{ dialogueError[activeDetail.memory_id] }}</span>
                  <button type="button" class="hm-ghost-btn" @click="loadMoreDialogue(activeDetail.memory_id, true)">重试</button>
                </div>
                <template v-else>
                  <div v-if="!(dialogueCache[activeDetail.memory_id]?.length)" class="hm-dialogue-state">
                    {{
                      dialogueComplete[activeDetail.memory_id] === false && dialogueCursor[activeDetail.memory_id]
                        ? '这一页主要是后台记录，可以继续向后翻看对话。'
                        : '这段记忆没有留存可展示的纯对话原话。'
                    }}
                  </div>
                  <div v-else class="hm-dialogue-list">
                    <div
                      v-for="(entry, idx) in dialogueCache[activeDetail.memory_id]"
                      :key="entry.source_id || idx"
                      class="hm-utterance"
                      :class="entry.role === 'user' ? 'is-user' : 'is-assistant'"
                    >
                      <div class="hm-utterance-meta">
                        <span class="hm-utterance-speaker">{{ entry.speaker }}</span>
                        <span v-if="entry.time_label" class="hm-utterance-time">{{ entry.time_label }}</span>
                      </div>
                      <p class="hm-utterance-text">{{ entry.text }}</p>
                    </div>
                  </div>
                  <div
                    v-if="dialogueComplete[activeDetail.memory_id] === false && dialogueCursor[activeDetail.memory_id]"
                    class="hm-dialogue-more"
                  >
                    <button
                      type="button"
                      class="hm-ghost-btn"
                      :disabled="dialogueLoading[activeDetail.memory_id]"
                      @click="loadMoreDialogue(activeDetail.memory_id, false)"
                    >
                      {{ dialogueLoading[activeDetail.memory_id] ? '继续翻找…' : '继续翻看后面的原话' }}
                    </button>
                  </div>
                </template>
              </div>
            </section>
          </template>
        </div>
      </article>
    </div>

    <!-- Mode 2: 一直记得 (Semantic long-term impressions gallery) -->
    <div v-else class="hm-semantic">
      <div class="hm-semantic-intro">
        <p>跨越很多天，依然稳稳记在心里的事与未完的小约定。</p>
        <div v-if="moodOptions.length" class="hm-mood-filter hm-mood-filter--inline" role="group" aria-label="按记忆情绪筛选">
          <button
            type="button"
            class="hm-mood-chip"
            :class="{ active: !activeMood }"
            @click="toggleMood('')"
          >全部情绪</button>
          <button
            v-for="opt in moodOptions"
            :key="opt.label"
            type="button"
            class="hm-mood-chip"
            :class="[`tone-${opt.tone}`, { active: activeMood === opt.label }]"
            @click="toggleMood(opt.label)"
          >
            <span class="hm-mood-dot" aria-hidden="true"></span>
            <span>{{ opt.label }}</span>
            <span class="hm-mood-count">{{ opt.count }}</span>
          </button>
        </div>
      </div>

      <div v-if="cardsLoading && !cards.length" class="hm-state-card hm-semantic-state">
        <p class="hm-state-title">正在整理长期印象…</p>
      </div>
      <div v-else-if="cardsError && !cards.length" class="hm-state-card hm-semantic-state">
        <p class="hm-state-title">{{ cardsError }}</p>
        <button type="button" class="hm-ghost-btn" @click="loadCards({ reset: true })">再试一次</button>
      </div>
      <div v-else-if="!cards.length" class="hm-state-card hm-semantic-state">
        <p class="hm-state-title">{{ committedQuery ? `没有找到包含「${committedQuery}」的长期印象` : '长期印象还在慢慢沉淀' }}</p>
        <p class="hm-state-note">相处久了，多段时光手账会自然凝结成她一直记在心里的长久印象。</p>
      </div>
      <div v-else-if="!filteredCards.length" class="hm-state-card hm-semantic-state">
        <p class="hm-state-title">暂时没有带着「{{ activeMood }}」的长期印象</p>
        <button type="button" class="hm-ghost-btn" @click="toggleMood('')">显示全部情绪</button>
      </div>

      <div v-else class="hm-semantic-grid">
        <article
          v-for="card in filteredCards"
          :key="card.memory_id"
          class="hm-sem-card"
          :class="{ featured: isHighlightImportance(card.importance) }"
        >
          <div class="hm-sem-head">
            <span class="hm-sem-span">{{ formatTimeSpan(card) }}</span>
            <div v-if="getCardMoodBadges(card, detailCache[card.memory_id]).length" class="hm-moods">
              <span
                v-for="badge in getCardMoodBadges(card, detailCache[card.memory_id])"
                :key="badge.key"
                class="hm-mood"
                :class="`tone-${badge.tone}`"
              >{{ badge.label }}</span>
            </div>
          </div>

          <h2 class="hm-sem-title">{{ detailCache[card.memory_id]?.title || card.title }}</h2>
          <p class="hm-sem-summary">
            {{ detailCache[card.memory_id]?.summary || card.hint || '正在轻读这段长期印象…' }}
          </p>

          <!-- Open loops ("还惦记着") -->
          <div v-if="detailCache[card.memory_id]?.open_loops?.length" class="hm-loops">
            <div class="hm-loops-label">
              <Icon name="sparkles" :size="12" />
              <span>还惦记着</span>
            </div>
            <ul class="hm-loops-list">
              <li v-for="(loop, idx) in detailCache[card.memory_id].open_loops" :key="idx">{{ loop }}</li>
            </ul>
          </div>

          <!-- Stable facts -->
          <div v-if="detailCache[card.memory_id]?.stable_facts?.length" class="hm-stable-facts">
            <h3 class="hm-section-label">一直记得的细节</h3>
            <ul class="hm-fact-list">
              <li
                v-for="(fact, idx) in (semanticFactsExpanded[card.memory_id]
                  ? detailCache[card.memory_id].stable_facts
                  : detailCache[card.memory_id].stable_facts.slice(0, 3))"
                :key="idx"
              >{{ fact }}</li>
            </ul>
            <button
              v-if="detailCache[card.memory_id].stable_facts.length > 3"
              type="button"
              class="hm-inline-link"
              @click="semanticFactsExpanded[card.memory_id] = !semanticFactsExpanded[card.memory_id]"
            >
              {{
                semanticFactsExpanded[card.memory_id]
                  ? '收起部分细节'
                  : `展开其余 ${detailCache[card.memory_id].stable_facts.length - 3} 条`
              }}
            </button>
          </div>

          <div
            v-if="(detailCache[card.memory_id]?.recurring_topics?.length || card.topics.length)"
            class="hm-tag-row"
          >
            <span
              v-for="topic in (detailCache[card.memory_id]?.recurring_topics?.length
                ? detailCache[card.memory_id].recurring_topics
                : card.topics).slice(0, 5)"
              :key="topic"
              class="hm-tag"
            >{{ topic }}</span>
          </div>

          <!-- Trace back to linked episodic cards & recall chat -->
          <div class="hm-sem-foot">
            <div class="hm-sem-foot-actions">
              <button
                v-if="card.has_sources"
                type="button"
                class="hm-inline-link"
                @click="toggleLinkedCards(card.memory_id)"
              >
                <Icon name="book" :size="13" />
                <span>{{ linkedOpen[card.memory_id] ? '收起相关手账' : '追溯这几段回忆' }}</span>
              </button>
              <button
                type="button"
                class="hm-recall-btn"
                title="把这段长期印象作为书签带入对话（随下一条消息自然想起，不会自动发送）"
                @click="chatAboutCard(card, detailCache[card.memory_id])"
              >
                <Icon name="chat" :size="13" />
                <span>聊起这段</span>
              </button>
            </div>

            <div v-if="linkedOpen[card.memory_id]" class="hm-linked-box">
              <p v-if="linkedLoading[card.memory_id]" class="hm-linked-note">正在寻找相关手账…</p>
              <p v-else-if="linkedError[card.memory_id]" class="hm-linked-note">{{ linkedError[card.memory_id] }}</p>
              <p v-else-if="!(linkedCardsCache[card.memory_id]?.length)" class="hm-linked-note">暂未找到可跳转的关联手账。</p>
              <div v-else class="hm-linked-list">
                <button
                  v-for="linked in linkedCardsCache[card.memory_id]"
                  :key="linked.memory_id"
                  type="button"
                  class="hm-linked-item"
                  @click="jumpToEpisodicCard(linked)"
                >
                  <span class="hm-linked-title">{{ linked.title }}</span>
                  <span class="hm-linked-time">{{ formatTimeSpan(linked) }}</span>
                </button>
              </div>
            </div>
          </div>
        </article>
      </div>

      <div v-if="!pageComplete && nextCursor" class="hm-more-row">
        <button
          type="button"
          class="hm-ghost-btn"
          :disabled="cardsLoadingMore"
          @click="loadCards({ reset: false })"
        >
          {{ cardsLoadingMore ? '正在翻页…' : '查看更多长期印象' }}
        </button>
      </div>
    </div>
  </section>
</template>

<style src="./her-memory.css"></style>
