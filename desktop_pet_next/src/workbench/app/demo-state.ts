import { computed, reactive, ref } from "vue";
import type { RequestedMemoryRef, ResourceView, WorkbenchData } from "./models";

/** Explicitly local prototype state; no HTTP, storage or model calls. */
export function createDemoState(data: WorkbenchData) {
  const state = reactive(structuredClone(data));
  const selectedId = ref(
    state.sessions.find((s) => s.kind === "agent")?.id ??
      state.sessions[0]?.id ??
      "",
  );
  const query = ref("");
  const archived = ref(false);
  const selected = computed(() =>
    state.sessions.find((s) => s.id === selectedId.value),
  );
  const sessions = computed(() =>
    state.sessions.filter(
      (s) =>
        s.archived === archived.value &&
        s.name
          .toLocaleLowerCase()
          .includes(query.value.trim().toLocaleLowerCase()),
    ),
  );
  const messages = computed(() => state.messages[selectedId.value] ?? []);
  const resources = computed(() => state.resources[selectedId.value] ?? []);

  function create(name: string) {
    name = name.trim();
    if (!name) return;
    const id = crypto.randomUUID();
    state.sessions.push({
      id,
      name,
      speaker: name,
      kind: "agent",
      status: "idle",
      archived: false,
      model: "工作模型预设",
    });
    state.messages[id] = [];
    state.resources[id] = [];
    selectedId.value = id;
    archived.value = false;
    query.value = "";
  }

  function rename(name: string) {
    if (!selected.value || !name.trim()) return;
    const previousName = selected.value.name;
    selected.value.name = name.trim();
    if (
      selected.value.kind === "agent" &&
      selected.value.speaker === previousName
    )
      selected.value.speaker = name.trim();
  }

  function archive() {
    if (!selected.value || selected.value.kind === "character") return;
    selected.value.archived = !selected.value.archived;
    selectedId.value =
      state.sessions.find((s) => s.archived === archived.value)?.id ?? "";
  }

  function send(
    text: string,
    files: ResourceView[] = [],
    requestedSkills: string[] = [],
    requestedMemories: RequestedMemoryRef[] = [],
  ) {
    const session = selected.value;
    if (!session || session.archived || (!text.trim() && !files.length))
      return false;
    state.messages[session.id].push({
      id: crypto.randomUUID(),
      role: "user",
      speaker: "我",
      time: new Intl.DateTimeFormat("zh-CN", {
        hour: "2-digit",
        minute: "2-digit",
      }).format(new Date()),
      text: text.trim(),
      ...(requestedSkills.length ? { requestedSkills: [...requestedSkills] } : {}),
      ...(requestedMemories.length ? { requestedMemories: requestedMemories.map((m) => ({ ...m })) } : {}),
      resources: files.map((file) => file.id),
    });
    state.resources[session.id].push(...files);
    return true;
  }

  function stop() {
    if (!selected.value || selected.value.status !== "running") return;
    selected.value.status = "stopped";
    for (const message of messages.value)
      for (const tool of message.tools ?? []) {
        if (tool.status === "running") tool.status = "stopped";
      }
  }

  return {
    state,
    selectedId,
    selected,
    sessions,
    messages,
    resources,
    query,
    archived,
    create,
    rename,
    archive,
    send,
    stop,
  };
}
