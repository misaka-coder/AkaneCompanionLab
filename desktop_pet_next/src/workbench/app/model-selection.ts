import { computed, reactive } from 'vue';

export interface ModelSelectionSnapshot {
  ok: true;
  agent_id: string;
  revision: number;
  override_model: string;
  default_model: string;
  effective_model: string;
  route_mode: string;
  applies_to: 'new_runs';
}
export interface ModelSelectionOptions { ok: true; models: string[]; candidate_ref: string }
export interface ModelSelectionInput { model: string; expected_revision: number; candidate_ref?: string }
export interface ModelSelectionApi {
  snapshot(): Promise<ModelSelectionSnapshot>;
  options(): Promise<ModelSelectionOptions>;
  select(input: ModelSelectionInput): Promise<ModelSelectionSnapshot>;
}
// Transport errors must carry safe codes, not raw HTTP bodies or provider secrets.
export function modelSelectionError(error: unknown): string {
  const code = (error as { code?: unknown })?.code;
  return typeof code === 'string' && /^[a-z][a-z0-9_]{0,79}$/.test(code) ? code : 'request_failed';
}

/** Per-mounted selector state. Reset increments an epoch even for A -> B -> A. */
export function createModelSelection() {
  const state = reactive({
    snapshot: null as ModelSelectionSnapshot | null,
    models: [] as string[], candidateRef: '', draft: '',
    reading: false, loadingOptions: false, saving: false,
    readError: '', optionsError: '', saveError: '', notice: '', uncertain: false, loaded: false,
  });
  let epoch = 0;
  let api: ModelSelectionApi | undefined;
  let agentId = '';
  let readTicket = 0;
  let optionsTicket = 0;
  function clearOptions() { state.models = []; state.candidateRef = ''; }
  function reset(next?: ModelSelectionApi, id = '') {
    epoch++; readTicket++; optionsTicket++;
    api = next; agentId = id;
    Object.assign(state, { snapshot: null, models: [], candidateRef: '', draft: '', reading: false,
      loadingOptions: false, saving: false, readError: '', optionsError: '', saveError: '', notice: '', uncertain: false, loaded: false });
  }
  function validate(value: ModelSelectionSnapshot) {
    if (!value || value.ok !== true || value.agent_id !== agentId || !Number.isSafeInteger(value.revision)
      || value.revision < 0 || value.applies_to !== 'new_runs'
      || ![value.override_model, value.default_model, value.effective_model, value.route_mode].every(v => typeof v === 'string')) {
      throw Object.assign(new Error('Invalid snapshot'), { code: 'invalid_snapshot' });
    }
    return value;
  }
  async function read(preserveDraft = false) {
    if (!api || state.reading || state.saving) return;
    const current = epoch, ticket = ++readTicket, port = api;
    state.reading = true; state.readError = ''; state.snapshot = null;
    // A refreshed revision must never be paired with an older provider candidate token.
    optionsTicket++; state.loadingOptions = false; clearOptions(); state.optionsError = '';
    try {
      const result = await port.snapshot();
      if (current !== epoch || ticket !== readTicket) return;
      state.snapshot = validate(result);
      if (!preserveDraft || !state.loaded) state.draft = result.override_model;
      state.loaded = true;
      if (state.uncertain) state.notice = '已重新读取服务器配置，请核对当前选择；未自动重发保存。';
      state.uncertain = false;
    } catch (error) {
      if (current === epoch && ticket === readTicket) state.readError = modelSelectionError(error);
    } finally {
      if (current === epoch && ticket === readTicket) state.reading = false;
    }
  }
  async function loadOptions() {
    if (!api || !state.snapshot || state.reading || state.loadingOptions || state.saving || state.uncertain) return;
    const current = epoch, ticket = ++optionsTicket, port = api;
    state.loadingOptions = true; state.optionsError = ''; clearOptions();
    try {
      const result = await port.options();
      if (current !== epoch || ticket !== optionsTicket) return;
      if (result.ok !== true || !Array.isArray(result.models) || !result.models.every(v => typeof v === 'string' && v.length > 0)
        || typeof result.candidate_ref !== 'string' || !result.candidate_ref) {
        throw Object.assign(new Error('Invalid candidates'), { code: 'invalid_candidates' });
      }
      state.models = [...new Set(result.models)]; state.candidateRef = result.candidate_ref;
    } catch (error) {
      if (current === epoch && ticket === optionsTicket) state.optionsError = modelSelectionError(error);
    } finally {
      if (current === epoch && ticket === optionsTicket) state.loadingOptions = false;
    }
  }
  async function refresh() {
    const current = epoch;
    await read();
    if (current === epoch) await loadOptions();
  }
  const canSave = computed(() => !!api && !!state.snapshot && !state.reading && !state.loadingOptions && !state.saving
    && !state.uncertain && state.draft !== state.snapshot.override_model
    && (state.draft === '' || (!!state.candidateRef && state.models.includes(state.draft))));
  async function save() {
    if (!canSave.value || !api || !state.snapshot) return;
    const current = epoch, port = api, model = state.draft;
    const input: ModelSelectionInput = { model, expected_revision: state.snapshot.revision };
    if (model) input.candidate_ref = state.candidateRef;
    state.saving = true; state.saveError = ''; state.notice = '';
    try {
      const result = await port.select(input);
      if (current !== epoch) return;
      validate(result);
      if (result.override_model !== model) throw Object.assign(new Error('Mismatched selection'), { code: 'invalid_snapshot' });
      state.snapshot = result;
      state.draft = result.override_model;
      clearOptions();
      state.optionsError = '';
      state.notice = '已保存，对新运行生效；不会中途更换正在运行的模型，忙时插话仍使用原运行模型。';
      return true;
    } catch (error) {
      if (current !== epoch) return;
      state.saveError = modelSelectionError(error);
      clearOptions();
      // Missing/invalid response is not evidence that the write was rejected.
      state.uncertain = (error as { outcome?: string })?.outcome !== 'rejected';
      state.saving = false;
      if (state.uncertain) {
        state.notice = '保存结果未确认，正在重新读取配置；不会自动重发。';
        await read(true);
        if (current === epoch && !state.uncertain) state.notice = '已重新读取服务器配置，请核对当前选择；未自动重发保存。';
      }
    } finally {
      if (current === epoch) state.saving = false;
    }
  }
  async function choose(model: string) {
    if (!state.snapshot || state.reading || state.loadingOptions || state.saving || state.uncertain) return;
    if (model === state.snapshot.override_model) return true;
    if (model && (!state.candidateRef || !state.models.includes(model))) return;
    state.draft = model;
    return save();
  }
  return { state, canSave, reset, read, loadOptions, save, refresh, choose };
}
