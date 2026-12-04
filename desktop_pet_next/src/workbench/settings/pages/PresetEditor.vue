<!--
  新建预设的竖版卡片，与「书桌外观」同一套原生 dialog：showModal 进入顶层、
  ::backdrop 模糊后面的书桌、焦点锁在卡内、Esc 关闭。

  这里存的是「一份还没被套用的连接」：名字、服务商、地址、模型、密钥与生成参数。
  请求带 `presetSource: "new"`，后端才会从空白连接开始（见 model.ts createPreset）；
  不带它就会静默复制当前生效配置，那正是之前只有名字的原因。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onScopeDispose, ref, watch } from "vue";
import {
  MAX_OUTPUT_TOKEN_LIMIT,
  PROTOCOL_CHOICES,
  REASONING_EFFORT_CHOICES,
  SUBAGENT_MODE_CHOICES,
  THINKING_MODE_CHOICES,
  TIMEOUT_SECONDS_LIMIT,
  blankSubagentDraft,
  blankVisionDraft,
  pickProviderConnectionDraft,
  presetDraftProblem,
  type CandidateResult,
  type ModelSummary,
  type ModelTestTarget,
  type PresetDraft,
  type PresetDraftRules,
  type PresetView,
  type ProviderView,
  type SubagentMode,
} from "../model";

const props = defineProps<{
  providers: ProviderView[];
  current: ModelSummary | null;
  /** Present when editing a saved preset instead of creating one. */
  editing?: PresetView | null;
  rules?: PresetDraftRules;
  busy?: boolean;
  error?: string;
  testDraft?: (target: ModelTestTarget, draft: PresetDraft) => Promise<{ ok: boolean; message: string }>;
  readDraftCandidates?: (target: ModelTestTarget, draft: PresetDraft) => Promise<CandidateResult>;
}>();
const emit = defineEmits<{ close: []; save: [draft: PresetDraft] }>();

function blankDraft(): PresetDraft {
  const editing = props.editing;
  if (editing) {
    return {
      name: editing.name,
      providerId: editing.providerId,
      protocol: editing.protocol,
      baseUrl: editing.baseUrl,
      apiKey: "",
      chatModel: editing.chatModel,
      chatThinkingMode: editing.chatThinkingMode,
      chatReasoningEffort: editing.chatReasoningEffort,
      chatMaxOutputTokens: editing.chatMaxOutputTokens ?? 0,
      timeoutSeconds: editing.timeoutSeconds ?? TIMEOUT_SECONDS_LIMIT.max,
      vision: blankVisionDraft(editing),
      subagent: blankSubagentDraft(editing.subagent, props.providers),
    };
  }
  const preferred =
    props.providers.find((item) => item.id === "openai_compatible") ?? props.providers[0] ?? null;
  return {
    name: "",
    providerId: preferred?.id ?? "",
    protocol: preferred?.protocol ?? "openai",
    baseUrl: preferred?.baseUrl ?? "",
    apiKey: "",
    chatModel: "",
    chatThinkingMode: "",
    chatReasoningEffort: "",
    chatMaxOutputTokens: 0,
    timeoutSeconds: TIMEOUT_SECONDS_LIMIT.max,
    vision: blankVisionDraft(),
    subagent: blankSubagentDraft(null, props.providers),
  };
}

const draft = ref<PresetDraft>(blankDraft());
const dialog = ref<HTMLDialogElement>();
/** Only tracks addresses filled by switching provider on a fresh draft; saved URLs are never treated as disposable. */
const autoBaseUrl = ref("");
const autoSubagentBaseUrl = ref("");
const mainProtocolTouched = ref(Boolean(props.editing));
const subagentProtocolTouched = ref(Boolean(props.editing?.subagent && props.editing.subagent.mode === "independent"));
const testingTarget = ref<"" | ModelTestTarget>("");
const testNotice = ref("");
const testOk = ref(false);
const readingCandidates = ref(false);
const subagentCandidates = ref<CandidateResult | null>(null);
const candidateNotice = ref("");
let candidateEpoch = 0;
let previous: HTMLElement | null = null;
let closing = false;

const provider = computed(
  () => props.providers.find((item) => item.id === draft.value.providerId) ?? null,
);
const subagentProvider = computed(
  () => props.providers.find((item) => item.id === draft.value.subagent.providerId) ?? null,
);
const problem = computed(() =>
  presetDraftProblem(draft.value, provider.value, props.rules ?? {}, subagentProvider.value),
);
const canSave = computed(() => !problem.value && !props.busy);
const editing = computed(() => props.editing ?? null);
const keyStored = computed(() => Boolean(props.editing?.hasApiKey));
const apiKeyHint = computed(() => {
  if (provider.value?.apiKeyRequired === false) return "这个服务商不需要密钥";
  return keyStored.value ? "留空则保留已保存的密钥" : "只写不收，保存后这里读不回来";
});
const visionKeyHint = computed(() => {
  if (draft.value.vision.visionApiProtocol === "ollama") return "Ollama 本地通常不需要密钥";
  return props.rules?.visionKeyStored && !draft.value.vision.clearVisionApiKey
    ? "留空则保留这份预设的视觉密钥"
    : "只写不收，保存后这里读不回来";
});
const subagentModeHint = computed(
  () => SUBAGENT_MODE_CHOICES.find((item) => item.value === draft.value.subagent.mode)?.hint ?? "",
);
const subagentKeyHint = computed(() => {
  if (subagentProvider.value?.apiKeyRequired === false) return "这个服务商不需要密钥";
  return props.rules?.subagentKeyStored ? "留空则保留这份预设的子代理密钥" : "只写不收，保存后这里读不回来";
});

function close() {
  if (!closing) {
    closing = true;
    invalidateCandidates();
    emit("close");
  }
}

function invalidateCandidates() {
  candidateEpoch += 1;
  readingCandidates.value = false;
  subagentCandidates.value = null;
  candidateNotice.value = "";
}

// A draft is a different probe target after any edit, including A→B→A. Never
// display candidates returned for an old endpoint, preset mode, or credential.
watch(draft, invalidateCandidates, { deep: true, flush: "sync" });
onScopeDispose(invalidateCandidates);

async function readSubagentCandidates() {
  if (!props.readDraftCandidates || props.busy || readingCandidates.value || draft.value.subagent.mode === "inherit") return;
  const epoch = ++candidateEpoch;
  readingCandidates.value = true;
  subagentCandidates.value = null;
  candidateNotice.value = "";
  try {
    const result = await props.readDraftCandidates("subagent", {
      ...draft.value,
      vision: { ...draft.value.vision },
      subagent: { ...draft.value.subagent },
    });
    if (epoch !== candidateEpoch || closing) return;
    subagentCandidates.value = result;
  } catch (failure) {
    if (epoch !== candidateEpoch || closing) return;
    subagentCandidates.value = {
      available: false, models: [],
      reason: failure instanceof Error ? failure.message : String(failure ?? "候选模型读取失败。"),
    };
  } finally {
    if (epoch === candidateEpoch) readingCandidates.value = false;
  }
}

function pickSubagentCandidate(model: string) {
  if (props.busy || readingCandidates.value || !subagentCandidates.value?.models.includes(model)) return;
  draft.value.subagent.model = model;
  invalidateCandidates();
  candidateNotice.value = "已选入这份预设；点击保存后会一起应用到默认配置。";
}

function pickProvider(event: Event) {
  const id = (event.target as HTMLSelectElement).value;
  const next = props.providers.find((item) => item.id === id) ?? null;
  const updated = pickProviderConnectionDraft(
    {
      providerId: draft.value.providerId,
      protocol: draft.value.protocol,
      baseUrl: draft.value.baseUrl,
    },
    next,
    id,
    { autoBaseUrl: autoBaseUrl.value, protocolTouched: mainProtocolTouched.value },
  );
  draft.value.providerId = updated.providerId;
  draft.value.protocol = updated.protocol;
  draft.value.baseUrl = updated.baseUrl;
  autoBaseUrl.value = updated.autoBaseUrl;
}

function pickSubagentMode(event: Event) {
  const mode = (event.target as HTMLSelectElement).value as SubagentMode;
  const sub = draft.value.subagent;
  sub.mode = mode;
  if (mode === "inherit") return;
  // Entering a mode that needs its own model: start from the main model so the
  // owner edits a difference instead of retyping everything. The key is never copied.
  if (!sub.model.trim()) {
    sub.model = draft.value.chatModel;
    sub.chatThinkingMode = draft.value.chatThinkingMode;
    sub.chatReasoningEffort = draft.value.chatReasoningEffort;
    sub.chatMaxOutputTokens = draft.value.chatMaxOutputTokens;
    sub.timeoutSeconds = draft.value.timeoutSeconds;
  }
}

function pickSubagentProvider(event: Event) {
  const id = (event.target as HTMLSelectElement).value;
  const sub = draft.value.subagent;
  const next = props.providers.find((item) => item.id === id) ?? null;
  const updated = pickProviderConnectionDraft(
    {
      providerId: sub.providerId,
      protocol: sub.protocol,
      baseUrl: sub.baseUrl,
    },
    next,
    id,
    { autoBaseUrl: autoSubagentBaseUrl.value, protocolTouched: subagentProtocolTouched.value },
  );
  sub.providerId = updated.providerId;
  sub.protocol = updated.protocol;
  sub.baseUrl = updated.baseUrl;
  autoSubagentBaseUrl.value = updated.autoBaseUrl;
}

/** Copy the live connection and model — never the key, which the backend never gives back. */
function prefillFromCurrent() {
  const live = props.current;
  if (!live) return;
  const known = props.providers.some((item) => item.id === live.providerId);
  if (known) draft.value.providerId = live.providerId;
  draft.value.protocol = live.protocol || draft.value.protocol;
  draft.value.baseUrl = live.baseUrl;
  autoBaseUrl.value = "";
  mainProtocolTouched.value = true;
  draft.value.chatModel = live.chatModel;
  draft.value.chatThinkingMode = live.chatThinkingMode;
  draft.value.chatReasoningEffort = live.chatReasoningEffort;
  draft.value.chatMaxOutputTokens = live.chatMaxOutputTokens ?? 0;
  draft.value.timeoutSeconds = live.timeoutSeconds ?? TIMEOUT_SECONDS_LIMIT.max;
  draft.value.vision = blankVisionDraft(live);
  // Same for the subagent half: take the shape of the live setting, not its secret.
  if (live.subagent && live.subagent.mode !== "inherit") {
    draft.value.subagent = { ...blankSubagentDraft(live.subagent, props.providers), apiKey: "", clearApiKey: false };
    autoSubagentBaseUrl.value = "";
    subagentProtocolTouched.value = live.subagent.mode === "independent";
  }
}

function submit() {
  if (!canSave.value) return;
  const saved = {
    ...draft.value,
    vision: { ...draft.value.vision },
    subagent: { ...draft.value.subagent },
  };
  emit("save", saved);
}

async function runTest(target: ModelTestTarget) {
  if (!props.testDraft || props.busy || testingTarget.value) return;
  testingTarget.value = target;
  testNotice.value = "";
  try {
    const receipt = await props.testDraft(target, {
      ...draft.value,
      vision: { ...draft.value.vision },
      subagent: { ...draft.value.subagent },
    });
    testOk.value = receipt.ok;
    testNotice.value = receipt.message;
  } catch (failure) {
    testOk.value = false;
    testNotice.value = failure instanceof Error ? failure.message : String(failure ?? "连接测试失败。");
  } finally {
    testingTarget.value = "";
  }
}

function focusable() {
  return Array.from(
    dialog.value?.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]',
    ) ?? [],
  ).filter((element) => element.getClientRects().length > 0);
}

function keys(event: KeyboardEvent) {
  if (event.key === "Escape") {
    event.preventDefault();
    close();
    return;
  }
  if (event.key !== "Tab") return;
  const items = focusable();
  const first = items[0];
  const last = items.at(-1);
  if (!first) {
    event.preventDefault();
    dialog.value?.focus();
    return;
  }
  if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog.value)) {
    event.preventDefault();
    last?.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

onMounted(async () => {
  previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  await nextTick();
  if (!dialog.value) return;
  dialog.value.showModal();
  focusable()[0]?.focus();
});

onBeforeUnmount(() => {
  dialog.value?.close();
  if (previous?.isConnected) previous.focus();
});
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="preset-editor"
      aria-labelledby="preset-editor-title"
      aria-describedby="preset-editor-description"
      tabindex="-1"
      @cancel.prevent="close"
      @keydown="keys"
    >
      <header class="preset-heading">
        <div>
          <h2 id="preset-editor-title">{{ editing ? "编辑预设" : "新建预设" }}</h2>
          <p id="preset-editor-description">
            <template v-if="editing">
            修改这份预设（含主模型、视觉与子代理）；保存后直接应用到默认配置。
            </template>
            <template v-else>
              存下一套完整的连接与模型；保存后直接应用到默认配置。
            </template>
          </p>
        </div>
        <button class="icon-button" type="button" :aria-label="editing ? '关闭编辑预设' : '关闭新建预设'" @click="close">×</button>
      </header>

      <fieldset>
        <legend>这是哪一套</legend>
        <label class="preset-field">
          <span>预设名字</span>
          <input v-model="draft.name" type="text" placeholder="例如：官方 DeepSeek" :disabled="busy" />
        </label>
        <div class="preset-pair">
          <label class="preset-field">
            <span>服务商</span>
            <select :value="draft.providerId" :disabled="busy || !providers.length" @change="pickProvider">
              <option v-if="!providers.length" value="">没有读到服务商列表</option>
              <option v-for="item in providers" :key="item.id" :value="item.id">{{ item.label }}</option>
            </select>
          </label>
          <label class="preset-field">
            <span>协议</span>
            <select v-model="draft.protocol" :disabled="busy" @change="mainProtocolTouched = true">
              <option v-for="item in PROTOCOL_CHOICES" :key="item" :value="item">{{ item }}</option>
            </select>
          </label>
        </div>
        <p v-if="provider?.description" class="preset-help">{{ provider.description }}</p>
        <label class="preset-field">
          <span>接口地址</span>
          <input v-model="draft.baseUrl" type="text" spellcheck="false" placeholder="https://…/v1" :disabled="busy" />
        </label>
        <label class="preset-field">
          <span>模型名</span>
          <input v-model="draft.chatModel" type="text" spellcheck="false" placeholder="例如：deepseek-v4.1-flash" :disabled="busy" />
        </label>
        <label class="preset-field">
          <span>API Key</span>
          <input
            v-model="draft.apiKey"
            type="password"
            spellcheck="false"
            autocomplete="off"
            :placeholder="apiKeyHint"
            :disabled="busy"
          />
        </label>
      </fieldset>

      <fieldset>
        <legend>生成参数</legend>
        <div class="preset-pair">
          <label class="preset-field">
            <span>思考模式</span>
            <select v-model="draft.chatThinkingMode" :disabled="busy">
              <option v-for="choice in THINKING_MODE_CHOICES" :key="choice.value" :value="choice.value">
                {{ choice.label }}
              </option>
            </select>
          </label>
          <label class="preset-field">
            <span>思考强度</span>
            <select v-model="draft.chatReasoningEffort" :disabled="busy">
              <option v-for="choice in REASONING_EFFORT_CHOICES" :key="choice.value" :value="choice.value">
                {{ choice.label }}
              </option>
            </select>
          </label>
        </div>
        <div class="preset-pair">
          <label class="preset-field">
            <span>最大输出 Token</span>
            <input v-model.number="draft.chatMaxOutputTokens" type="number" min="0" :max="MAX_OUTPUT_TOKEN_LIMIT" step="256" :disabled="busy" />
          </label>
          <label class="preset-field">
            <span>请求超时（秒）</span>
            <input v-model.number="draft.timeoutSeconds" type="number" :min="TIMEOUT_SECONDS_LIMIT.min" :max="TIMEOUT_SECONDS_LIMIT.max" step="5" :disabled="busy" />
          </label>
        </div>
        <p class="preset-help">最大输出填 0 表示用服务商默认预算；越界的数字后端会夹到边界。</p>
      </fieldset>

      <fieldset>
        <legend>视觉模型</legend>
        <label class="preset-check">
          <input v-model="draft.vision.useForVision" type="checkbox" :disabled="busy" />
          <span>启用视觉识别（看图 / 看屏幕）</span>
        </label>
        <template v-if="draft.vision.useForVision">
          <label class="preset-check">
            <input v-model="draft.vision.standaloneVision" type="checkbox" :disabled="busy" />
            <span>使用独立视觉服务与密钥（不勾选则复用主模型连接）</span>
          </label>
          <label class="preset-field">
            <span>视觉模型名</span>
            <input
              v-model="draft.vision.visionModel"
              type="text"
              spellcheck="false"
              :placeholder="draft.vision.standaloneVision ? '必填，例如：gpt-4o / qwen-vl-max' : '留空则直接用主模型名'"
              :disabled="busy"
            />
          </label>
          <template v-if="draft.vision.standaloneVision">
            <div class="preset-pair">
              <label class="preset-field">
                <span>视觉服务协议</span>
                <select v-model="draft.vision.visionApiProtocol" :disabled="busy">
                  <option v-for="item in PROTOCOL_CHOICES" :key="item" :value="item">{{ item }}</option>
                </select>
              </label>
              <label class="preset-field">
                <span>视觉接口地址</span>
                <input v-model="draft.vision.visionBaseUrl" type="text" spellcheck="false" placeholder="https://…/v1" :disabled="busy" />
              </label>
            </div>
            <label class="preset-field">
              <span>视觉 API Key</span>
              <input
                v-model="draft.vision.visionApiKey"
                type="password"
                spellcheck="false"
                autocomplete="off"
                :placeholder="visionKeyHint"
                :disabled="busy || draft.vision.clearVisionApiKey"
              />
            </label>
            <button
              v-if="rules?.visionKeyStored"
              type="button"
              class="text-button"
              :aria-pressed="draft.vision.clearVisionApiKey"
              :disabled="busy"
              @click="draft.vision.clearVisionApiKey = !draft.vision.clearVisionApiKey"
            >
              {{ draft.vision.clearVisionApiKey ? "不再清除，改用新密钥" : "清除这份预设已保存的视觉密钥" }}
            </button>
          </template>
        </template>
      </fieldset>

      <fieldset>
        <legend>子代理</legend>
        <label class="preset-field">
          <span>子代理怎么用模型</span>
          <select :value="draft.subagent.mode" :disabled="busy" @change="pickSubagentMode">
            <option v-for="choice in SUBAGENT_MODE_CHOICES" :key="choice.value" :value="choice.value">
              {{ choice.label }}
            </option>
          </select>
        </label>
        <p class="preset-help">{{ subagentModeHint }}</p>

        <template v-if="draft.subagent.mode !== 'inherit'">
          <template v-if="draft.subagent.mode === 'independent'">
            <div class="preset-pair">
              <label class="preset-field">
                <span>子代理服务商</span>
                <select :value="draft.subagent.providerId" :disabled="busy || !providers.length" @change="pickSubagentProvider">
                  <option v-if="!providers.length" value="">没有读到服务商列表</option>
                  <option v-for="item in providers" :key="item.id" :value="item.id">{{ item.label }}</option>
                </select>
              </label>
              <label class="preset-field">
                <span>子代理协议</span>
                <select v-model="draft.subagent.protocol" :disabled="busy" @change="subagentProtocolTouched = true">
                <option v-for="item in PROTOCOL_CHOICES" :key="item" :value="item">{{ item }}</option>
                </select>
              </label>
            </div>
            <label class="preset-field">
              <span>子代理接口地址</span>
              <input v-model="draft.subagent.baseUrl" type="text" spellcheck="false" placeholder="https://…/v1" :disabled="busy" />
            </label>
            <label class="preset-field">
              <span>子代理 API Key</span>
              <input
                v-model="draft.subagent.apiKey"
                type="password"
                spellcheck="false"
                autocomplete="off"
                :placeholder="subagentKeyHint"
                :disabled="busy || draft.subagent.clearApiKey"
              />
            </label>
            <button
              v-if="rules?.subagentKeyStored"
              type="button"
              class="text-button"
              :aria-pressed="draft.subagent.clearApiKey"
              :disabled="busy"
              @click="draft.subagent.clearApiKey = !draft.subagent.clearApiKey"
            >
              {{ draft.subagent.clearApiKey ? "不再清除，改用新密钥" : "清除这份预设已保存的子代理密钥" }}
            </button>
          </template>

          <label class="preset-field">
            <span>子模型名</span>
            <input v-model="draft.subagent.model" type="text" spellcheck="false" placeholder="例如：deepseek-v4.1-flash" :disabled="busy" />
          </label>
          <div v-if="readDraftCandidates" class="preset-candidates">
            <button type="button" class="text-button" :disabled="busy || readingCandidates" @click="readSubagentCandidates">
              {{ readingCandidates ? "读取子代理候选中…" : "读取子代理候选" }}
            </button>
            <p class="preset-help">按这份预设的{{ draft.subagent.mode === 'shared_service' ? '主服务连接' : '子代理独立连接' }}读取，不改当前生效配置。</p>
            <p v-if="subagentCandidates && !subagentCandidates.available" class="preset-error" role="status">{{ subagentCandidates.reason }}</p>
            <ul v-if="subagentCandidates?.available" class="preset-candidate-list" aria-label="子代理候选模型">
              <li v-for="model in subagentCandidates.models" :key="model">
                <span>{{ model }}</span>
                <button type="button" class="text-button" :disabled="busy" @click="pickSubagentCandidate(model)">选入预设</button>
              </li>
            </ul>
            <p v-if="candidateNotice" class="preset-help" role="status">{{ candidateNotice }}</p>
          </div>
          <div class="preset-pair">
            <label class="preset-field">
              <span>子模型思考模式</span>
              <select v-model="draft.subagent.chatThinkingMode" :disabled="busy">
                <option v-for="choice in THINKING_MODE_CHOICES" :key="choice.value" :value="choice.value">
                  {{ choice.label }}
                </option>
              </select>
            </label>
            <label class="preset-field">
              <span>子模型思考强度</span>
              <select v-model="draft.subagent.chatReasoningEffort" :disabled="busy">
                <option v-for="choice in REASONING_EFFORT_CHOICES" :key="choice.value" :value="choice.value">
                  {{ choice.label }}
                </option>
              </select>
            </label>
          </div>
          <div class="preset-pair">
            <label class="preset-field">
              <span>子模型最大输出 Token</span>
              <input v-model.number="draft.subagent.chatMaxOutputTokens" type="number" min="0" :max="MAX_OUTPUT_TOKEN_LIMIT" step="256" :disabled="busy" />
            </label>
            <label class="preset-field">
              <span>子模型请求超时（秒）</span>
              <input v-model.number="draft.subagent.timeoutSeconds" type="number" :min="TIMEOUT_SECONDS_LIMIT.min" :max="TIMEOUT_SECONDS_LIMIT.max" step="5" :disabled="busy" />
            </label>
          </div>
          <p class="preset-help">
            换了子代理的接口地址，已保存的子代理密钥不会跟着走，需要重新填一次。
          </p>
        </template>
      </fieldset>

      <button
        v-if="current && !editing"
        type="button"
        class="text-button preset-prefill"
        :disabled="busy"
        @click="prefillFromCurrent"
      >
        用当前生效配置预填连接与模型
      </button>
      <p v-if="current && !editing" class="preset-help">
        只填地址、模型和生成参数；密钥不会从当前配置里带过来，需要在这里重新填一次。
      </p>

      <p v-if="error" class="preset-error" role="alert">{{ error }}</p>
      <p v-else-if="problem" class="preset-help">{{ problem }}</p>

      <div v-if="testDraft" class="preset-test-bar">
        <div class="preset-actions">
          <button type="button" class="text-button" :disabled="busy || Boolean(testingTarget)" @click="runTest('main')">
            {{ testingTarget === "main" ? "测试主模型中…" : "测试主模型" }}
          </button>
          <button
            type="button"
            class="text-button"
            :disabled="busy || Boolean(testingTarget) || !draft.vision.useForVision"
            @click="runTest('vision')"
          >
            {{ testingTarget === "vision" ? "测试视觉中…" : "测试视觉" }}
          </button>
          <button type="button" class="text-button" :disabled="busy || Boolean(testingTarget)" @click="runTest('subagent')">
            {{ testingTarget === "subagent" ? "测试子代理中…" : "测试子代理" }}
          </button>
        </div>
        <p v-if="testNotice" :class="testOk ? 'preset-help' : 'preset-error'" role="status">{{ testNotice }}</p>
      </div>

      <footer>
        <span class="preset-help">保存后直接生效；在途运行保持原模型。</span>
        <span class="preset-actions">
          <button type="button" class="text-button" :disabled="busy" @click="close">取消</button>
          <button type="button" class="primary-button" :disabled="!canSave" @click="submit">
            {{ busy ? "保存中…" : editing ? "保存修改" : "保存预设" }}
          </button>
        </span>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
/* Native top-layer modal: never translucent over the desk behind it. */
.preset-editor {
  width: min(560px, calc(100vw - 32px));
  max-height: calc(100dvh - 32px);
  overflow: auto;
  margin: auto;
  padding: 24px;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--surface);
  color: var(--text);
  box-shadow: 0 20px 70px var(--shadow);
}
.preset-editor::backdrop {
  background: var(--backdrop);
  backdrop-filter: blur(3px);
}
.preset-candidate-list {
  list-style: none;
  padding: 0;
  margin: 8px 0 12px;
  max-height: 200px;
  overflow: auto;
}
.preset-candidate-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 0;
  border-bottom: 1px solid var(--line);
}
.preset-candidate-list li span {
  min-width: 0;
  overflow-wrap: anywhere;
}
.preset-candidate-list button { flex-shrink: 0; }
.preset-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.preset-heading h2 {
  font-size: 19px;
  margin: 0 0 7px;
}
.preset-heading p {
  font-size: 12px;
  line-height: 1.7;
  margin: 0;
  color: var(--muted);
}
.preset-editor fieldset {
  border: 0;
  padding: 0;
  margin: 22px 0 0;
  min-width: 0;
}
.preset-editor legend {
  font-size: 13px;
  color: var(--secondary);
  margin-bottom: 10px;
  padding: 0;
}
.preset-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
  font-size: 12px;
  color: var(--secondary);
}
.preset-field :is(input, select) {
  width: 100%;
  min-width: 0;
  font: inherit;
  font-size: 13px;
  color: var(--text);
  background: var(--soft);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 9px 11px;
}
.preset-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.preset-help {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.8;
  margin: 8px 0 0;
}
.preset-prefill {
  margin-top: 18px;
}
.preset-check {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 13px;
  color: var(--text);
  cursor: pointer;
}
.preset-test-bar {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.preset-error {
  color: var(--danger);
  font-size: 12px;
  line-height: 1.8;
  margin: 12px 0 0;
}
.preset-editor footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 20px;
}
.preset-editor footer .preset-help {
  margin: 0;
}
.preset-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  flex: none;
}
.preset-editor :is(input, select):focus-visible,
.preset-editor button:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
}
@media (max-width: 480px) {
  .preset-editor {
    padding: 18px;
  }
  .preset-pair {
    grid-template-columns: minmax(0, 1fr);
    gap: 0;
  }
}
</style>
