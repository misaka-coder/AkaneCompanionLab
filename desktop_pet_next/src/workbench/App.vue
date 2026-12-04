<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, watch } from "vue";
import { branchError, forkAfterKey } from './conversation/branch-actions';
import { createLiveState } from "./app/live-state";
import { createWorkbenchHost } from "./transport/host";
import type { CapabilitiesPort, DeviceControlPort, VoiceBindingPort, WorkbenchHost } from "./transport/api";
import type { RequestedMemoryRef, ResourceView, ProjectChoice, ProjectOption } from "./app/models";
import { createDemoState } from "./app/demo-state";
import { demoFixture } from "./app/demo-fixture";
import { statusLabel } from "./app/models";
import SessionSidebar from "./sessions/SessionSidebar.vue";
import SessionDialog from "./sessions/SessionDialog.vue";
import ConversationView from "./conversation/ConversationView.vue";
import ComposerView from "./conversation/ComposerView.vue";
import { DEMO_WORKBENCH_SKILLS, MAX_SELECTED_SKILLS, normalizeSkillNames } from "./conversation/composer-skills";
import { MAX_SELECTED_MEMORIES, memoryRefKey, normalizeRequestedMemories } from "./memory/composer-memories";
import {
  DEMO_QUICK_MEMORIES,
  filterQuickMemoriesLocal,
  normalizeQuickMemoryCards,
  type QuickMemoryItem,
  type QuickMemoryNodeType,
} from "./conversation/composer-memories-trigger";
import RecoveryBar from './conversation/RecoveryBar.vue';
import GoalBar from "./conversation/GoalBar.vue";
import Icon from "./ui/WorkbenchIcon.vue";
import { useWorkbenchTheme } from "./app/theme";
import { useWorkbenchAppearance } from "./app/appearance";
import AppearancePanel from "./ui/AppearancePanel.vue";
import NavigationRail from './ui/NavigationRail.vue';
import type { DeskLivePort } from './settings/live';
import type { QqSetupPort } from './settings/qq';
import type { BackendRestartAction, BackendRestartPort } from './settings/memory';
import { createSettingsData } from './settings/data';
import { isSettingsPageId, settingsPage as resolveSettingsPage } from './settings/pages';
import { useCharacterAvatar, useCharacterPortrait } from './sessions/character-avatar';
import MiniPlayerPill from "./corner/MiniPlayerPill.vue";
import { extractRecentCornerTurns } from "./corner/co-listen-chat";
import { useCornerLive, type CornerLivePort } from "./corner/music-state";
import { createDemoCornerPort } from "./corner/demo-corner";

const ResourcePanel = defineAsyncComponent(() => import("./resources/ResourcePanel.vue"));
const SearchDialog = defineAsyncComponent(() => import("./sessions/SearchDialog.vue"));
const SettingsNav = defineAsyncComponent(() => import("./settings/SettingsNav.vue"));
const SettingsView = defineAsyncComponent(() => import("./settings/SettingsView.vue"));
const HerCornerView = defineAsyncComponent(() => import("./corner/HerCornerView.vue"));
const HerMemoryView = defineAsyncComponent(() => import("./memory/HerMemoryView.vue"));
const AgentRoomsView = defineAsyncComponent(() => import("./rooms/AgentRoomsView.vue"));

const theme = useWorkbenchTheme();
const appearanceOpen = ref(false), searchOpen = ref(false);
const startupParams = new URLSearchParams(location.search);
const requestedSettingsPage = startupParams.get("settingsPage")?.trim() || "";
// Settings lives inside this window: the desk background and palette keep flowing behind it.
const settingsOpen = ref(
  startupParams.get("settings") === "1" || isSettingsPageId(requestedSettingsPage),
);
const cornerOpen = ref(
  !settingsOpen.value && startupParams.get("corner") === "1",
);
const memoryOpen = ref(
  !settingsOpen.value && !cornerOpen.value && startupParams.get("memory") === "1",
);
const roomsOpen = ref(
  !settingsOpen.value && !cornerOpen.value && !memoryOpen.value && startupParams.get("rooms") === "1",
);
const settingsPage = ref(
  isSettingsPageId(requestedSettingsPage) ? requestedSettingsPage : "capabilities",
);

const demo = import.meta.env.DEV && new URLSearchParams(location.search).get("demo") === "1";
// Test injection exists only in the development bundle and an explicit URL.
const testHost =
  import.meta.env.DEV &&
  new URLSearchParams(location.search).get("test") === "1"
    ? (window as Window & { __WORKBENCH_TEST_HOST__?: WorkbenchHost })
        .__WORKBENCH_TEST_HOST__
    : undefined;
const host = testHost ?? createWorkbenchHost();
const cornerPort: CornerLivePort | undefined =
  demo && !testHost
    ? createDemoCornerPort()
    : host.listenDeskSnapshot && host.sendPetCommand
      ? {
          subscribeSnapshot: (cb) => host.listenDeskSnapshot!(cb),
          subscribeProgress: host.listenMusicProgress
            ? (cb) => host.listenMusicProgress!(cb)
            : undefined,
          command: (command, value, options) => host.sendPetCommand!(command, value, options),
          getDockState: host.getPetDockState ? () => host.getPetDockState!() : undefined,
          setDocked: host.setPetDocked ? (docked) => host.setPetDocked!(docked) : undefined,
          subscribeDockState: host.listenPetDockState
            ? (cb) => host.listenPetDockState!(cb)
            : undefined,
        }
      : undefined;
const cornerLive = useCornerLive({ port: cornerPort, initialDocked: demo && !testHost });
const canDockPet = computed(() => cornerLive.dockAvailable.value);
const miniNowPlaying = computed(() => {
  const m = cornerLive.music.value;
  if (m.target === "none" || !m.title) return null;
  return { title: m.title, artist: m.artist || "", playing: m.playing };
});
const live = createLiveState(host);
if (!demo) provide(forkAfterKey, live.forkAfter);
const characterAvatar = useCharacterAvatar(computed(() => demo ? '' : live.characterPackId.value));
const portrait = useCharacterPortrait(computed(() => demo ? '' : live.characterPackId.value));
const appearance = useWorkbenchAppearance(theme, portrait.url);
const draggingFiles = ref(false);
const uploadBusy = ref(false);
const uploadError = ref('');
let unlistenDrops: (() => void) | undefined;
let unlistenOpenSettings: (() => void) | undefined;
let dropDisposed = false;
let dragDepth = 0;
const c = demo ? createDemoState(demoFixture()) : live;
// Settings reads reuse the verified connection; nothing is guessed from a display name.
const settingsData = computed(() => {
  const context = live.settingsContext.value;
  return context && !demo ? createSettingsData(host, context) : null;
});
const settingsIdentity = computed(() => {
  const context = live.settingsContext.value;
  return context
    ? { sessionId: context.sessionId, profileUserId: context.profileUserId, characterPackId: context.characterPackId }
    : null;
});
// Pack switching runs in the pet window; without that native port the page stays read-only.
const packPort =
  !demo && host.characterPacks && host.setCharacterPack
    ? {
        list: () => host.characterPacks!(),
        activate: (packId: string) => host.setCharacterPack!(packId),
      }
    : undefined;
// Voice and perception switches belong to the pet window's runtime. It pushes
// its snapshot into this window too, so the desk shows the real state and sends
// commands back; without that channel those pages stay read-only.
const livePort: DeskLivePort | undefined =
  !demo && host.listenDeskSnapshot && host.sendPetCommand
    ? {
        subscribe: (callback: (snapshot: Record<string, unknown>) => void) =>
          host.listenDeskSnapshot!(callback),
        command: (command: string, value?: unknown, options?: { timeoutMs?: number }) =>
          host.sendPetCommand!(command, value, options),
      }
    : undefined;
// QQ onboarding also runs in this process, against the local NapCat. The page
// gets no URL and no token back; without the port it only reports channel state.
const qqPort: QqSetupPort | undefined =
  !demo && host.qqSetup
    ? {
        run: (action, input) => {
          const context = live.settingsContext.value;
          if (!context) throw new Error('还没连上本机实例，扫码登录暂时不可用。');
          return host.qqSetup!(action, {
            backendUrl: context.backendUrl,
            botId: context.boundBotId,
          }, input);
        },
      }
    : undefined;
const devicePort: DeviceControlPort | undefined = !demo && host.deviceControl ? host.deviceControl : undefined;
const voiceBindPort: VoiceBindingPort | undefined = !demo && host.voiceBinding ? host.voiceBinding : undefined;
const capabilitiesPort: CapabilitiesPort | undefined = !demo && host.capabilities ? host.capabilities : undefined;
const restartPort: BackendRestartPort | undefined =
  !demo && host.backendRestart
    ? {
        run: (action: BackendRestartAction) => {
          const context = live.settingsContext.value;
          if (!context) throw new Error('还没连上本机实例，暂不支持重启后端。');
          return host.backendRestart!(action, {
            backendUrl: context.backendUrl,
            botId: context.boundBotId,
          });
        },
      }
    : undefined;
const openWorkshop: (() => Promise<unknown>) | undefined =
  !demo && host.openWorkshop ? () => host.openWorkshop!() : undefined;
const { selectedId, selected, sessions, messages, resources, query, archived } =
  c;
const archivedCount = computed(() =>
  c.state.sessions.filter((session) => session.archived).length,
);
const sidebar = ref(window.innerWidth > 700);
const detailed = ref(false);
const panel = ref(false);
const resourceId = ref<string | null>(null);
const fromFileList = ref(false);
const isImagePreview = computed(() => panel.value && resources.value.some(r => r.id === resourceId.value && r.kind === 'image'));
const panelWidth = ref(440);
const dialog = ref<"create" | "rename" | "project" | null>(null);
const projectOptions = ref<ProjectOption[]>([]), projectLoading = ref(false), dialogBusy = ref(false), dialogError = ref('');
const dialogSession = ref('');
let dialogVersion = 0;
const notice = ref("");
const demoSelectedSkills = reactive<Record<string, string[]>>({});
const demoSelectedMemories = reactive<Record<string, RequestedMemoryRef[]>>({});
function addDemoSkill(name: string) {
  const id = selectedId.value;
  const trimmed = name.trim();
  if (!id || !trimmed) return;
  const current = normalizeSkillNames(demoSelectedSkills[id]);
  if (current.includes(trimmed) || current.length >= MAX_SELECTED_SKILLS) return;
  demoSelectedSkills[id] = [...current, trimmed];
}
function removeDemoSkill(name: string) {
  const id = selectedId.value;
  if (!id) return;
  demoSelectedSkills[id] = (demoSelectedSkills[id] ?? []).filter((item) => item !== name);
}
function addDemoMemory(ref: RequestedMemoryRef, sessionId?: string) {
  const id = sessionId || selectedId.value;
  const normalized = normalizeRequestedMemories([ref])[0];
  if (!id || !normalized) return;
  const current = normalizeRequestedMemories(demoSelectedMemories[id]);
  const key = memoryRefKey(normalized);
  if (current.some((item) => memoryRefKey(item) === key)) return;
  demoSelectedMemories[id] =
    current.length >= MAX_SELECTED_MEMORIES ? [...current.slice(1), normalized] : [...current, normalized];
}
function removeDemoMemory(ref: Pick<RequestedMemoryRef, "memory_id" | "conversation">) {
  const id = selectedId.value;
  if (!id) return;
  const key = memoryRefKey(ref);
  demoSelectedMemories[id] = (demoSelectedMemories[id] ?? []).filter((item) => memoryRefKey(item) !== key);
}
async function searchComposerMemories(params: {
  query: string;
  nodeType: QuickMemoryNodeType;
  signal: AbortSignal;
}): Promise<QuickMemoryItem[]> {
  if (demo) {
    return filterQuickMemoriesLocal(DEMO_QUICK_MEMORIES, params.nodeType, params.query);
  }
  const memoryApi = live.memoryApi.value;
  if (!memoryApi) return [];
  const agent = selected.value?.kind === "agent" ? selected.value.id : "";
  const query: Record<string, string | number | boolean> = {
    conversation: "current",
    node_type: params.nodeType,
    match_scope: "summary",
    page_size: 10,
  };
  if (params.query.trim()) query.q = params.query.trim();
  const payload = await memoryApi.cards(agent, query, params.signal);
  return normalizeQuickMemoryCards(payload);
}
const fileError = ref('');
const savedPath = ref('');
const filePending = reactive(new Set<string>());
const fileScope = computed(() => JSON.stringify([live.draftScope.value, selectedId.value, resourceId.value]));
const fileBusy = computed(() => filePending.has(fileScope.value));
let fileTicket = 0;
watch([selectedId, live.draftScope, resourceId, panel], () => { fileTicket++; fileError.value = ''; savedPath.value = ''; }, {flush:'sync'});
const goalControl = ref<InstanceType<typeof GoalBar>>();
const composerControl = ref<{ focusInput(): void } | null>(null);

async function chatAboutMemory(payload: { memory: RequestedMemoryRef; targetScope: "character" | "agent" }) {
  if (payload.targetScope === "character" && selectedId.value !== "character") {
    select("character");
  }
  const targetId = payload.targetScope === "character" ? "character" : selectedId.value;
  if (demo) addDemoMemory(payload.memory, targetId);
  else live.addMemory(payload.memory, targetId);
  backToChat();
  sidebar.value = true;
  await nextTick();
  composerControl.value?.focusInput();
}
async function prepareEdit(message: import('./app/models').MessageView, done: (error?:string)=>void) {
  const id = selectedId.value;
  try {
    while (message.textTotal && message.text.length < message.textTotal) {
      const length = message.text.length;
      await live.expandMessage(message);
      if (selectedId.value !== id) return;
      if (message.text.length <= length) throw Error('未能读取完整输入，请重试。');
    }
    done();
  } catch(e) { done(e instanceof Error ? e.message : String(e)); }
}
async function editMessage(message: import('./app/models').MessageView, text:string, done:(error?:string)=>void) {
  try { done(await live.branch(message,text) ? undefined : '会话已切换，未跳转到分支。'); }
  catch(e) { done(branchError(e)); }
}
async function goalAction(action: string, changes: Record<string,unknown>, target: {goal_id:string;expected_revision:number}) {
  try { await live.collaboration.updateGoal(action,changes,target); } catch { /* scoped collaboration error remains visible */ }
}
async function answer(question: import('./app/models').QuestionView, selected: string[], custom: string) {
  try { await live.collaboration.answer(question,selected,custom); } catch { /* keep the original answer draft and stable answer ID */ }
}
const scopeName = computed(() => {
  if (settingsOpen.value) return `设置 · ${resolveSettingsPage(settingsPage.value).label}`;
  if (cornerOpen.value) return "她的角落";
  if (memoryOpen.value) return "她的记忆";
  if (roomsOpen.value) return "协作 · 群聊与私聊";
  return selected.value?.kind === "character" ? "角色会话" : "工作会话";
});
const characterSession = computed(() =>
  c.state.sessions.find((s) => s.kind === "character") ?? null,
);
const characterName = computed(() => characterSession.value?.name || "Akane");
const characterBusy = computed(() => characterSession.value?.status === "running");
const cornerChatError = ref("");
const characterMessages = computed(() => {
  const charSess = characterSession.value;
  if (!charSess) return [];
  if (selectedId.value === charSess.id) return messages.value;
  return c.state.messages[charSess.id] ?? [];
});
const cornerRecentTurns = computed(() => extractRecentCornerTurns(characterMessages.value, 3));
const lastCharacterReply = computed(() => {
  const charSess = characterSession.value;
  if (!charSess) return "";
  const list = characterMessages.value;
  for (let i = list.length - 1; i >= 0; i--) {
    const msg = list[i];
    if (msg.role === "assistant" && msg.text.trim()) return msg.text.trim();
  }
  return charSess.summary?.trim() || "";
});

function select(id: string) {
  if (!demo) live.releasePreviews();
  selectedId.value = id;
  resourceId.value = null;
  panel.value = false;
  detailed.value = false;
  notice.value = "";
  if (window.innerWidth <= 700) sidebar.value = false;
}
function searchSession(id: string) {
  const session = c.state.sessions.find(s => s.id === id);
  if (!session) return;
  archived.value = session.archived;
  query.value = '';
  select(id);
}
function openResource(id: string, fromList = false) {
  fromFileList.value = fromList;
  resourceId.value = id;
  panel.value = true;
  if (!demo) void live.openResource(id);
}
async function openDialog(mode: 'create' | 'rename' | 'project') {
  const ticket = ++dialogVersion;
  if (!demo && mode === 'create') live.beginCreate();
  dialog.value = mode;
  dialogSession.value = selectedId.value;
  dialogError.value = '';
  projectOptions.value = [];
  projectLoading.value = !demo && mode !== 'rename';
  if (projectLoading.value) {
    try {
      const options = await live.projects(mode === 'create' ? 'character' : dialogSession.value, mode === 'create');
      if (ticket === dialogVersion) projectOptions.value = options;
    } catch (e) { if (ticket === dialogVersion) dialogError.value = String(e); }
    finally { if (ticket === dialogVersion) projectLoading.value = false; }
  }
}
function closeDialog() { dialog.value = null; dialogVersion++; }
watch(() => live.draftScope.value, () => { if (!demo) { closeDialog(); searchOpen.value = false; } });
async function saveSession(name: string, project: ProjectChoice) {
  if (dialogBusy.value) return;
  dialogBusy.value = true;
  dialogError.value = '';
  const ticket = dialogVersion;
  try {
    if (dialog.value === 'project') await live.selectProject(dialogSession.value, project);
    else if (dialog.value === "create") { if (demo) c.create(name); else await live.create(name, project); }
    else await c.rename(name);
    if (ticket !== dialogVersion) return;
    dialog.value = null;
    panel.value = false;
  } catch (e) { if (ticket === dialogVersion) dialogError.value = String(e); }
  finally { dialogBusy.value = false; }
}
async function send(text: string, done: (ok: boolean, error?: string, clearDraft?: boolean) => void) {
  try {
    if (demo) {
      const id = selectedId.value;
      const skills = normalizeSkillNames(demoSelectedSkills[id]);
      const memories = normalizeRequestedMemories(demoSelectedMemories[id]);
      c.send(text, [], skills, memories);
      if (id) demoSelectedSkills[id] = [];
      if (id) demoSelectedMemories[id] = [];
      done(true);
    }
    else done(true, undefined, await live.send(text));
  } catch (e) {
    done(false, String(e));
  }
}
async function act(action: () => unknown) {
  try {
    await action();
  } catch (e) {
    notice.value = String(e);
  }
}
function closePanel() {
  panel.value = false;
  resourceId.value = null;
  fromFileList.value = false;
  if (!demo) live.releasePreviews();
}
function showFiles() {
  if (!demo) live.releasePreviews();
  resourceId.value = null;
  fromFileList.value = false;
  panel.value = true;
}
function leaveResource() {
  if (fromFileList.value && resourceId.value) showFiles();
  else closePanel();
}
function togglePanel() {
  if (panel.value && !resourceId.value) closePanel();
  else showFiles();
}
async function showDiff() {
  fromFileList.value = false;
  if (!demo) live.releasePreviews();
  panel.value = true;
  resourceId.value = "worktree";
  await act(() => live.diff());
}
async function file(resource: ResourceView, action: string) {
  const scope = JSON.stringify([live.draftScope.value, selectedId.value, resource.id]);
  if (filePending.has(scope)) return;
  filePending.add(scope);
  const ticket = ++fileTicket;
  fileError.value = '';
  try {
    if (action === 'reveal_saved' && savedPath.value) await live.revealSaved(savedPath.value);
    else {
      const result = await live.file(resource, action);
      if (ticket === fileTicket && result?.status === 'saved') savedPath.value = result.path;
    }
  }
  catch(e) { if(ticket===fileTicket) fileError.value = e instanceof Error ? e.message : '原文件操作未完成，请重试。'; }
  finally { filePending.delete(scope); }
}
function focus() {
  if (!demo && !live.connecting.value) void live.validateConnection();
}
function stop() {
  void act(async () => {
    const confirmedScope = await c.stop();
    if (!demo && !confirmedScope) return;
    notice.value = demo
      ? "示例运行已停止；此动作未操作真实任务。"
      : "已向原运行发送停止请求。";
  });
}
function archive() {
  void act(async () => {
    const changedSelection = await c.archive();
    if (!demo && !changedSelection) return;
    closePanel();
  });
}
function settings() {
  openSettings();
}
function openSettings(page?: string) {
  if (page && isSettingsPageId(page)) settingsPage.value = page;
  cornerOpen.value = false;
  memoryOpen.value = false;
  roomsOpen.value = false;
  settingsOpen.value = true;
  closePanel();
}
function openCorner() {
  settingsOpen.value = false;
  memoryOpen.value = false;
  roomsOpen.value = false;
  cornerOpen.value = true;
  closePanel();
}
function openMemory() {
  settingsOpen.value = false;
  cornerOpen.value = false;
  roomsOpen.value = false;
  memoryOpen.value = true;
  closePanel();
}
function openRooms() {
  settingsOpen.value = false;
  cornerOpen.value = false;
  memoryOpen.value = false;
  roomsOpen.value = true;
  closePanel();
}
function backToChat() {
  settingsOpen.value = false;
  cornerOpen.value = false;
  memoryOpen.value = false;
  roomsOpen.value = false;
}
function openSessionFromRoom(participantRef: string) {
  backToChat();
  sidebar.value = true;
  if (participantRef === "parent_model") {
    const charSess = characterSession.value;
    if (charSess) select(charSess.id);
    return;
  }
  const match = c.state.sessions.find((s) => s.id === participantRef);
  if (match) {
    if (match.archived && !archived.value) archived.value = true;
    else if (!match.archived && archived.value) archived.value = false;
    select(match.id);
  }
}
async function toggleTitlebarDock() {
  const nextDocked = !cornerLive.docked.value;
  const ok = await cornerLive.setDocked(nextDocked);
  if (ok && nextDocked) {
    openCorner();
  } else if (!ok && cornerLive.dockError.value) {
    notice.value = cornerLive.dockError.value;
  }
}
function sendCornerChat(text: string) {
  cornerChatError.value = "";
  const charSess = characterSession.value;
  if (charSess && selectedId.value !== charSess.id) {
    selectedId.value = charSess.id;
  }
  void send(text, (ok, error) => {
    if (!ok && error) {
      cornerChatError.value = error;
      notice.value = error;
    }
  });
}
function earlier() { if (!demo) void live.loadEarlier(); }
function latest() { live.latest(); }
function choose() {
  void upload();
}
async function upload(input?: { files: File[] } | { paths: string[] }) {
  if (demo || uploadBusy.value) return;
  const scope = live.draftScope.value, id = selectedId.value;
  uploadBusy.value = true;
  uploadError.value = '';
  try { await live.choose(input); }
  catch (e) { if (scope === live.draftScope.value && id === selectedId.value) uploadError.value = String(e); }
  finally { uploadBusy.value = false; }
}
function dragEnter(event: DragEvent) {
  if (document.querySelector('dialog[open]')) return;
  if (!event.dataTransfer?.types.includes('Files')) return;
  event.preventDefault(); dragDepth++; draggingFiles.value = true;
}
function dragOver(event: DragEvent) {
  if (document.querySelector('dialog[open]')) return;
  if (!event.dataTransfer?.types.includes('Files')) return;
  event.preventDefault(); event.dataTransfer.dropEffect = 'copy';
}
function dragLeave() { if (--dragDepth <= 0) { dragDepth = 0; draggingFiles.value = false; } }
function dropFiles(event: DragEvent) {
  if (document.querySelector('dialog[open]')) return;
  if (!event.dataTransfer?.types.includes('Files')) return;
  event.preventDefault(); dragDepth = 0; draggingFiles.value = false;
  const files = Array.from(event.dataTransfer.files);
  if (files.length) void upload({ files });
}
watch([selectedId, live.draftScope], () => { uploadError.value = ''; draggingFiles.value = false; dragDepth = 0; });
function textMore(message: import("./app/models").MessageView) {
  void act(() => live.expandMessage(message));
}
function tool(tool: import("./app/models").ToolView, more = false) {
  if (!demo) void live.expandTool(tool, more);
}
function process(tool: import("./app/models").ToolView) {
  if (!demo) void live.processOutput(tool);
}
onMounted(() => {
  if (!demo) void live.connect();
  void cornerLive.connect();
  if (!demo && host.listenDrops) void host.listenDrops(event => {
    if (document.querySelector('dialog[open]')) { draggingFiles.value = false; return; }
    draggingFiles.value = event.type === 'enter' || event.type === 'over';
    if (event.type === 'drop' && event.paths?.length) void upload({ paths: event.paths });
  }).then(stop => { if (dropDisposed) stop(); else unlistenDrops = stop; })
    .catch(() => { uploadError.value = '无法监听原生文件拖放，仍可使用加号和粘贴上传。'; });
  if (!demo && host.listenOpenSettings) void host.listenOpenSettings(page => {
    openSettings(page);
  }).then(stop => { if (dropDisposed) stop(); else unlistenOpenSettings = stop; })
    .catch(() => {});
  window.addEventListener("focus", focus);
});
onBeforeUnmount(() => {
  dropDisposed = true; unlistenDrops?.(); unlistenOpenSettings?.();
  cornerLive.dispose();
  live.dispose();
  window.removeEventListener("focus", focus);
});
function keys(event: KeyboardEvent) {
  if (event.defaultPrevented || document.querySelector('dialog[open]')) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault(); searchOpen.value = true; return;
  }
  if (
    (event.ctrlKey || event.metaKey) &&
    event.key.toLowerCase() === "n" &&
    (demo || live.connected.value)
  ) {
    event.preventDefault();
    void openDialog('create');
  }
  if (event.key === "Escape") {
    leaveResource();
    notice.value = "";
  }
}
function resize(event: PointerEvent) {
  const handle = event.currentTarget as HTMLElement;
  handle.setPointerCapture(event.pointerId);
  const move = (next: PointerEvent) => {
    panelWidth.value = Math.max(
      320,
      Math.min(720, window.innerWidth - next.clientX),
    );
  };
  const release = () => {
    handle.removeEventListener("pointermove", move);
    handle.removeEventListener("pointerup", release);
    handle.removeEventListener("pointercancel", release);
  };
  handle.addEventListener("pointermove", move);
  handle.addEventListener("pointerup", release);
  handle.addEventListener("pointercancel", release);
}
onMounted(() => window.addEventListener("keydown", keys));
onBeforeUnmount(() => window.removeEventListener("keydown", keys));
</script>
<template>
  <main
    class="workbench"
    @dragenter="dragEnter" @dragover="dragOver" @dragleave="dragLeave" @drop="dropFiles"
    :class="{ 'sidebar-hidden': !sidebar, 'has-resources': panel && !isImagePreview, 'is-corner-mode': cornerOpen, 'is-memory-mode': memoryOpen, 'is-rooms-mode': roomsOpen }"
    :style="{ '--resource-width': `${panelWidth}px` }"
  >
    <header class="desk-titlebar">
      <button class="icon-button" aria-label="切换会话侧栏" :aria-expanded="sidebar" @click="sidebar = !sidebar"><Icon name="sidebar" /></button>
      <strong>她的书桌</strong>
      <span class="desk-identity">{{ characterName }} · {{ demo ? ((settingsOpen || cornerOpen || memoryOpen || roomsOpen) ? `${scopeName} · 隔离演示` : '隔离演示') : scopeName }}</span>
              <span class="desk-title-spacer"></span>
              <MiniPlayerPill
                v-if="!cornerOpen"
                :live="cornerLive"
                @open-corner="openCorner"
              />
              <button
                v-if="canDockPet"
        type="button"
        class="desk-dock-chip"
        :class="{ 'is-docked': cornerLive.docked.value }"
        :disabled="cornerLive.dockBusy.value"
        :aria-pressed="cornerLive.docked.value"
        :title="cornerLive.docked.value ? '把桌宠放回桌面自由活动' : '将桌宠收进书桌「她的角落」陪伴'"
        @click="toggleTitlebarDock"
      >
        <Icon :name="cornerLive.docked.value ? 'dock-out' : 'dock-in'" :size="14" />
        <span>{{ cornerLive.docked.value ? '放到桌面' : '请回书桌' }}</span>
      </button>
      <button class="icon-button" aria-label="搜索工作台" title="搜索工作台 · Ctrl K" @click="searchOpen = true"><Icon name="search" /></button>
      <button class="icon-button" aria-label="打开资源面板" title="会话文件" :aria-expanded="panel" @click="togglePanel"><Icon name="panel" /></button>
      <button class="icon-button" aria-label="外观设置" title="外观与配色" @click="appearanceOpen = true"><Icon name="appearance" /></button>
    </header>
    <div v-if="draggingFiles" class="attachment-drop-overlay">松开以上传文件或图片到当前会话</div>
    <div v-if="uploadBusy || uploadError" class="attachment-upload-status" role="status">{{ uploadError || '正在上传附件…' }}</div>
    <NavigationRail :connected="demo || live.connected.value" :resources-open="panel" :appearance-open="appearanceOpen"
      :corner-open="cornerOpen" :memory-open="memoryOpen" :rooms-open="roomsOpen" :settings-open="settingsOpen"
      :music-playing="cornerLive.music.value.playing"
      :pet-docked="cornerLive.docked.value"
      @chat="backToChat(); sidebar = true" @rooms="roomsOpen ? backToChat() : openRooms()"
      @corner="cornerOpen ? backToChat() : openCorner()"
      @memory="memoryOpen ? backToChat() : openMemory()"
      @resources="togglePanel" @appearance="appearanceOpen = true"
      @settings="settingsOpen ? backToChat() : openSettings()" />
    <SettingsNav
      v-if="settingsOpen"
      :page="settingsPage"
      :connected="live.connected.value"
      @select="openSettings($event)"
      @close="backToChat"
    />
    <SessionSidebar
      v-if="sidebar && !settingsOpen && !cornerOpen && !memoryOpen && !roomsOpen && (demo || live.connected.value)"
      :sessions="sessions"
      :selected-id="selectedId"
      :selected-session="selected"
      :archived="archived"
      :archived-count="archivedCount"
      :query="query"
      :scope-key="demo ? 'demo' : live.draftScope.value"
      :character-avatar="characterAvatar.url.value"
      @select="select"
      @create="openDialog('create')"
      @open-search="searchOpen = true"
      @toggle-archived="archived = !archived"
      @archive="archive"
    />
    <HerCornerView
      v-if="cornerOpen"
      :live="cornerLive"
      :character-name="characterName"
      :character-pack-id="demo ? '' : live.characterPackId.value"
      :fallback-portrait-url="portrait.url.value"
      :character-busy="characterBusy"
      :last-reply-text="lastCharacterReply"
      :recent-turns="cornerRecentTurns"
      :chat-error="cornerChatError"
      :demo="demo"
      @open-appearance="appearanceOpen = true"
      @open-chat="backToChat(); sidebar = true"
      @send-chat="sendCornerChat"
    />
    <HerMemoryView
      v-else-if="memoryOpen"
      :memory-api="demo ? undefined : live.memoryApi.value"
      :character-name="characterName"
      :active-agent-id="selected?.kind === 'agent' ? selected.id : ''"
      :active-agent-name="selected?.kind === 'agent' ? selected.name : ''"
      :demo="demo"
      @back-to-chat="backToChat(); sidebar = true"
      @open-appearance="appearanceOpen = true"
      @chat-about-memory="chatAboutMemory"
    />
    <AgentRoomsView
      v-else-if="roomsOpen"
      :api="demo ? undefined : live.collaborationApi.value"
      :connected="demo ? false : live.connected.value"
      :demo="demo"
      :scope-key="demo ? 'demo' : live.draftScope.value"
      @open-session="openSessionFromRoom"
      @back-to-chat="backToChat(); sidebar = true"
    />
    <section v-else-if="!settingsOpen" class="workbench-main">
      <header class="workbench-header">
        <div class="workbench-title">
          <h1>{{ selected?.name || "工作台准备中" }}</h1>
          <button v-if="selected?.branch" class="branch-origin" @click="select(selected.branch.source_agent_id || 'character')">{{selected.branch.mode === 'fork_after' ? '分支来源' : '编辑前的对话'}}</button>
          <button v-if="!demo && selected?.project?.available" class="project-location" aria-label="选择会话项目"
            :title="selected.project.error || selected.project.working_directory" @click="openDialog('project')">
            <Icon name="folder" :size="14" /><span>{{ selected.project.working_directory }}</span>
            <span v-if="selected.project.error" class="project-warning">项目不可用</span>
            <span v-else-if="selected.project.pending" class="project-pending" :title="`当前运行：${selected.project.running_directory}`">下次生效</span>
            <Icon name="chevron" :size="12" />
          </button>
        </div>
        <div v-if="selected" class="conversation-tabs" role="tablist" aria-label="会话视图" :title="demo ? '本地布局示例' : `实例 / Bot：${live.connectionLabel.value}`">
          <button role="tab" :aria-selected="!detailed" @click="detailed = false">对话</button>
          <button role="tab" :aria-selected="detailed" @click="detailed = true">轨迹</button>
        </div>
        <span v-if="selected" class="header-run-status" :class="selected.status"
          ><span></span>{{ statusLabel[selected.status] }}</span
        ><span v-if="demo" class="demo-badge">布局预览</span
        ><button
          v-if="selected && (demo || selected.kind === 'agent')"
          class="icon-button"
          aria-label="重命名会话"
          title="重命名会话"
          @click="openDialog('rename')"
        >
          <Icon name="edit" :size="17" /></button
        >
      </header>
      <template v-if="selected">
        <ConversationView
          :key="selectedId"
          :session="selected"
          :character-avatar="characterAvatar.url.value"
          :messages="messages"
          :resources="resources"
          :acquire-thumbnail="demo ? undefined : live.acquireThumbnail"
          :detailed="detailed"
          :more="!demo && live.hasEarlier.value"
          :loading-earlier="!demo && live.loadingEarlier.value"
          :history-error="demo ? '' : live.historyError.value"
          :questions="demo ? [] : live.collaboration.questions.value"
          :collaboration-busy="live.collaboration.busy.value"
          :branch-enabled="!demo"
          @answer="answer"
          @edit="editMessage"
          @prepare-edit="prepareEdit"
          @earlier="earlier"
          :now-playing="miniNowPlaying"
          @reading="!demo && live.holdReadingPosition()"
          @latest="latest"
          @text-more="textMore"
          @tool="tool"
          @tool-more="tool($event, true)"
          @process="process"
          @resource="openResource"
          @open-corner="openCorner">
          <RecoveryBar v-if="!demo && detailed" :session="selected" @continue="live.continueRun()" @stop="stop" />
        </ConversationView>
        <p
          v-if="notice || live.error.value || (!demo && live.collaboration.error.value)"
          class="workbench-notice"
          role="status"
        >
          {{ notice || live.error.value || live.collaboration.error.value
          }}<button
            class="icon-button"
            aria-label="关闭提示"
            @click="notice = ''"
          >
            <Icon name="close" :size="14" />
          </button>
        </p>
        <GoalBar v-if="!demo" ref="goalControl" :key="live.draftScope.value + selectedId" :goal="live.collaboration.goal.value" :busy="live.collaboration.busy.value" :execution="live.collaboration.execution.value" @action="goalAction" />
        <ComposerView
          ref="composerControl"
          :model-api="demo ? undefined : live.modelApi.value"
          :prompt-api="demo ? undefined : live.promptApi.value"
          :uploading="uploadBusy"
          :session="selected"
          :demo="demo"
          :attachments="live.attachmentNames[selectedId] || []"
          :skills="demo ? DEMO_WORKBENCH_SKILLS : (live.sessionSkills[selectedId] || [])"
          :skills-loading="!demo && !!live.skillsLoading[selectedId]"
          :skills-error="demo ? '' : (live.skillsError[selectedId] || '')"
          :selected-skills="demo ? (demoSelectedSkills[selectedId] || []) : (live.selectedSkills[selectedId] || [])"
          :selected-memories="demo ? (demoSelectedMemories[selectedId] || []) : (live.selectedMemories[selectedId] || [])"
          :search-memories="searchComposerMemories"
          :draft-scope="demo ? 'demo' : live.draftScope.value"
          @send="send"
          @settings="settings"
          @stop="stop"
          @goal="goalControl?.toggle()"
          @attach="choose"
          @files="upload({ files: $event })"
          @clear-attachments="live.clearAttachments()"
          @remove-attachment="live.removeAttachment($event)"
          @load-skills="!demo && live.loadSkills()"
          @add-skill="demo ? addDemoSkill($event) : live.addSkill($event)"
          @remove-skill="demo ? removeDemoSkill($event) : live.removeSkill($event)"
          @add-memory="demo ? addDemoMemory($event) : live.addMemory($event)"
          @remove-memory="demo ? removeDemoMemory($event) : live.removeMemory($event)"
          @open-memory="openMemory"
      /></template>
      <div v-else class="connection-placeholder">
        <span class="empty-mark"><Icon name="chat" :size="32" /></span>
        <h1>
          {{
            demo
              ? "选择一个会话"
              : live.connecting.value
                ? "正在连接工作台"
                : "工作台尚未连接"
          }}
        </h1>
        <p>
          {{
            demo
              ? "从左侧打开已有会话，或新建一个工作会话。"
              : live.error.value ||
                "通过 Akane 原生窗口打开工作台，可连接当前实例。"
          }}
        </p>
        <button
          v-if="!demo"
          class="primary-button"
          :disabled="live.connecting.value"
          @click="live.connect()"
        >
          重新连接
        </button>
        <button v-if="!demo" class="text-button" @click="settings">
          打开设置
        </button>
        <button v-if="demo" class="primary-button" @click="openDialog('create')">
          新建工作会话
        </button>
      </div>
    </section>
    <SettingsView
      v-else
      :key="settingsPage === 'messages' ? (live.connected.value ? live.draftScope.value : 'offline') : 'settings'"
      :page="settingsPage"
      :connected="live.connected.value"
      :data="settingsData"
      :identity="settingsIdentity"
      :pack-port="packPort"
      :live-port="livePort"
      :qq-port="qqPort"
      :device-port="devicePort"
      :restart-port="restartPort"
      :voice-bind-port="voiceBindPort"
      :capabilities-port="capabilitiesPort"
      :open-workshop="openWorkshop"
      @character-changed="live.validateConnection()"
    />
    <template v-if="panel && selected && !settingsOpen && !cornerOpen && !memoryOpen && !roomsOpen"
      ><div
        v-if="!isImagePreview"
        class="resource-resizer"
        role="separator"
        aria-label="调整资源面板宽度"
        aria-orientation="vertical"
        :aria-valuenow="panelWidth"
        aria-valuemin="320"
        aria-valuemax="720"
        tabindex="0"
        @pointerdown="resize"
        @keydown.left.prevent="panelWidth = Math.min(720, panelWidth + 24)"
        @keydown.right.prevent="panelWidth = Math.max(320, panelWidth - 24)"
      ></div>
      <ResourcePanel
        :resources="resources"
        :selected-id="resourceId"
        :demo="demo"
        :file-error="fileError"
        :saved-path="savedPath"
        :file-busy="fileBusy"
        @select="id => openResource(id, true)"
        @files="showFiles"
        @diff="showDiff"
        @file="file"
        @close="leaveResource"
    /></template>
    <SessionDialog
      :open="!!dialog"
      :mode="dialog || 'create'"
      :name="dialog === 'rename' ? selected?.name || '' : ''"
      :projects="projectOptions"
      :loading="projectLoading"
      :busy="dialogBusy"
      :error="dialogError"
      :project="dialog === 'project' ? (selected?.project?.project_id ? {project_id:selected.project.project_id} : selected?.project?.bound ? {path:selected.project.working_directory} : {}) : {}"
      :running-directory="dialog === 'project' ? selected?.project?.running_directory : null"
      @close="closeDialog"
      @save="saveSession"
    />
    <SearchDialog v-if="searchOpen" :sessions="c.state.sessions" :resources="resources" @close="searchOpen = false" @session="searchSession" @resource="openResource" />
    <AppearancePanel v-if="appearanceOpen" :appearance="appearance" :portrait-loading="portrait.loading.value" :portrait-error="portrait.error.value" v-model:theme="theme" @close="appearanceOpen = false" />
  </main>
</template>
