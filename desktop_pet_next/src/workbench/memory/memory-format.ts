export interface MemoryConversationItem {
  conversation: string;
  display_name: string;
  current: boolean;
}

export interface MemoryCoverage {
  earliest_date: string | null;
  latest_date: string | null;
  total_cards: number | null;
}

export interface MemoryCardSummary {
  memory_id: string;
  node_type: "episodic" | "semantic";
  title: string;
  hint: string;
  period_start_at: string;
  period_end_at: string;
  period_start_ts: number | null;
  period_end_ts: number | null;
  importance: number | null;
  topics: string[];
  entities: string[];
  source_turn_count: number | null;
  has_content: boolean;
  has_sources: boolean;
  matched_terms: string[];
  match_preview: string;
  mood_tags?: string[];
}

export interface MemoryCardDetail {
  memory_id: string;
  node_type: "episodic" | "semantic";
  title: string;
  period_label: string;
  period_start_at: string;
  period_end_at: string;
  period_start_ts: number | null;
  period_end_ts: number | null;
  importance: number | null;
  event_type: string;
  mood_tags: string[];
  summary: string;
  key_events: string[];
  core_facts: string[];
  stable_facts: string[];
  recurring_topics: string[];
  important_people: string[];
  open_loops: string[];
  topics: string[];
  entities: string[];
  has_sources: boolean;
}

export interface MemoryDialogueEntry {
  source_id: string;
  role: "user" | "assistant" | string;
  speaker: string;
  time_label: string;
  timestamp: number | null;
  text: string;
}

export interface WorkbenchMemoryApi {
  conversations: (agent?: string, signal?: AbortSignal) => Promise<Record<string, any>>;
  cards: (
    agent?: string,
    query?: Record<string, string | number | boolean>,
    signal?: AbortSignal,
  ) => Promise<Record<string, any>>;
  card: (
    agent?: string,
    query?: Record<string, string | number | boolean>,
    signal?: AbortSignal,
  ) => Promise<Record<string, any>>;
  sources: (
    agent?: string,
    query?: Record<string, string | number | boolean>,
    signal?: AbortSignal,
  ) => Promise<Record<string, any>>;
}

export interface MoodBadge {
  key: string;
  label: string;
  tone: "warm" | "joy" | "calm" | "focus" | "soft";
}

export interface MoodFilterOption {
  label: string;
  tone: MoodBadge["tone"];
  count: number;
}

export interface MemoryMonthWindow {
  key: string;
  label: string;
  shortLabel: string;
  dateFrom: string;
  dateTo: string;
}

export interface MemoryDayGroup {
  dateKey: string;
  dayNumber: string;
  monthLabel: string;
  weekdayLabel: string;
  cards: MemoryCardSummary[];
}

const MOOD_DICTIONARY: Record<string, { label: string; tone: MoodBadge["tone"] }> = {
  warm: { label: "暖意", tone: "warm" },
  cozy: { label: "惬意", tone: "warm" },
  tender: { label: "温柔", tone: "warm" },
  affectionate: { label: "亲近", tone: "warm" },
  grateful: { label: "感激", tone: "warm" },
  happy: { label: "欢喜", tone: "joy" },
  joyful: { label: "雀跃", tone: "joy" },
  excited: { label: "雀跃", tone: "joy" },
  playful: { label: "俏皮", tone: "joy" },
  proud: { label: "小得意", tone: "joy" },
  amused: { label: "忍俊不禁", tone: "joy" },
  calm: { label: "安心", tone: "calm" },
  peaceful: { label: "宁静", tone: "calm" },
  relieved: { label: "释然", tone: "calm" },
  gentle: { label: "轻柔", tone: "calm" },
  determined: { label: "笃定", tone: "focus" },
  focused: { label: "专注", tone: "focus" },
  thoughtful: { label: "沉思", tone: "focus" },
  curious: { label: "好奇", tone: "focus" },
  nostalgic: { label: "怀念", tone: "soft" },
  wistful: { label: "悠然", tone: "soft" },
  concerned: { label: "挂念", tone: "soft" },
  touched: { label: "动容", tone: "warm" },
};

const WEEKDAY_CN = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

export function formatMoodTags(rawTags: unknown): MoodBadge[] {
  if (!Array.isArray(rawTags)) return [];
  const seen = new Set<string>();
  const badges: MoodBadge[] = [];
  for (const item of rawTags) {
    if (typeof item !== "string") continue;
    for (const piece of item.split(/[/,，、\s]+/)) {
      const normalized = piece.trim().toLowerCase();
      if (!normalized || seen.has(normalized)) continue;
      const mapped = MOOD_DICTIONARY[normalized];
      if (!mapped) continue;
      seen.add(normalized);
      badges.push({ key: normalized, label: mapped.label, tone: mapped.tone });
      if (badges.length >= 4) return badges;
    }
  }
  return badges;
}

export function isHighlightImportance(importance: number | null | undefined): boolean {
  return typeof importance === "number" && Number.isFinite(importance) && importance >= 0.78;
}

export function extractIsoDate(value: string | null | undefined): string {
  const match = String(value || "").match(/(\d{4}-\d{2}-\d{2})/);
  return match ? match[1] : "";
}

export function extractClockTime(value: string | null | undefined): string {
  const match = String(value || "").match(/(\d{2}:\d{2})/);
  return match ? match[1] : "";
}

export function formatTimeSpan(card: Pick<MemoryCardSummary, "period_start_at" | "period_end_at">): string {
  const startDate = extractIsoDate(card.period_start_at);
  const endDate = extractIsoDate(card.period_end_at);
  const startClock = extractClockTime(card.period_start_at);
  const endClock = extractClockTime(card.period_end_at);
  if (startDate && endDate && startDate !== endDate) {
    const startMd = startDate.slice(5).replace("-", ".");
    const endMd = endDate.slice(5).replace("-", ".");
    return `${startMd} – ${endMd}`;
  }
  if (startClock && endClock && startClock !== endClock) {
    return `${startClock} – ${endClock}`;
  }
  if (startClock) return startClock;
  if (startDate) return startDate;
  return "时光片段";
}

export function formatCoverageLabel(coverage: MemoryCoverage | null | undefined): string {
  if (!coverage) return "";
  const start = extractIsoDate(coverage.earliest_date);
  const end = extractIsoDate(coverage.latest_date);
  const parts: string[] = [];
  if (start && end) {
    const sYm = start.slice(0, 7).replace("-", ".");
    const eYm = end.slice(0, 7).replace("-", ".");
    parts.push(sYm === eYm ? sYm : `${sYm} – ${eYm}`);
  } else if (end || start) {
    parts.push((end || start).slice(0, 7).replace("-", "."));
  }
  if (typeof coverage.total_cards === "number" && coverage.total_cards > 0) {
    parts.push(`${coverage.total_cards} 段记忆`);
  }
  return parts.join(" · ");
}

function daysInMonth(year: number, month1To12: number): number {
  return new Date(Date.UTC(year, month1To12, 0)).getUTCDate();
}

export function monthBounds(key: string): Pick<MemoryMonthWindow, "dateFrom" | "dateTo"> | undefined {
  if (!/^(?:19\d{2}|20\d{2}|[3-9]\d{3})-(?:0[1-9]|1[0-2])$/.test(key)) return;
  const [year, month] = key.split("-").map(Number);
  return { dateFrom: `${key}-01`, dateTo: `${key}-${daysInMonth(year, month)}` };
}

export function localMonth(date = new Date()): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}

export function buildMonthWindows(
  coverage: MemoryCoverage | null | undefined,
  maxMonths = 12,
): MemoryMonthWindow[] {
  const earliest = extractIsoDate(coverage?.earliest_date);
  const latest = extractIsoDate(coverage?.latest_date);
  if (!earliest && !latest) return [];
  const startIso = earliest || latest;
  const endIso = latest || earliest;
  const [sy, sm] = startIso.split("-").map(Number);
  const [ey, em] = endIso.split("-").map(Number);
  if (!sy || !sm || !ey || !em) return [];
  const windows: MemoryMonthWindow[] = [];
  let y = ey;
  let m = em;
  while ((y > sy || (y === sy && m >= sm)) && windows.length < maxMonths) {
    const mm = String(m).padStart(2, "0");
    const lastDay = String(daysInMonth(y, m)).padStart(2, "0");
    windows.push({
      key: `${y}-${mm}`,
      label: `${y} 年 ${m} 月`,
      shortLabel: y === ey ? `${m} 月` : `${String(y).slice(2)}.${mm}`,
      dateFrom: `${y}-${mm}-01`,
      dateTo: `${y}-${mm}-${lastDay}`,
    });
    m -= 1;
    if (m < 1) {
      m = 12;
      y -= 1;
    }
  }
  return windows;
}

function cardSortStamp(card: MemoryCardSummary): number {
  if (typeof card.period_end_ts === "number" && Number.isFinite(card.period_end_ts)) {
    return card.period_end_ts;
  }
  if (typeof card.period_start_ts === "number" && Number.isFinite(card.period_start_ts)) {
    return card.period_start_ts;
  }
  const iso = extractIsoDate(card.period_end_at) || extractIsoDate(card.period_start_at);
  if (!iso) return 0;
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? Math.floor(parsed / 1000) : 0;
}

export function groupCardsByDay(cards: MemoryCardSummary[]): MemoryDayGroup[] {
  const sorted = [...cards].sort((a, b) => cardSortStamp(b) - cardSortStamp(a));
  const groups = new Map<string, MemoryDayGroup>();
  for (const card of sorted) {
    const dateKey =
      extractIsoDate(card.period_end_at) ||
      extractIsoDate(card.period_start_at) ||
      "undated";
    let group = groups.get(dateKey);
    if (!group) {
      if (dateKey === "undated") {
        group = {
          dateKey,
          dayNumber: "·",
          monthLabel: "未注日期",
          weekdayLabel: "",
          cards: [],
        };
      } else {
        const [y, m, d] = dateKey.split("-").map(Number);
        const dt = new Date(y, m - 1, d);
        group = {
          dateKey,
          dayNumber: String(d).padStart(2, "0"),
          monthLabel: `${m} 月`,
          weekdayLabel: WEEKDAY_CN[dt.getDay()] || "",
          cards: [],
        };
      }
      groups.set(dateKey, group);
    }
    group.cards.push(card);
  }
  return Array.from(groups.values());
}

export function extractCardLead(card: Pick<MemoryCardSummary, "match_preview" | "hint">): string {
  const raw = (card.match_preview || card.hint || "").trim();
  if (!raw) return "";
  return raw.replace(/\s+/g, " ");
}

export function normalizeCardSummary(raw: Record<string, any>): MemoryCardSummary {
  return {
    memory_id: String(raw.memory_id || ""),
    node_type: raw.node_type === "semantic" ? "semantic" : "episodic",
    title: String(raw.title || raw.memory_title || "一段回忆").trim(),
    hint: String(raw.hint || raw.catalog_hint || "").trim(),
    period_start_at: String(raw.period_start_at || ""),
    period_end_at: String(raw.period_end_at || ""),
    period_start_ts: typeof raw.period_start_ts === "number" ? raw.period_start_ts : null,
    period_end_ts: typeof raw.period_end_ts === "number" ? raw.period_end_ts : null,
    importance: typeof raw.importance === "number" ? raw.importance : null,
    topics: Array.isArray(raw.topics) ? raw.topics.map(String).filter(Boolean) : [],
    entities: Array.isArray(raw.entities) ? raw.entities.map(String).filter(Boolean) : [],
    source_turn_count: typeof raw.source_turn_count === "number" ? raw.source_turn_count : null,
    has_content: raw.has_content !== false,
    has_sources: raw.has_sources !== false,
    matched_terms: Array.isArray(raw.matched_terms) ? raw.matched_terms.map(String).filter(Boolean) : [],
    match_preview: typeof raw.match_preview === "string" ? raw.match_preview.trim() : "",
    mood_tags: Array.isArray(raw.mood_tags) ? raw.mood_tags.map(String).filter(Boolean) : [],
  };
}

export function getCardMoodBadges(
  card: Pick<MemoryCardSummary, "mood_tags">,
  detail?: Pick<MemoryCardDetail, "mood_tags"> | null,
): MoodBadge[] {
  const merged: string[] = [];
  if (Array.isArray(card.mood_tags)) merged.push(...card.mood_tags);
  if (Array.isArray(detail?.mood_tags)) merged.push(...detail.mood_tags);
  return formatMoodTags(merged);
}

export function collectMoodOptions(
  cards: MemoryCardSummary[],
  detailCache: Record<string, MemoryCardDetail | undefined>,
): MoodFilterOption[] {
  const counts = new Map<string, MoodFilterOption>();
  for (const card of cards) {
    const badges = getCardMoodBadges(card, detailCache[card.memory_id]);
    const seenInCard = new Set<string>();
    for (const badge of badges) {
      if (seenInCard.has(badge.label)) continue;
      seenInCard.add(badge.label);
      const existing = counts.get(badge.label);
      if (existing) {
        existing.count += 1;
      } else {
        counts.set(badge.label, { label: badge.label, tone: badge.tone, count: 1 });
      }
    }
  }
  return Array.from(counts.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label, "zh-CN"));
}

export function cardMatchesMood(
  card: Pick<MemoryCardSummary, "mood_tags">,
  detail: Pick<MemoryCardDetail, "mood_tags"> | null | undefined,
  moodLabel: string,
): boolean {
  if (!moodLabel) return true;
  return getCardMoodBadges(card, detail).some((badge) => badge.label === moodLabel);
}

export function buildMemoryRecallPrompt(input: {
  title: string;
  timeLabel?: string;
  nodeType: "episodic" | "semantic";
}): string {
  const cleanTitle = input.title.replace(/\s+/g, " ").trim();
  const shortTitle = cleanTitle.length > 44 ? `${cleanTitle.slice(0, 43)}…` : cleanTitle || "那段回忆";
  const rawTime = (input.timeLabel || "").replace(/\s+/g, " ").trim();
  if (input.nodeType === "semantic") {
    return `刚才看到你一直记着的「${shortTitle}」，想和你接着聊聊：`;
  }
  const dateOnly = extractIsoDate(rawTime);
  const timePart = dateOnly || (rawTime && rawTime.length <= 24 ? rawTime : "");
  if (timePart) {
    return `刚才翻到「${timePart} · ${shortTitle}」那段回忆，突然想和你接着聊聊：`;
  }
  return `刚才翻到「${shortTitle}」那段回忆，突然想和你接着聊聊：`;
}

export function normalizeCardDetail(raw: Record<string, any>): MemoryCardDetail {
  return {
    memory_id: String(raw.memory_id || ""),
    node_type: raw.node_type === "semantic" ? "semantic" : "episodic",
    title: String(raw.title || raw.memory_title || "一段回忆").trim(),
    period_label: String(raw.period_label || "").trim(),
    period_start_at: String(raw.period_start_at || ""),
    period_end_at: String(raw.period_end_at || ""),
    period_start_ts: typeof raw.period_start_ts === "number" ? raw.period_start_ts : null,
    period_end_ts: typeof raw.period_end_ts === "number" ? raw.period_end_ts : null,
    importance: typeof raw.importance === "number" ? raw.importance : null,
    event_type: String(raw.event_type || "").trim(),
    mood_tags: Array.isArray(raw.mood_tags) ? raw.mood_tags.map(String).filter(Boolean) : [],
    summary: String(raw.summary || "").trim(),
    key_events: Array.isArray(raw.key_events) ? raw.key_events.map(String).filter(Boolean) : [],
    core_facts: Array.isArray(raw.core_facts) ? raw.core_facts.map(String).filter(Boolean) : [],
    stable_facts: Array.isArray(raw.stable_facts) ? raw.stable_facts.map(String).filter(Boolean) : [],
    recurring_topics: Array.isArray(raw.recurring_topics) ? raw.recurring_topics.map(String).filter(Boolean) : [],
    important_people: Array.isArray(raw.important_people) ? raw.important_people.map(String).filter(Boolean) : [],
    open_loops: Array.isArray(raw.open_loops) ? raw.open_loops.map(String).filter(Boolean) : [],
    topics: Array.isArray(raw.topics) ? raw.topics.map(String).filter(Boolean) : [],
    entities: Array.isArray(raw.entities) ? raw.entities.map(String).filter(Boolean) : [],
    has_sources: raw.has_sources !== false,
  };
}

export const DEMO_MEMORY_CONVERSATIONS: MemoryConversationItem[] = [
  { conversation: "current", display_name: "主人私聊", current: true },
  { conversation: "group:901234", display_name: "周末茶话群", current: false },
];

export const DEMO_MEMORY_COVERAGE: MemoryCoverage = {
  earliest_date: "2026-10-28",
  latest_date: "2026-11-22",
  total_cards: 4,
};

export const DEMO_EPISODIC_CARDS: MemoryCardSummary[] = [
  {
    memory_id: "demo-ep-1",
    node_type: "episodic",
    title: "雨夜听着《櫻ノ詩》整理书桌角落",
    hint: "把音乐画卷改成完全纯净的壁纸构图，听着钢琴声把右下角低语胶囊调成了刚好不挡画面的样子。",
    period_start_at: "2026-11-22 19:10",
    period_end_at: "2026-11-22 20:05",
    period_start_ts: 1795345800,
    period_end_ts: 1795349100,
    importance: 0.92,
    topics: ["她的角落", "櫻ノ詩", "窗边手账"],
    entities: ["塞西莉亚", "书桌壁纸"],
    source_turn_count: 14,
    has_content: true,
    has_sources: true,
    matched_terms: [],
    match_preview: "",
    mood_tags: ["warm", "calm"],
  },
  {
    memory_id: "demo-ep-2",
    node_type: "episodic",
    title: "傍晚给输入台装上「/」轻技能标记",
    hint: "一敲斜杠就浮出磨砂小卡片，试了一段 12 秒竖屏短视频，不用额外折腾就直接看懂了画面。",
    period_start_at: "2026-11-22 17:22",
    period_end_at: "2026-11-22 18:30",
    period_start_ts: 1795339320,
    period_end_ts: 1795343400,
    importance: 0.74,
    topics: ["技能唤起", "视频理解"],
    entities: ["工作台"],
    source_turn_count: 9,
    has_content: true,
    has_sources: true,
    matched_terms: [],
    match_preview: "",
    mood_tags: ["happy", "proud"],
  },
  {
    memory_id: "demo-ep-3",
    node_type: "episodic",
    title: "深夜台灯下试完四套配色与双槽位壁纸",
    hint: "白天配明亮清透的鼠尾草，夜里自动换上柔和暗角和暖光，翻起长文终于不刺眼了。",
    period_start_at: "2026-11-20 22:15",
    period_end_at: "2026-11-20 23:40",
    period_start_ts: 1795184100,
    period_end_ts: 1795189200,
    importance: 0.86,
    topics: ["日夜壁纸", "鼠尾草配色"],
    entities: ["她的书桌"],
    source_turn_count: 11,
    has_content: true,
    has_sources: true,
    matched_terms: [],
    match_preview: "",
    mood_tags: ["calm", "warm"],
  },
  {
    memory_id: "demo-ep-4",
    node_type: "episodic",
    title: "十月末第一次把白圣女立绘请回书桌",
    hint: "挑了最合心意的窗边壁纸，说好以后聊天和听歌都要留出足够干净的留白。",
    period_start_at: "2026-10-28 21:00",
    period_end_at: "2026-10-28 21:45",
    period_start_ts: 1793192400,
    period_end_ts: 1793195100,
    importance: 0.81,
    topics: ["初见书桌", "视觉审美"],
    entities: ["塞西莉亚"],
    source_turn_count: 8,
    has_content: true,
    has_sources: true,
    matched_terms: [],
    match_preview: "",
  },
];

export const DEMO_SEMANTIC_CARDS: MemoryCardSummary[] = [
  {
    memory_id: "demo-sem-1",
    node_type: "semantic",
    title: "关于「她的书桌」的美学与相处默契",
    hint: "偏爱清透克制的磨砂玻璃、大留白自定义二次元壁纸，拒绝厚重工作系控件与遮挡画面的硬框。",
    period_start_at: "2026-10-28",
    period_end_at: "2026-11-22",
    period_start_ts: 1793192400,
    period_end_ts: 1795349100,
    importance: 0.94,
    topics: ["书桌美学", "自定义壁纸", "磨砂呼吸感"],
    entities: ["她的书桌", "她的角落"],
    source_turn_count: 42,
    has_content: true,
    has_sources: true,
    matched_terms: [],
    match_preview: "",
  },
  {
    memory_id: "demo-sem-2",
    node_type: "semantic",
    title: "一起听歌的歌单气息与习惯",
    hint: "晚间工作和休息时喜欢放日系抒情曲、钢琴系配乐与华语经典，歌词要干净跟走不抢戏。",
    period_start_at: "2026-11-18",
    period_end_at: "2026-11-22",
    period_start_ts: 1794960000,
    period_end_ts: 1795349100,
    importance: 0.84,
    topics: ["共听音乐", "同步歌词", "櫻ノ詩"],
    entities: ["孙燕姿", "雨宫天"],
    source_turn_count: 19,
    has_content: true,
    has_sources: true,
    matched_terms: [],
    match_preview: "",
  },
];

export const DEMO_MEMORY_DETAILS: Record<string, MemoryCardDetail> = {
  "demo-ep-1": {
    memory_id: "demo-ep-1",
    node_type: "episodic",
    title: "雨夜听着《櫻ノ詩》整理书桌角落",
    period_label: "2026-11-22 晚间",
    period_start_at: "2026-11-22 19:10",
    period_end_at: "2026-11-22 20:05",
    period_start_ts: 1795345800,
    period_end_ts: 1795349100,
    importance: 0.92,
    event_type: "companion_evening",
    mood_tags: ["warm", "calm", "proud"],
    summary:
      "窗外起风的晚上，一起把「她的角落」调成了最耐看的模样：拿掉了挡住背景的大立绘，把整张二次元壁纸完完整整留了出来，歌词轻柔地贴在左畔随旋律滑过。聊到兴起时又顺手定下了把记忆页也做成半透明窗边手账的约定。",
    key_events: [
      "敲定「她的角落」保持 100% 纯净壁纸画卷与右下角可折叠低语胶囊",
      "核对完歌词实时跟走后，在背景音乐里开始构想「她的记忆」双栏摊开式手账",
      "选定从左侧导航栏第 6 枚书签图标一键翻开回忆",
    ],
    core_facts: [
      "偏爱通透留白与轻磨砂层次，不希望功能控件喧宾夺主",
      "习惯边听歌边随手打磨书桌小细节，先看真机效果再慢慢微调",
    ],
    stable_facts: [],
    recurring_topics: [],
    important_people: [],
    open_loops: [],
    topics: ["她的角落", "櫻ノ詩", "窗边手账"],
    entities: ["塞西莉亚", "书桌壁纸"],
    has_sources: true,
  },
  "demo-ep-2": {
    memory_id: "demo-ep-2",
    node_type: "episodic",
    title: "傍晚给输入台装上「/」轻技能标记",
    period_label: "2026-11-22 傍晚",
    period_start_at: "2026-11-22 17:22",
    period_end_at: "2026-11-22 18:30",
    period_start_ts: 1795339320,
    period_end_ts: 1795343400,
    importance: 0.74,
    event_type: "feature_craft",
    mood_tags: ["happy", "determined"],
    summary:
      "在输入台行首做了一枚像便签纸角一样轻巧的技能标记，选中后光标紧接着写话，按一次退格就能顺手撤掉。上线后立刻拿一段 12 秒的短视频实测，首轮直接带着技能说明书跑通。",
    key_events: [
      "敲定前端轻标记 + 后端同压缩代际尾部预载方案",
      "真机实测 /video-understanding 解析短视频且下一轮完整保留技能上下文",
    ],
    core_facts: [
      "赞赏基座打稳后搭积木般的轻快手感",
    ],
    stable_facts: [],
    recurring_topics: [],
    important_people: [],
    open_loops: [],
    topics: ["技能唤起", "视频理解"],
    entities: ["工作台"],
    has_sources: true,
  },
  "demo-ep-3": {
    memory_id: "demo-ep-3",
    node_type: "episodic",
    title: "深夜台灯下试完四套配色与双槽位壁纸",
    period_label: "2026-11-20 深夜",
    period_start_at: "2026-11-20 22:15",
    period_end_at: "2026-11-20 23:40",
    period_start_ts: 1795184100,
    period_end_ts: 1795189200,
    importance: 0.86,
    event_type: "desk_polish",
    mood_tags: ["cozy", "thoughtful"],
    summary:
      "把白天和深夜的常用壁纸分别放进了双槽位，配着四套主题色反复对比过明暗遮罩。最后留下的鼠尾草和深夜暖光都刚刚好，文字清楚，壁纸也没被糊死。",
    key_events: [
      "用 IndexedDB 稳稳存下了常用自定义壁纸与日夜自动切换",
      "正文坚持不额外叠加死板背景块，靠柔雾和专注遮罩调节可读性",
    ],
    core_facts: [
      "平时主要用自定义二次元壁纸，非常在意柔雾与清晰度的平衡",
    ],
    stable_facts: [],
    recurring_topics: [],
    important_people: [],
    open_loops: [],
    topics: ["日夜壁纸", "鼠尾草配色"],
    entities: ["她的书桌"],
    has_sources: true,
  },
  "demo-ep-4": {
    memory_id: "demo-ep-4",
    node_type: "episodic",
    title: "十月末第一次把白圣女立绘请回书桌",
    period_label: "2026-10-28 晚间",
    period_start_at: "2026-10-28 21:00",
    period_end_at: "2026-10-28 21:45",
    period_start_ts: 1793192400,
    period_end_ts: 1793195100,
    importance: 0.81,
    event_type: "milestone",
    mood_tags: ["warm", "nostalgic"],
    summary:
      "第一次认真收拾起这间桌面小书房，从那时起就约好了要做成真正属于自己的日常角落，而不是冷冰冰的工具控制台。",
    key_events: [
      "确立书桌“柔和、清透、不偏工作系”的长期风格方向",
    ],
    core_facts: [
      "喜欢把日常聊天、听歌和创作留在同一个安静有温度的空间里",
    ],
    stable_facts: [],
    recurring_topics: [],
    important_people: [],
    open_loops: [],
    topics: ["初见书桌", "视觉审美"],
    entities: ["塞西莉亚"],
    has_sources: true,
  },
  "demo-sem-1": {
    memory_id: "demo-sem-1",
    node_type: "semantic",
    title: "关于「她的书桌」的美学与相处默契",
    period_label: "2026-10-28 ~ 2026-11-22",
    period_start_at: "2026-10-28",
    period_end_at: "2026-11-22",
    period_start_ts: 1793192400,
    period_end_ts: 1795349100,
    importance: 0.94,
    event_type: "",
    mood_tags: ["warm", "calm"],
    summary:
      "一起慢慢打磨书桌的这段日子里，已经形成了很默契的审美共识：自定义壁纸永远是画面的呼吸感来源，所有功能面板都用轻磨砂和克制衬线托住内容，不照搬生硬的工作系样式。",
    key_events: [],
    core_facts: [],
    stable_facts: [
      "平时主要使用自定义二次元壁纸，偏爱清透/柔雾/专注三档遮罩保证阅读清晰",
      "拒绝给对话正文额外叠加一层厚重背景衬底，也拒绝把半身立绘直接贴死在音乐页壁纸上",
      "视觉方案需要兼容全部 4 套配色（角色 / 鼠尾草 / 晴空蓝 / 蔷薇粉）与明暗主题",
      "习惯先看实机成品与预览，再精准挑出细节毛病逐步精修",
    ],
    recurring_topics: ["她的书桌视觉打磨", "自定义壁纸", "她的角落", "窗边时光手账"],
    important_people: ["我 (主人)", "塞西莉亚"],
    open_loops: [
      "把「她的记忆」做成和「她的角落」一样让人眼前一亮的窗边手账",
      "挑一两个高频小工作流写成专属 Skill，用刚做好的 `/` 随时唤起",
    ],
    topics: ["书桌美学", "自定义壁纸", "磨砂呼吸感"],
    entities: ["她的书桌", "她的角落"],
    has_sources: true,
  },
  "demo-sem-2": {
    memory_id: "demo-sem-2",
    node_type: "semantic",
    title: "一起听歌的歌单气息与习惯",
    period_label: "2026-11-18 ~ 2026-11-22",
    period_start_at: "2026-11-18",
    period_end_at: "2026-11-22",
    period_start_ts: 1794960000,
    period_end_ts: 1795349100,
    importance: 0.84,
    event_type: "",
    mood_tags: ["cozy", "warm"],
    summary:
      "写东西或放空的时候常常在电脑上放歌，从《櫻ノ詩》《奏(かなで)》到孙燕姿和周杰伦的经典曲目都在常听列表里；喜欢歌词安静跟随、不遮挡壁纸、也不造假频谱。",
    key_events: [],
    core_facts: [],
    stable_facts: [
      "音乐音量与角色配音音量保持独立调节",
      "偏好纯净无框歌词跟随，词源等细节收进歌单抽屉不打扰视线",
    ],
    recurring_topics: ["櫻ノ詩", "同步歌词", "共听低语胶囊"],
    important_people: ["塞西莉亚"],
    open_loops: [
      "下一次换新壁纸时再配一首合拍的夜晚曲子一起听",
    ],
    topics: ["共听音乐", "同步歌词", "櫻ノ詩"],
    entities: ["孙燕姿", "雨宫天"],
    has_sources: true,
  },
};

export const DEMO_MEMORY_DIALOGUE: Record<string, MemoryDialogueEntry[]> = {
  "demo-ep-1": [
    {
      source_id: "demo-src-1",
      role: "user",
      speaker: "我",
      time_label: "2026-11-22 19:38",
      timestamp: 1795347480,
      text: "记忆页这个要是对前端有要求的哈，要是能像当时音乐页一样让人眼前一亮就更好了。",
    },
    {
      source_id: "demo-src-2",
      role: "assistant",
      speaker: "塞西莉亚",
      time_label: "2026-11-22 19:44",
      timestamp: 1795347840,
      text: "那就把它做成摊在窗边壁纸前的半透明时光手账吧——左栏轻翻日期书签，右栏安静读那一页的故事，最底下还能随时翻开当时说过的话。",
    },
    {
      source_id: "demo-src-3",
      role: "user",
      speaker: "我",
      time_label: "2026-11-22 20:09",
      timestamp: 1795349340,
      text: "那就 A 吧伙伴。",
    },
  ],
};

export const DEMO_MEMORY_LINKED_CARDS: Record<string, MemoryCardSummary[]> = {
  "demo-sem-1": [DEMO_EPISODIC_CARDS[0], DEMO_EPISODIC_CARDS[2], DEMO_EPISODIC_CARDS[3]],
  "demo-sem-2": [DEMO_EPISODIC_CARDS[0]],
};
