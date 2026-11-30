import { ref } from "vue";
import type { WorkbenchApi } from "../transport/api";
import type { GoalView, QuestionView } from "./models";

/** A projection of server-owned collaboration state. Never persisted as a client ledger. */
export function createCollaborationState() {
  const goal = ref<GoalView | null>(null), questions = ref<QuestionView[]>([]);
  const execution = ref<{available:boolean;armed:boolean;status:string;reason?:string} | null>(null);
  const error = ref(""), busy = ref(false), loading = ref(false);
  let api: WorkbenchApi | undefined, agent = "", epoch = 0, readVersion = 0;
  let timer: ReturnType<typeof setTimeout> | undefined, controller: AbortController | undefined;
  let visibilityHandler: (() => void) | undefined;
  const answers = new Map<string, { signature: string; answerId: string }>();
  const isHidden = () => typeof document !== "undefined" && document.hidden === true;
  function unbindVisibility() {
    if (visibilityHandler && typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      document.removeEventListener("visibilitychange", visibilityHandler);
    }
    visibilityHandler = undefined;
  }
  function clear() {
    epoch++; readVersion++; clearTimeout(timer); controller?.abort(); unbindVisibility();
    api = undefined; goal.value = null; questions.value = []; execution.value = null; error.value = "";
    loading.value = false; busy.value = false;
  }
  async function refresh() {
    if (!api) return;
    const local = api, ticket = epoch, version = ++readVersion;
    loading.value = true;
    try {
      const readQuestions = async () => {
        const rows = new Map<string, QuestionView>();
        let offset: number | null = 0;
        while (offset !== null) {
          const page = await local.request("/questions", agent, undefined, {offset}, controller?.signal);
          if (ticket !== epoch || version !== readVersion) return {questions: []};
          for (const question of page.questions ?? []) rows.set(question.question_id, question);
          offset = page.next_offset ?? null;
        }
        return {questions: [...rows.values()]};
      };
      const [g, q] = await Promise.all([
        local.request("/goal", agent, undefined, {}, controller?.signal),
        readQuestions(),
      ]);
      if (ticket !== epoch || version !== readVersion) return;
      if (JSON.stringify(goal.value) !== JSON.stringify(g.goal ?? null)) goal.value = g.goal ?? null;
      if (JSON.stringify(questions.value) !== JSON.stringify(q.questions ?? [])) questions.value = q.questions ?? [];
      if (JSON.stringify(execution.value) !== JSON.stringify(g.execution ?? null)) execution.value = g.execution ?? null;
      error.value = "";
    } catch (e) { if (ticket === epoch && version === readVersion) error.value = String(e); }
    finally { if (ticket === epoch && version === readVersion) loading.value = false; }
  }
  function select(next: WorkbenchApi, nextAgent: string) {
    clear(); api = next; agent = nextAgent; controller = new AbortController();
    const ticket = epoch;
    const nextDelay = () => {
      const hasPending = questions.value.some((q) => q.status === "pending");
      const activeGoal = goal.value?.status === "active" || Boolean(execution.value?.armed);
      return hasPending || activeGoal ? 2000 : 4500;
    };
    const schedule = (delay = nextDelay()) => {
      clearTimeout(timer);
      if (ticket !== epoch || isHidden()) return;
      timer = setTimeout(poll, delay);
    };
    const poll = async () => {
      if (ticket !== epoch) return;
      if (!isHidden()) await refresh();
      if (ticket === epoch) schedule();
    };
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      visibilityHandler = () => {
        if (ticket !== epoch) return;
        if (isHidden()) { clearTimeout(timer); return; }
        clearTimeout(timer);
        void poll();
      };
      document.addEventListener("visibilitychange", visibilityHandler);
    }
    void poll();
  }
  async function mutate(path: string, body: Record<string, unknown>) {
    if (!api || busy.value) return;
    const local = api, id = agent, ticket = epoch;
    busy.value = true; error.value = ""; readVersion++;
    try {
      const receipt = await local.request(path, id, body);
      if (ticket === epoch) {
        readVersion++;
        if ('goal' in receipt) goal.value = receipt.goal;
        if (receipt.question) questions.value = questions.value.map(q => q.question_id === receipt.question.question_id ? receipt.question : q);
        void refresh();
      }
      return receipt;
    } catch (e) {
      if (ticket === epoch) { await refresh(); error.value = String(e); }
      throw e;
    } finally { if (ticket === epoch) busy.value = false; }
  }
  function updateGoal(action: string, changes: Record<string, unknown> = {}, target = {goal_id:goal.value?.goal_id ?? "",expected_revision:goal.value?.revision ?? 0}) {
    return mutate("/goal", action === "create" ? {action, ...changes} : { action, ...target, changes });
  }
  function answer(question: QuestionView, selected: string[], custom: string) {
    if (question.status === "answered" && question.answer) {
      const saved = question.answer;
      return mutate("/questions/answer", {question_id: question.question_id,
        expected_revision: saved.question_revision, selected: saved.selected, custom: saved.custom,
        answer_id: saved.answer_id});
    }
    const key = `${api?.url('',agent)}:${question.question_id}:${question.revision}`;
    const signature = JSON.stringify([selected, custom]);
    const previous = answers.get(key);
    const answerId = previous?.signature === signature ? previous.answerId : crypto.randomUUID();
    answers.set(key, { signature, answerId });
    return mutate("/questions/answer", { question_id: question.question_id, expected_revision: question.revision, selected, custom, answer_id: answerId });
  }
  return { goal, execution, questions, error, busy, loading, select, clear, refresh, updateGoal, answer };
}
