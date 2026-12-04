<!--
  模型设置页：一处改默认配置，一处套用已存好的组合。
  逐会话覆盖留在输入框下沿，这里不重复提供第二种改法。
-->
<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from "vue";
import type { SettingsData } from "../data";
import {
  MAX_OUTPUT_TOKEN_LIMIT,
  PROTOCOL_CHOICES,
  REASONING_EFFORT_CHOICES,
  THINKING_MODE_CHOICES,
  TIMEOUT_SECONDS_LIMIT,
  SUBAGENT_MODE_CHOICES,
  applyPreset,
  blankSubagentDraft,
  blankVisionDraft,
  clampGeneration,
  createPreset,
  defaultConfigRows,
  deletePreset,
  generationDiffers,
  modelReasonLabel,
  pickProviderConnectionDraft,
  presetDraftPayload,
  readCandidates,
  readModelService,
  saveChatModel,
  saveGeneration,
  saveMainConnection,
  saveModelPatch,
  savePresetFromCurrent,
  saveSubagentModel,
  saveVisionModel,
  saveVisionSettings,
  testModelConnection,
  subagentBody,
  subagentDraftProblem,
  subagentModelDraft,
  updatePreset,
  visionDraftProblem,
  type ModelPatchDraft,
  type CandidateResult,
  type GenerationDraft,
  type MainConnectionDraft,
  type ModelSummary,
  type ModelTestTarget,
  type PresetDraft,
  type PresetDraftRules,
  type PresetView,
  type ProviderView,
  type SubagentDraft,
  type VisionDraft,
  type VisionDraftRules,
} from "../model";
import PresetEditor from "./PresetEditor.vue";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
}>();

const summary = ref<ModelSummary | null>(null);
const loading = ref(false);
const error = ref("");
const notice = ref("");
const busy = ref("");
const thinkingDraft = ref("");
const effortDraft = ref("");
const maxTokensDraft = ref(0);
const timeoutDraft = ref<number>(TIMEOUT_SECONDS_LIMIT.max);
const presetNameDraft = ref("");
const deleteTarget = ref("");
const candidates = ref<CandidateResult | null>(null);
const candidateTarget = ref<"" | ModelTestTarget>("");
const presetEditorOpen = ref(false);
const presetEditorError = ref("");
const presetEditing = ref<PresetView | null>(null);
const mainConnOpen = ref(false);
const mainConn = ref<MainConnectionDraft>({
  providerId: "",
  protocol: "openai",
  baseUrl: "",
  chatModel: "",
  apiKey: "",
  clearApiKey: false,
});
const mainConnAutoUrl = ref("");
const mainConnProtocolTouched = ref(true);
const visionConnOpen = ref(false);
const visionForm = ref<VisionDraft>(blankVisionDraft());
const subagentForm = ref<SubagentDraft>(blankSubagentDraft(null));
const subagentConnOpen = ref(false);
const subagentAutoUrl = ref("");
const subagentProtocolTouched = ref(true);
// Quick and expanded editors change the same model, not two competing drafts.
const chatDraft = computed({ get: () => mainConn.value.chatModel, set: (value: string) => { mainConn.value.chatModel = value; } });
const visionDraft = computed({ get: () => visionForm.value.visionModel, set: (value: string) => { visionForm.value.visionModel = value; } });
const locked = computed(() => Boolean(busy.value) || loading.value);
let scopeEpoch = 0;
let readEpoch = 0;

type ModelSection = "main" | "mainConn" | "generation" | "vision" | "visionConn" | "subagent" | "subagentModel";

const ready = computed(() => props.connected && props.data !== null);
const view = computed(() => (summary.value?.available ? summary.value : null));
const rows = computed(() => (view.value ? defaultConfigRows(view.value) : []));
const presets = computed(() => view.value?.presets ?? []);
const activePresetName = computed(
  () => presets.value.find((preset) => preset.active)?.name ?? "",
);
const chatDirty = computed(() => Boolean(view.value) && chatDraft.value.trim() !== view.value!.chatModel);
const visionDirty = computed(
  () => Boolean(view.value) && visionDraft.value.trim() !== view.value!.visionModel,
);
const generationDraft = computed<GenerationDraft>(() => ({
  chatThinkingMode: thinkingDraft.value,
  chatReasoningEffort: effortDraft.value,
  chatMaxOutputTokens: Number(maxTokensDraft.value) || 0,
  timeoutSeconds: Number(timeoutDraft.value) || TIMEOUT_SECONDS_LIMIT.max,
}));
const generationDirty = computed(
  () => Boolean(view.value) && generationDiffers(view.value!, generationDraft.value),
);
const mainConnectionDirty = computed(() => Boolean(view.value) && mainConnDiffers(view.value!, mainConn.value));
const visionConnectionDirty = computed(() => Boolean(view.value) && visionConnDiffers(view.value!, visionForm.value));
const subagentDirty = computed(() => Boolean(view.value) && subagentDiffers(view.value!, subagentForm.value));
const dirtySections = computed(() => {
  const items: string[] = [];
  if (chatDirty.value) items.push("主模型");
  if (mainConnectionDirty.value) items.push("主连接");
  if (generationDirty.value) items.push("思考与预算");
  if (visionDirty.value && view.value?.useForVision) items.push("视觉模型");
  if (visionConnectionDirty.value) items.push("视觉配置");
  if (subagentDirty.value) items.push("子代理");
  return items;
});
const canSavePreset = computed(() => presetNameDraft.value.trim().length > 0);
/** Editing keeps the preset's own secret only while its connection is unchanged. */
const presetRules = computed<PresetDraftRules>(() => {
  const target = presetEditing.value;
  if (!target) return { keyStored: false };
  const sub = target.subagent;
  return {
    keyStored: target.hasApiKey,
    originalBaseUrl: target.baseUrl,
    originalProtocol: target.protocol,
    visionKeyStored: target.hasVisionApiKey,
    originalVisionBaseUrl: target.visionBaseUrl,
    originalVisionProtocol: target.visionApiProtocol,
    // The subagent connection keeps its own secret and its own address.
    subagentKeyStored: Boolean(sub && sub.mode === "independent" && sub.hasApiKey),
    subagentOriginalBaseUrl: sub?.baseUrl ?? "",
    subagentOriginalProtocol: sub?.protocol ?? "",
  };
});
const activeVisionRules = computed<VisionDraftRules>(() => ({
  visionKeyStored: Boolean(view.value?.hasVisionApiKey),
  originalVisionBaseUrl: view.value?.visionBaseUrl ?? "",
  originalVisionProtocol: view.value?.visionApiProtocol ?? "",
}));
const activeVisionProblem = computed(() =>
  visionDraftProblem(visionForm.value, activeVisionRules.value),
);
const presetSaving = computed(() => busy.value === "preset-create" || busy.value === "preset-edit");
const activeSubagentRules = computed<PresetDraftRules>(() => ({
  subagentKeyStored: view.value?.subagent?.mode === "independent" && view.value.subagent.hasApiKey,
  subagentOriginalBaseUrl: view.value?.subagent?.baseUrl ?? "",
  subagentOriginalProtocol: view.value?.subagent?.protocol ?? "",
}));
const activeSubagentProblem = computed(() => subagentDraftProblem(
  subagentForm.value, providerOf(subagentForm.value.providerId), activeSubagentRules.value,
));

function subagentDiffers(prev: ModelSummary, draft: SubagentDraft, withoutModel = false): boolean {
  const stored = subagentBody(blankSubagentDraft(prev.subagent, prev.providers));
  const current = subagentBody(draft);
  if (withoutModel) { delete stored.model; delete current.model; }
  return JSON.stringify(stored) !== JSON.stringify(current);
}

function mainConnDiffers(prev: ModelSummary, draft: MainConnectionDraft): boolean {
  return (
    draft.providerId !== prev.providerId ||
    (draft.protocol || "openai") !== (prev.protocol || "openai") ||
    draft.baseUrl.trim() !== prev.baseUrl ||
    draft.apiKey.trim().length > 0 ||
    draft.clearApiKey
  );
}

function visionConnDiffers(prev: ModelSummary, draft: VisionDraft): boolean {
  return (
    draft.useForVision !== prev.useForVision ||
    draft.standaloneVision !== prev.standaloneVision ||
    (draft.visionApiProtocol || "openai") !== (prev.visionApiProtocol || "openai") ||
    draft.visionBaseUrl.trim() !== prev.visionBaseUrl ||
    draft.visionApiKey.trim().length > 0 ||
    draft.clearVisionApiKey
  );
}

/**
 * Synchronize backend snapshot without overwriting unsaved edits in other sections.
 * Only initial load, manual reload, preset apply, or the sections actually saved are reset.
 */
function syncDrafts(
  next: ModelSummary,
  options: { resetAll?: boolean; resetSections?: ModelSection[] } = {},
) {
  const prev = view.value;
  const reset = new Set<ModelSection>(options.resetSections ?? []);
  const forceAll = options.resetAll === true || !prev;

  const mainWasDirty = prev ? chatDraft.value.trim() !== prev.chatModel : false;
  const genWasDirty = prev ? generationDiffers(prev, generationDraft.value) : false;
  const visionWasDirty = prev ? visionDraft.value.trim() !== prev.visionModel : false;
  const mainConnWasDirty = prev ? mainConnDiffers(prev, mainConn.value) : false;
  const visionConnWasDirty = prev ? visionConnDiffers(prev, visionForm.value) : false;
  const subagentWasDirty = prev ? subagentDiffers(prev, subagentForm.value) : false;
  const chatModel = forceAll || reset.has("main") || !mainWasDirty ? next.chatModel : chatDraft.value;
  const visionModel = forceAll || reset.has("vision") || !visionWasDirty ? next.visionModel : visionDraft.value;

  summary.value = next;
  if (!next.available) return;

  if (forceAll || reset.has("generation") || !genWasDirty) {
    thinkingDraft.value = next.chatThinkingMode;
    effortDraft.value = next.chatReasoningEffort;
    maxTokensDraft.value = next.chatMaxOutputTokens ?? 0;
    timeoutDraft.value = next.timeoutSeconds ?? TIMEOUT_SECONDS_LIMIT.max;
  }
  if (forceAll || reset.has("mainConn") || !mainConnWasDirty) {
    mainConn.value = {
      providerId: next.providerId,
      protocol: next.protocol || "openai",
      baseUrl: next.baseUrl,
      chatModel,
      apiKey: "",
      clearApiKey: false,
    };
    mainConnAutoUrl.value = "";
    mainConnProtocolTouched.value = true;
  }
  if (forceAll || reset.has("visionConn") || !visionConnWasDirty) {
    visionForm.value = { ...blankVisionDraft(next), visionModel };
  }
  if (forceAll || reset.has("subagent") || !subagentWasDirty) {
    subagentForm.value = blankSubagentDraft(next.subagent, next.providers);
    subagentAutoUrl.value = "";
    subagentProtocolTouched.value = true;
  } else if (reset.has("subagentModel")) {
    // A model-only save must not discard pending service/key/parameter edits.
    subagentForm.value.model = next.subagent?.mode === "inherit" ? "" : next.subagent?.model ?? "";
  }
  chatDraft.value = chatModel;
  visionDraft.value = visionModel;
}

async function load(options: { resetAll?: boolean; resetSections?: ModelSection[] } = { resetAll: true }) {
  const data = props.data;
  if (!data || !props.connected) return;
  const scope = scopeEpoch;
  const request = ++readEpoch;
  loading.value = true;
  error.value = "";
  try {
    const next = await readModelService(data);
    if (scope !== scopeEpoch || request !== readEpoch) return;
    if (next.available) syncDrafts(next, options);
    else {
      // A refresh failure is not permission to discard the still-editable draft.
      if (!view.value) summary.value = next;
      error.value = next.reason;
    }
  } catch (failure) {
    if (scope !== scopeEpoch || request !== readEpoch) return;
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    if (scope === scopeEpoch && request === readEpoch) loading.value = false;
  }
}

async function write(
  kind: string,
  run: () => Promise<{ ok: boolean; message: string }>,
  options: { after?: () => void; resetAll?: boolean; resetSections?: ModelSection[] } = {},
) {
  if (!props.data || locked.value) return;
  const scope = scopeEpoch;
  busy.value = kind;
  error.value = "";
  notice.value = "";
  try {
    const receipt = await run();
    if (scope !== scopeEpoch) return;
    if (receipt.ok) {
      notice.value = receipt.message;
      options.after?.();
      if (options.resetAll || options.resetSections?.some((section) => section === "mainConn" || section === "visionConn" || section === "subagent")) {
        candidateTarget.value = "";
        candidates.value = null;
      }
      await load({ resetAll: options.resetAll, resetSections: options.resetSections ?? [] });
    } else {
      error.value = modelReasonLabel(receipt.message) || receipt.message;
    }
  } catch (failure) {
    if (scope !== scopeEpoch) return;
    error.value = modelReasonLabel(failure instanceof Error ? failure.message : String(failure ?? "")) ||
      "写入失败。";
  } finally {
    if (scope === scopeEpoch) busy.value = "";
  }
}

function applyPresetRow(preset: PresetView) {
  if (!props.data) return;
  void write(`preset:${preset.id}`, () => applyPreset(props.data as SettingsData, preset.id), { resetAll: true });
}

function saveMain() {
  if (!props.data || !chatDirty.value) return;
  void write("main", () => saveChatModel(props.data as SettingsData, chatDraft.value), {
    resetSections: ["main"],
  });
}

function toggleMainConn() {
  mainConnOpen.value = !mainConnOpen.value;
}

function pickMainProvider(event: Event) {
  const id = (event.target as HTMLSelectElement).value;
  const next = providerOf(id);
  const updated = pickProviderConnectionDraft(
    {
      providerId: mainConn.value.providerId,
      protocol: mainConn.value.protocol,
      baseUrl: mainConn.value.baseUrl,
    },
    next,
    id,
    { autoBaseUrl: mainConnAutoUrl.value, protocolTouched: mainConnProtocolTouched.value },
  );
  mainConn.value.providerId = updated.providerId;
  mainConn.value.protocol = updated.protocol;
  mainConn.value.baseUrl = updated.baseUrl;
  mainConnAutoUrl.value = updated.autoBaseUrl;
}

function saveMainConn() {
  if (!props.data) return;
  void write(
    "main-conn",
    () => saveMainConnection(props.data as SettingsData, mainConn.value),
    {
      resetSections: ["main", "mainConn"],
      after: () => {
        mainConnOpen.value = false;
      },
    },
  );
}

function saveVision() {
  if (!props.data || !visionDirty.value) return;
  void write("vision", () => saveVisionModel(props.data as SettingsData, visionDraft.value), {
    resetSections: ["vision"],
  });
}

function toggleVisionConn() {
  visionConnOpen.value = !visionConnOpen.value;
}

function saveVisionConn() {
  if (!props.data || activeVisionProblem.value) return;
  void write(
    "vision-conn",
    () => saveVisionSettings(props.data as SettingsData, visionForm.value, activeVisionRules.value),
    {
      resetSections: ["vision", "visionConn"],
      after: () => {
        visionConnOpen.value = false;
      },
    },
  );
}

function testActive(target: ModelTestTarget) {
  if (!props.data) return;
  void write(`test:${target}`, () => testModelConnection(props.data as SettingsData, target), { resetSections: [] });
}

function pickSubagentProvider(event: Event) {
  const id = (event.target as HTMLSelectElement).value;
  const updated = pickProviderConnectionDraft(subagentForm.value, providerOf(id), id, {
    autoBaseUrl: subagentAutoUrl.value, protocolTouched: subagentProtocolTouched.value,
  });
  Object.assign(subagentForm.value, { providerId: updated.providerId, protocol: updated.protocol, baseUrl: updated.baseUrl });
  subagentAutoUrl.value = updated.autoBaseUrl;
}

function saveSubagent() {
  if (!props.data || activeSubagentProblem.value) return;
  void write("subagent", () => saveModelPatch(props.data as SettingsData, { subagent: { ...subagentForm.value } },
    activeVisionRules.value, activeSubagentRules.value, providerOf(subagentForm.value.providerId)), { resetSections: ["subagent"] });
}

function saveGenerationSettings() {
  if (!props.data || !generationDirty.value) return;
  void write(
    "generation",
    () => saveGeneration(props.data as SettingsData, clampGeneration(generationDraft.value)),
    { resetSections: ["generation"] },
  );
}

function saveAllDirty() {
  if (!props.data || !dirtySections.value.length) return;
  const patch: ModelPatchDraft = {};
  const resetSections: ModelSection[] = [];
  if (mainConnectionDirty.value) {
    patch.mainConnection = { ...mainConn.value };
    resetSections.push("main", "mainConn");
  }
  if (chatDirty.value) {
    patch.chatModel = chatDraft.value;
    resetSections.push("main");
  }
  if (generationDirty.value) {
    patch.generation = clampGeneration(generationDraft.value);
    resetSections.push("generation");
  }
  if (visionDirty.value && view.value?.useForVision) {
    patch.visionModel = visionDraft.value;
    resetSections.push("vision");
  }
  if (visionConnectionDirty.value) {
    patch.visionSettings = { ...visionForm.value };
    resetSections.push("vision", "visionConn");
  }
  if (subagentDirty.value) {
    patch.subagent = { ...subagentForm.value };
    resetSections.push("subagent");
  }
  void write("save-all", () => saveModelPatch(props.data as SettingsData, patch, activeVisionRules.value,
    activeSubagentRules.value, providerOf(subagentForm.value.providerId)), { resetSections });
}

function savePresetRow() {
  if (!props.data || !canSavePreset.value) return;
  void write(
    "preset-new",
    () => savePresetFromCurrent(props.data as SettingsData, presetNameDraft.value),
    {
      resetSections: [],
      after: () => {
        presetNameDraft.value = "";
      },
    },
  );
}

function providerOf(providerId: string): ProviderView | null {
  return view.value?.providers.find((item) => item.id === providerId) ?? null;
}

function openPresetEditor() {
  if (!props.data || busy.value) return;
  deleteTarget.value = "";
  presetEditorError.value = "";
  presetEditing.value = null;
  presetEditorOpen.value = true;
}

function editPresetRow(preset: PresetView) {
  if (!props.data || busy.value) return;
  deleteTarget.value = "";
  presetEditorError.value = "";
  presetEditing.value = preset;
  presetEditorOpen.value = true;
}

function closePresetEditor() {
  if (presetSaving.value) return;
  presetEditorOpen.value = false;
  presetEditorError.value = "";
  presetEditing.value = null;
}

/**
 * A dialog save reports inside the dialog; the page keeps its own notice line.
 * The same card serves both paths — without an `editing` preset it creates a new
 * one, with it the body is keyed by `presetId` and updates that preset only.
 */
async function savePresetDraft(draft: PresetDraft) {
  if (!props.data || locked.value) return;
  const scope = scopeEpoch;
  const editing = presetEditing.value;
  busy.value = editing ? "preset-edit" : "preset-create";
  presetEditorError.value = "";
  try {
    const data = props.data as SettingsData;
    const mainProvider = providerOf(draft.providerId);
    const subProvider = providerOf(draft.subagent.providerId);
    const receipt = editing
      ? await updatePreset(data, editing.id, draft, mainProvider, presetRules.value, subProvider)
      : await createPreset(data, draft, mainProvider, subProvider);
    if (scope !== scopeEpoch) return;
    if (receipt.ok) {
      presetEditorOpen.value = false;
      presetEditing.value = null;
      const presetId = receipt.presetId || editing?.id;
      busy.value = "preset-apply-saved";
      error.value = "";
      notice.value = "预设已保存，正在套用……";
      let applied = false;
      try {
        if (!presetId) throw new Error("保存回执缺少预设编号，请在预设列表确认后手动套用。");
        const application = await applyPreset(data, presetId);
        if (scope !== scopeEpoch) return;
        applied = application.ok;
        if (!applied) error.value = `预设已保存，但未确认套用成功：${modelReasonLabel(application.message) || application.message}`;
        notice.value = applied ? "预设已保存并套用，当前配置已切换。" : "预设已保存，未确认套用成功。";
      } catch (failure) {
        if (scope !== scopeEpoch) return;
        error.value = `预设已保存，但未确认套用成功：${failure instanceof Error ? failure.message : String(failure ?? "")}`;
        notice.value = "预设已保存，请先确认当前配置；不要重复创建。";
      }
      const applicationError = error.value;
      await load({ resetAll: applied, resetSections: [] });
      if (scope !== scopeEpoch) return;
      if (applicationError) error.value = [applicationError, error.value].filter(Boolean).join("；");
    } else {
      presetEditorError.value = modelReasonLabel(receipt.message) || receipt.message;
    }
  } catch (failure) {
    if (scope !== scopeEpoch) return;
    presetEditorError.value =
      modelReasonLabel(failure instanceof Error ? failure.message : String(failure ?? "")) ||
      "保存预设失败。";
  } finally {
    if (scope === scopeEpoch) busy.value = "";
  }
}

async function testPresetDraft(target: ModelTestTarget, draft: PresetDraft) {
  if (!props.data) return { ok: false, message: "未连接后端。" };
  const editingId = presetEditing.value?.id ?? "";
  try {
    const receipt = await testModelConnection(props.data, target, {
      presetId: editingId || undefined,
      payload: presetDraftPayload(draft, editingId),
    });
    return {
      ok: receipt.ok,
      message: receipt.ok ? receipt.message : modelReasonLabel(receipt.message) || receipt.message,
    };
  } catch (failure) {
    return {
      ok: false,
      message:
        modelReasonLabel(failure instanceof Error ? failure.message : String(failure ?? "")) ||
        "连接测试失败。",
    };
  }
}

async function readDraftCandidates(target: ModelTestTarget, draft: PresetDraft): Promise<CandidateResult> {
  if (!props.data || !props.connected) return { available: false, models: [], reason: "未连接后端。" };
  const scope = scopeEpoch;
  const editingId = presetEditing.value?.id ?? "";
  const result = await readCandidates(props.data, target, {
    presetId: editingId || undefined, payload: presetDraftPayload(draft, editingId),
  });
  if (scope !== scopeEpoch) return { available: false, models: [], reason: "连接已切换，请重新读取候选。" };
  return result;
}

function askDelete(preset: PresetView) {
  deleteTarget.value = preset.id;
}

function confirmDelete(preset: PresetView) {
  if (!props.data) return;
  void write(
    `delete:${preset.id}`,
    () => deletePreset(props.data as SettingsData, preset.id),
    {
      resetSections: [],
      after: () => {
        deleteTarget.value = "";
      },
    },
  );
}

async function probeCandidates(target: ModelTestTarget) {
  if (!props.data || locked.value) return;
  const scope = scopeEpoch;
  const data = props.data;
  busy.value = `probe:${target}`;
  candidateTarget.value = target;
  candidates.value = null;
  try {
    const result = await readCandidates(data, target);
    if (scope === scopeEpoch) candidates.value = result;
  } finally {
    if (scope === scopeEpoch) busy.value = "";
  }
}

function pickCandidate(model: string) {
  if (!props.data || locked.value) return;
  const target = candidateTarget.value;
  if (target === "main") {
    chatDraft.value = model;
    void write(
      `candidate:${model}`,
      () => saveChatModel(props.data as SettingsData, model),
      {
        resetSections: ["main"],
        after: () => {
          candidateTarget.value = "";
          candidates.value = null;
        },
      },
    );
    return;
  }
  if (target === "vision") {
    visionDraft.value = model;
    void write(
      `candidate:${model}`,
      () => saveVisionModel(props.data as SettingsData, model),
      {
        resetSections: ["vision"],
        after: () => {
          candidateTarget.value = "";
          candidates.value = null;
        },
      },
    );
    return;
  }
  if (target === "subagent") saveSubagentName(model);
}

function saveSubagentName(model = subagentForm.value.model) {
  if (!props.data || locked.value || !view.value || !model.trim()) return;
  if (view.value.subagent?.mode !== "inherit" && model.trim() === view.value.subagent?.model) return;
  const saved = view.value;
  const draftWasClean = !subagentDiffers(saved, subagentForm.value, true);
  if (draftWasClean) subagentForm.value = subagentModelDraft(saved, model);
  else {
    subagentForm.value.model = model;
    if (subagentForm.value.mode === "inherit") subagentForm.value.mode = "shared_service";
  }
  void write(`candidate:${model}`, () => saveSubagentModel(props.data as SettingsData, saved, model), {
    resetSections: ["subagentModel"],
    after: () => { candidateTarget.value = ""; candidates.value = null; },
  });
}

watch([() => props.data, () => props.connected], () => {
  scopeEpoch += 1;
  readEpoch += 1;
  summary.value = null;
  busy.value = "";
  loading.value = false;
  error.value = "";
  notice.value = "";
  mainConnOpen.value = false;
  visionConnOpen.value = false;
  subagentConnOpen.value = false;
  subagentForm.value = blankSubagentDraft(null);
  candidateTarget.value = "";
  candidates.value = null;
  presetEditorOpen.value = false;
  presetEditing.value = null;
  presetNameDraft.value = "";
  deleteTarget.value = "";
  if (ready.value) void load({ resetAll: true });
}, { immediate: true, flush: "sync" });
onScopeDispose(() => { scopeEpoch += 1; readEpoch += 1; });
</script>

<template>
  <div class="model-page">
    <p v-if="!ready" class="state-block">未连接后端，模型配置不可用。</p>

    <template v-else>
      <div class="summary">
        <div class="summary-head">
          <h2>默认配置</h2>
          <button type="button" class="text-button" :disabled="locked" title="重新读取会放弃本页未保存的输入" @click="load({ resetAll: true })">
            {{ loading ? "读取中…" : "重新读取" }}
          </button>
        </div>
        <div v-if="rows.length" class="summary-grid">
          <div v-for="row in rows" :key="row.key" class="summary-cell" :data-tone="row.tone">
            <span class="summary-label">{{ row.label }}</span>
            <strong class="summary-value">{{ row.value }}</strong>
            <span class="summary-detail">{{ row.detail }}</span>
          </div>
        </div>
        <p v-else class="note" role="status">
          {{ loading ? "正在读取模型服务……" : error || "还没有读到模型配置。" }}
        </p>
        <p v-if="view" class="note">
          新会话默认用这套配置；某个工作会话想换，用输入框下沿的模型名单独指定。
          本页模型名修改后移开输入框即保存，候选点击即生效；服务连接和参数仍按各区保存。
        </p>
        <div v-if="view" class="field-actions">
          <button type="button" class="text-button" :disabled="locked" @click="testActive('main')">
            {{ busy === "test:main" ? "测试主模型中…" : "测试主模型连接" }}
          </button>
          <button
            type="button"
            class="text-button"
            :disabled="locked || !view.useForVision"
            @click="testActive('vision')"
          >
            {{ busy === "test:vision" ? "测试视觉中…" : "测试视觉连接" }}
          </button>
          <button type="button" class="text-button" :disabled="locked" @click="testActive('subagent')">
            {{ busy === "test:subagent" ? "测试子代理中…" : "测试子代理连接" }}
          </button>
        </div>
      </div>

      <p v-if="error && rows.length" class="write-line error" role="alert">{{ error }}</p>
      <p v-if="notice" class="write-line">{{ notice }}</p>
      <div v-if="view && dirtySections.length" class="unsaved-bar" role="status">
        <span class="note">未保存改动：{{ dirtySections.join("、") }}（保存其他项不会覆盖这里的输入）</span>
        <button type="button" class="mode-button primary" :disabled="locked" @click="saveAllDirty">
          {{ busy === "save-all" ? "保存中…" : "全部保存并生效" }}
        </button>
      </div>

      <section v-if="view" class="block">
        <header class="block-head">
          <h2>主模型 <span v-if="chatDirty || mainConnectionDirty" class="list-tag" data-tone="warn">未保存</span></h2>
          <span class="block-meta">{{ view.providerLabel }} · {{ view.protocol || "协议未填" }}</span>
        </header>
        <label class="field">
          <span class="field-label">模型名</span>
          <input v-model="chatDraft" type="text" spellcheck="false" :disabled="locked" @change="saveMain" />
        </label>
        <div class="field-actions">
          <button type="button" class="mode-button" :disabled="locked" @click="probeCandidates('main')">
            {{ busy === "probe:main" ? "读取中…" : "读取候选" }}
          </button>
          <button type="button" class="mode-button" :disabled="locked" @click="testActive('main')">
            {{ busy === "test:main" ? "测试中…" : "测试连接" }}
          </button>
          <button type="button" class="text-button" :disabled="locked" @click="toggleMainConn">
            {{ mainConnOpen ? "收起连接配置" : "修改服务商与密钥" }}
          </button>
        </div>
        <p class="note">
          地址 {{ view.baseUrl || "未填" }} · {{ view.hasApiKey ? "已保存密钥，保存时不回传密钥" : "没有密钥" }}
        </p>
        <div v-if="mainConnOpen" class="inline-editor">
          <div class="field-row">
            <label class="field">
              <span class="field-label">服务商</span>
              <select :value="mainConn.providerId" :disabled="locked || !view.providers.length" @change="pickMainProvider">
                <option v-for="item in view.providers" :key="item.id" :value="item.id">{{ item.label }}</option>
              </select>
            </label>
            <label class="field">
              <span class="field-label">协议</span>
              <select v-model="mainConn.protocol" :disabled="locked" @change="mainConnProtocolTouched = true">
                <option v-for="item in PROTOCOL_CHOICES" :key="item" :value="item">{{ item }}</option>
              </select>
            </label>
          </div>
          <div class="field-row">
            <label class="field">
              <span class="field-label">接口地址</span>
              <input v-model="mainConn.baseUrl" type="text" spellcheck="false" placeholder="https://…/v1" :disabled="locked" />
            </label>
            <label class="field">
              <span class="field-label">主模型名</span>
              <input v-model="mainConn.chatModel" type="text" spellcheck="false" :disabled="locked" @change="saveMain" />
            </label>
          </div>
          <label class="field">
            <span class="field-label">API Key（留空保留现有密钥）</span>
            <input
              v-model="mainConn.apiKey"
              type="password"
              spellcheck="false"
              autocomplete="off"
              :placeholder="view.hasApiKey && !mainConn.clearApiKey ? '留空保留现有密钥' : '填入新的 API Key'"
              :disabled="locked || mainConn.clearApiKey"
            />
          </label>
          <div class="field-actions">
            <button
              v-if="view.hasApiKey"
              type="button"
              class="text-button"
              :aria-pressed="mainConn.clearApiKey"
              :disabled="locked"
              @click="mainConn.clearApiKey = !mainConn.clearApiKey"
            >
              {{ mainConn.clearApiKey ? "不再清除密钥" : "清除已保存密钥" }}
            </button>
            <button
              type="button"
              class="mode-button primary"
              :disabled="locked || !mainConn.baseUrl.trim() || !mainConn.chatModel.trim()"
              @click="saveMainConn"
            >
              {{ busy === "main-conn" ? "保存中…" : "保存连接配置" }}
            </button>
          </div>
        </div>
      </section>

      <section v-if="view" class="block">
        <header class="block-head">
          <h2>思考与预算 <span v-if="generationDirty" class="list-tag" data-tone="warn">未保存</span></h2>
          <span class="block-meta">改完保存；工作会话仍可单独选模型</span>
        </header>
        <div class="field-row">
          <label class="field">
            <span class="field-label">思考模式</span>
            <select v-model="thinkingDraft" :disabled="locked">
              <option v-for="choice in THINKING_MODE_CHOICES" :key="choice.value" :value="choice.value">
                {{ choice.label }}
              </option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">思考强度</span>
            <select v-model="effortDraft" :disabled="locked">
              <option v-for="choice in REASONING_EFFORT_CHOICES" :key="choice.value" :value="choice.value">
                {{ choice.label }}
              </option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">最大输出 Token</span>
            <input
              v-model.number="maxTokensDraft"
              type="number"
              min="0"
              :max="MAX_OUTPUT_TOKEN_LIMIT"
              :disabled="locked"
            />
          </label>
          <label class="field">
            <span class="field-label">请求超时（秒）</span>
            <input
              v-model.number="timeoutDraft"
              type="number"
              :min="TIMEOUT_SECONDS_LIMIT.min"
              :max="TIMEOUT_SECONDS_LIMIT.max"
              :disabled="locked"
            />
          </label>
        </div>
        <div class="field-actions">
          <button
            type="button"
            class="mode-button primary"
            :disabled="!generationDirty || locked"
            @click="saveGenerationSettings"
          >
            {{ busy === "generation" ? "保存中…" : "保存思考与预算" }}
          </button>
        </div>
        <p class="note">
          最大输出填 0 表示用默认预算；越出范围的值后端会夹到边界，保存后这里显示实际生效的数。
          思考模式与强度不一样：后端不认识的值会让这次保存整体失败、一项都不改，这里会照实报错。
        </p>
      </section>

      <section v-if="view" class="block">
        <header class="block-head">
          <h2>视觉模型 <span v-if="visionDirty || visionConnectionDirty" class="list-tag" data-tone="warn">未保存</span></h2>
          <span class="block-meta">
            {{ !view.useForVision ? "未开启" : view.standaloneVision ? "独立服务" : "共用主模型服务" }}
          </span>
        </header>
        <label class="field">
          <span class="field-label">模型名</span>
          <input v-model="visionDraft" type="text" spellcheck="false" :disabled="locked || !view.useForVision" @change="saveVision" />
        </label>
        <div class="field-actions">
          <button
            type="button"
            class="mode-button"
            :disabled="locked || !view.useForVision"
            @click="probeCandidates('vision')"
          >
            {{ busy === "probe:vision" ? "读取中…" : "读取候选" }}
          </button>
          <button
            type="button"
            class="mode-button"
            :disabled="locked || !view.useForVision"
            @click="testActive('vision')"
          >
            {{ busy === "test:vision" ? "测试中…" : "测试视觉" }}
          </button>
          <button type="button" class="text-button" :disabled="locked" @click="toggleVisionConn">
            {{ visionConnOpen ? "收起视觉配置" : "修改视觉开关与服务" }}
          </button>
        </div>
        <p v-if="!view.useForVision" class="note">这套配置没有开启视觉模型，图片不会走视觉模型。</p>
        <p v-else-if="view.standaloneVision" class="note">
          独立的视觉服务：{{ view.visionBaseUrl || "地址未填" }} ·
          {{ view.hasVisionApiKey ? "已保存密钥" : "没有密钥" }}
        </p>
        <p v-else class="note">与主模型共用同一服务与密钥，只换模型名。</p>
        <div v-if="visionConnOpen" class="inline-editor">
          <label class="check-row">
            <input v-model="visionForm.useForVision" type="checkbox" :disabled="locked" />
            <span>启用视觉识别（看图 / 看屏幕）</span>
          </label>
          <template v-if="visionForm.useForVision">
            <label class="check-row">
              <input v-model="visionForm.standaloneVision" type="checkbox" :disabled="locked" />
              <span>使用独立视觉服务与密钥</span>
            </label>
            <label class="field">
              <span class="field-label">视觉模型名</span>
              <input v-model="visionForm.visionModel" type="text" spellcheck="false" :disabled="locked" @change="saveVision" />
            </label>
            <template v-if="visionForm.standaloneVision">
              <div class="field-row">
                <label class="field">
                  <span class="field-label">视觉协议</span>
                  <select v-model="visionForm.visionApiProtocol" :disabled="locked">
                    <option v-for="item in PROTOCOL_CHOICES" :key="item" :value="item">{{ item }}</option>
                  </select>
                </label>
                <label class="field">
                  <span class="field-label">视觉接口地址</span>
                  <input v-model="visionForm.visionBaseUrl" type="text" spellcheck="false" placeholder="https://…/v1" :disabled="locked" />
                </label>
              </div>
              <label class="field">
                <span class="field-label">视觉 API Key</span>
                <input
                  v-model="visionForm.visionApiKey"
                  type="password"
                  spellcheck="false"
                  autocomplete="off"
                  :placeholder="view.hasVisionApiKey && !visionForm.clearVisionApiKey ? '留空保留现有视觉密钥' : '填入视觉 API Key'"
                  :disabled="locked || visionForm.clearVisionApiKey"
                />
              </label>
            </template>
          </template>
          <p v-if="activeVisionProblem" class="note">{{ activeVisionProblem }}</p>
          <div class="field-actions">
            <button
              v-if="view.hasVisionApiKey && visionForm.useForVision && visionForm.standaloneVision"
              type="button"
              class="text-button"
              :aria-pressed="visionForm.clearVisionApiKey"
              :disabled="locked"
              @click="visionForm.clearVisionApiKey = !visionForm.clearVisionApiKey"
            >
              {{ visionForm.clearVisionApiKey ? "不再清除密钥" : "清除已保存视觉密钥" }}
            </button>
            <button
              type="button"
              class="mode-button primary"
              :disabled="locked || Boolean(activeVisionProblem)"
              @click="saveVisionConn"
            >
              {{ busy === "vision-conn" ? "保存中…" : "保存视觉配置" }}
            </button>
          </div>
        </div>
      </section>

      <section v-if="view" class="block" data-testid="subagent-settings">
        <header class="block-head">
          <h2>子代理模型 <span v-if="subagentDirty" class="list-tag" data-tone="warn">未保存</span></h2>
          <span class="block-meta">{{ view.subagent?.modeLabel || "未提供配置" }} · {{ view.subagent?.model || "模型未提供" }}</span>
        </header>
        <label class="field">
          <span class="field-label">子代理模式</span>
          <select v-model="subagentForm.mode" :disabled="locked">
            <option v-for="choice in SUBAGENT_MODE_CHOICES" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
          </select>
        </label>
        <p v-if="subagentForm.mode === 'inherit'" class="note">
          当前跟随主模型；从下方候选选择后，会立即切为「共用主模型服务」并保存独立的子模型名，不改变主模型。
        </p>
        <label v-else class="field">
          <span class="field-label">子模型名</span>
          <input v-model="subagentForm.model" type="text" spellcheck="false" :disabled="locked" @change="saveSubagentName()" />
        </label>
        <div class="field-actions">
          <button type="button" class="mode-button" :disabled="locked" @click="probeCandidates('subagent')">
            {{ busy === "probe:subagent" ? "读取中…" : "读取子代理候选" }}
          </button>
          <button type="button" class="mode-button" :disabled="locked" @click="testActive('subagent')">测试子代理连接</button>
          <button type="button" class="text-button" :disabled="locked" @click="subagentConnOpen = !subagentConnOpen">
            {{ subagentConnOpen ? "收起子代理配置" : "修改子代理服务与参数" }}
          </button>
          <button type="button" class="mode-button primary" :disabled="locked || !subagentDirty || Boolean(activeSubagentProblem)" @click="saveSubagent">
            {{ busy === "subagent" ? "保存中…" : "保存子代理配置" }}
          </button>
        </div>
        <p class="note">候选与连接测试使用当前已生效的子代理服务；修改模式、地址或密钥后，请先保存子代理配置，再读取该服务候选。</p>
        <div v-if="subagentConnOpen && subagentForm.mode !== 'inherit'" class="inline-editor">
          <template v-if="subagentForm.mode === 'independent'">
            <div class="field-row">
              <label class="field">
                <span class="field-label">子代理服务商</span>
                <select :value="subagentForm.providerId" :disabled="locked" @change="pickSubagentProvider">
                  <option v-for="item in view.providers" :key="item.id" :value="item.id">{{ item.label }}</option>
                </select>
              </label>
              <label class="field">
                <span class="field-label">子代理协议</span>
                <select v-model="subagentForm.protocol" :disabled="locked" @change="subagentProtocolTouched = true">
                  <option v-for="item in PROTOCOL_CHOICES" :key="item" :value="item">{{ item }}</option>
                </select>
              </label>
            </div>
            <label class="field">
              <span class="field-label">子代理接口地址</span>
              <input v-model="subagentForm.baseUrl" type="text" spellcheck="false" :disabled="locked" />
            </label>
            <label class="field">
              <span class="field-label">子代理 API Key（留空仅在地址未变时保留）</span>
              <input v-model="subagentForm.apiKey" type="password" autocomplete="off" spellcheck="false" :disabled="locked || subagentForm.clearApiKey" />
            </label>
            <button v-if="activeSubagentRules.subagentKeyStored" type="button" class="text-button" :disabled="locked" :aria-pressed="subagentForm.clearApiKey" @click="subagentForm.clearApiKey = !subagentForm.clearApiKey">
              {{ subagentForm.clearApiKey ? "不再清除子代理密钥" : "清除已保存子代理密钥" }}
            </button>
          </template>
          <p v-else class="note">子代理与主模型共用服务商、地址和密钥，模型与以下参数单独保存。</p>
          <div class="field-row">
            <label class="field">
              <span class="field-label">子模型思考模式</span>
              <select v-model="subagentForm.chatThinkingMode" :disabled="locked">
                <option v-for="choice in THINKING_MODE_CHOICES" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
              </select>
            </label>
            <label class="field">
              <span class="field-label">子模型思考强度</span>
              <select v-model="subagentForm.chatReasoningEffort" :disabled="locked">
                <option v-for="choice in REASONING_EFFORT_CHOICES" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
              </select>
            </label>
            <label class="field">
              <span class="field-label">子模型最大输出 Token</span>
              <input v-model.number="subagentForm.chatMaxOutputTokens" type="number" min="0" :max="MAX_OUTPUT_TOKEN_LIMIT" :disabled="locked" />
            </label>
            <label class="field">
              <span class="field-label">子模型请求超时（秒）</span>
              <input v-model.number="subagentForm.timeoutSeconds" type="number" :min="TIMEOUT_SECONDS_LIMIT.min" :max="TIMEOUT_SECONDS_LIMIT.max" :disabled="locked" />
            </label>
          </div>
        </div>
        <p v-if="activeSubagentProblem" class="note">{{ activeSubagentProblem }}</p>
      </section>

      <ul v-if="candidateTarget && candidates" class="rows candidate-list">
        <li class="note">{{ candidateTarget === "vision" ? "视觉" : candidateTarget === "subagent" ? "子代理" : "主模型" }}候选来自当前已生效的服务；点击后立即保存模型名，其他未保存输入不会被覆盖。<template v-if="candidateTarget === 'subagent' && view?.subagent?.mode === 'inherit'">当前跟随主模型，选择后将切为「共用主模型服务」。</template></li>
        <li v-for="model in candidates.models" :key="model" class="list-row">
          <span class="list-main">{{ model }}</span>
          <button type="button" class="mode-button primary" :disabled="locked" @click="pickCandidate(model)">
            {{ busy === `candidate:${model}` ? "保存中…" : "使用这个模型" }}
          </button>
        </li>
        <li v-if="!candidates.available" class="list-row">
          <span class="list-main">{{ candidates.reason }}</span>
          <span class="list-tag" data-tone="warn">保留当前值</span>
        </li>
      </ul>

      <section v-if="view" class="block">
        <header class="block-head">
          <h2>预设</h2>
          <span class="block-meta">
            {{ presets.length }} 个<template v-if="activePresetName"> · 当前 {{ activePresetName }}</template>
          </span>
        </header>
        <div class="field-actions">
          <button type="button" class="mode-button" :disabled="locked" @click="openPresetEditor">
            新建预设…
          </button>
          <label class="field preset-name">
            <span class="field-label">把当前生效配置复制成预设</span>
            <input
              v-model="presetNameDraft"
              type="text"
              placeholder="例如：轻量档"
              :disabled="locked"
            />
          </label>
          <button
            type="button"
            class="mode-button"
            :disabled="!canSavePreset || locked"
            @click="savePresetRow"
          >
            {{ busy === "preset-new" ? "保存中…" : "复制一份" }}
          </button>
        </div>
        <ul v-if="presets.length" class="rows">
          <li v-for="preset in presets" :key="preset.id" class="list-row">
            <span class="list-main">{{ preset.name }}</span>
            <span class="list-meta">{{ preset.chatModel || "模型未填" }}</span>
            <span v-if="preset.scope === 'main'" class="list-tag" data-tone="warn">旧版仅主模型</span>
            <span v-if="preset.active" class="list-tag" data-tone="ok">当前</span>
            <button
              type="button"
              class="mode-button"
              :disabled="locked || preset.active"
              :data-busy="busy === `preset:${preset.id}`"
              @click="applyPresetRow(preset)"
            >
              {{ busy === `preset:${preset.id}` ? "套用中…" : preset.active ? "已套用" : "套用" }}
            </button>
            <button
              v-if="preset.scope !== 'main'"
              type="button"
              class="text-button"
              :disabled="locked"
              @click="editPresetRow(preset)"
            >
              编辑
            </button>
            <template v-if="deleteTarget === preset.id">
              <span class="list-meta">删掉这份预设？当前配置不受影响。</span>
              <button
                type="button"
                class="mode-button danger"
                :disabled="locked"
                @click="confirmDelete(preset)"
              >
                {{ busy === `delete:${preset.id}` ? "删除中…" : "确认删除" }}
              </button>
              <button type="button" class="text-button" :disabled="locked" @click="deleteTarget = ''">
                取消
              </button>
            </template>
            <button v-else type="button" class="text-button" :disabled="locked" @click="askDelete(preset)">
              删除
            </button>
          </li>
        </ul>
        <p v-else-if="view.presetsLoadStatus && view.presetsLoadStatus !== 'ok'" class="note">
          预设读取失败（{{ view.presetsLoadStatus }}），因此没有列出任何预设。
        </p>
        <p v-else class="note">还没有保存过预设组合。</p>
        <p class="note">
          套用会把地址、模型、密钥一并切换成该预设保存时的样子；子代理配置跟着预设一起变。
          旧版「仅主模型」的预设没有编辑入口：它不是一套完整组合，保存它会顺手把当前的视觉与子代理一起写进去。
        </p>
        <p class="note">
          「新建预设…」会打开一张卡片，可以自己填服务商、地址、模型、密钥和子代理，保存后直接套用；
          「复制一份」则是把当前生效配置原样存下来（连已保存的密钥一起），当前配置不变。
        </p>
      </section>
    </template>

    <PresetEditor
      v-if="presetEditorOpen && view"
      :providers="view.providers"
      :current="view"
      :editing="presetEditing"
      :rules="presetRules"
      :busy="presetSaving"
      :error="presetEditorError"
      :test-draft="testPresetDraft"
      :read-draft-candidates="readDraftCandidates"
      @close="closePresetEditor"
      @save="savePresetDraft"
    />
  </div>
</template>

<style scoped>
/* No opaque page wash: the desk background and palette must keep showing through. */
.model-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 940px;
  color: var(--text);
  font-size: 15px;
  line-height: 1.75;
}

.state-block {
  margin: 0;
  padding: 18px 20px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
  color: var(--flow-muted);
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.summary,
.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

.block {
  gap: 8px;
  background: var(--desk-card-bg-subtle, rgba(var(--panel-rgb), 0.74));
}

.summary-head,
.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.block-head {
  align-items: baseline;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
}

.block-meta {
  color: var(--muted);
  font-size: 13px;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
}

.summary-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel-strong) 62%, transparent);
}

.summary-label {
  color: var(--muted);
  font-size: 13px;
}

.summary-value {
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
  overflow-wrap: anywhere;
}

.summary-detail {
  color: var(--faint);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.summary-cell[data-tone="ok"] .summary-value {
  color: var(--ok);
}

.summary-cell[data-tone="warn"] .summary-value {
  color: var(--warn);
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-label {
  color: var(--muted);
  font-size: 13px;
}

.field input,
.field select {
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: color-mix(in srgb, var(--panel-strong) 70%, transparent);
  color: var(--text);
  font: inherit;
  font-size: 14px;
}

.field input:focus-visible,
.field select:focus-visible {
  outline: 2px solid var(--accent, var(--line));
  outline-offset: 1px;
}

/* Four knobs that belong together but never need a full row each. */
.field-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 10px;
}

.field-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.text-button,
.mode-button {
  padding: 3px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.mode-button.primary {
  color: var(--text);
  border-color: color-mix(in srgb, var(--text) 28%, transparent);
}

.mode-button.danger {
  color: var(--err);
  border-color: color-mix(in srgb, var(--err) 45%, transparent);
}

/* The naming field sits in the same row as its button. */
.field-actions .field {
  flex: 1 1 220px;
}

.text-button:hover:not(:disabled),
.mode-button:hover:not(:disabled) {
  color: var(--text);
  border-color: color-mix(in srgb, var(--text) 32%, transparent);
}

.text-button:disabled,
.mode-button:disabled {
  opacity: 0.55;
  cursor: default;
}

.rows {
  display: flex;
  flex-direction: column;
  gap: 0;
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: 10px;
  overflow: hidden;
}

.list-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--line);
}

.list-row:last-child {
  border-bottom: 0;
}

.list-main {
  flex: 1 1 140px;
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: 14px;
}

.list-meta {
  color: var(--faint);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.list-tag {
  padding: 1px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 12px;
  color: var(--muted);
}

.list-tag[data-tone="ok"] {
  color: var(--ok);
  border-color: color-mix(in srgb, var(--ok) 40%, transparent);
}

.list-tag[data-tone="warn"] {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 40%, transparent);
}

.candidate-list {
  border-radius: 10px;
}

.note {
  margin: 0;
  color: var(--faint);
  font-size: 13px;
  line-height: 1.7;
}

.write-line {
  margin: 0;
  padding: 8px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  color: var(--muted);
  font-size: 13px;
}

.write-line.error {
  color: var(--err);
  border-color: color-mix(in srgb, var(--err) 40%, transparent);
}

.inline-editor {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.check-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text);
  cursor: pointer;
}

.unsaved-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  border: 1px solid color-mix(in srgb, var(--warn) 45%, var(--line));
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel-strong) 68%, transparent);
}
</style>
