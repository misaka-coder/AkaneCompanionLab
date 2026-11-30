import { invoke } from "@tauri-apps/api/core";
import { emit, emitTo } from "@tauri-apps/api/event";
import { getCurrentWebviewWindow } from "@tauri-apps/api/webviewWindow";
import { fetch as tauriFetch } from "@tauri-apps/plugin-http";
import {
  PET_DOCK_CHANGED_EVENT,
  SETTINGS_COMMAND_EVENT,
  SETTINGS_MUSIC_PROGRESS_EVENT,
  SETTINGS_RESULT_EVENT,
  SETTINGS_SNAPSHOT_EVENT,
} from "../../shared/settings-events.js";
import { createDesktopConversationFetch } from "../../desktop-conversation-transport.js";
import { waitForActivePack } from "../settings/character";
import type {
  AdminResponse,
  HostState,
  PetCommandOptions,
  PetCommandReceipt,
  PetDockState,
  WorkbenchHost,
} from "./api";

/**
 * How long to wait for the pet window's per-operation reply before calling the
 * command unreached. The pet window answers immediately for switches and after
 * real work for previews; previews pass their own longer deadline.
 */
const PET_COMMAND_TIMEOUT_MS = 2000;

export function createWorkbenchHost(): WorkbenchHost {
  return {
    async load() {
      const [state, launch] = await Promise.all([
        invoke<HostState>("load_pet_state"),
        invoke<Record<string, any>>("get_client_launch_binding"),
      ]);
      if (!launch.instanceId || state.instanceId !== launch.instanceId)
        throw Error("client_instance_binding_mismatch");
      const backendUrl = launch.hasBackendOverride
        ? launch.backendUrl
        : state.backendUrl;
      const verified = await invoke<{ ok: boolean; instanceId: string }>(
        "verify_backend_instance",
        { backendUrl },
      );
      if (!verified.ok || verified.instanceId !== launch.instanceId)
        throw Error("backend_instance_binding_mismatch");
      if (
        !state.boundBotId ||
        !state.profileUserId ||
        !state.sessionId ||
        !state.characterPackId
      )
        throw Error("请先在「她的书桌」设置中配置角色和桌面会话。");
      return { ...state, backendUrl };
    },
    fetch: createDesktopConversationFetch({ fetch: tauriFetch, invoke }),
    settings: () => invoke("open_settings_window"),
    listenOpenSettings(callback) {
      return getCurrentWebviewWindow().listen<{ page?: string }>(
        "akane-workbench-open-settings",
        (event) => callback(event.payload?.page),
      );
    },
    characterPacks: () => invoke("list_character_packs"),
    // The control center switches packs the same way: it asks the pet window to
    // do it, because that window owns the art, expressions and asset reload.
    // Target "main" like the workspace window does, with a global emit fallback.
    // Read the result back from persisted state so "已切换" is a fact, not hope.
    async setCharacterPack(packId: string) {
      const payload = {
        command: "setCharacterPack",
        value: packId,
        source: "workbench",
      };
      try {
        await emitTo("main", SETTINGS_COMMAND_EVENT, payload);
      } catch {
        await emit(SETTINGS_COMMAND_EVENT, payload);
      }
      // The pet window persists the new pack only after it re-scans the registry
      // and stops voice recording; one immediate read would return the old id and
      // make the switch look like it failed.
      return waitForActivePack(async () => {
        const state = await invoke<HostState>("load_pet_state");
        return state.characterPackId ?? "";
      }, packId);
    },
    // The pet window pushes its runtime snapshot to this window too, so the
    // desk can show the real voice/perception switches instead of a copy.
    async listenDeskSnapshot(callback) {
      return getCurrentWebviewWindow().listen<Record<string, unknown>>(
        SETTINGS_SNAPSHOT_EVENT,
        (event) => callback(event.payload),
      );
    },
    async listenMusicProgress(callback) {
      return getCurrentWebviewWindow().listen<Record<string, unknown>>(
        SETTINGS_MUSIC_PROGRESS_EVENT,
        (event) => callback(event.payload),
      );
    },
    getPetDockState: () => invoke<PetDockState>("get_pet_dock_state"),
    setPetDocked: (docked: boolean) =>
      invoke<PetDockState>("set_pet_docked", { docked }),
    async listenPetDockState(callback) {
      return getCurrentWebviewWindow().listen<PetDockState>(
        PET_DOCK_CHANGED_EVENT,
        (event) => callback(event.payload),
      );
    },
    // Register the reply listener before sending: the pet window answers fast
    // for switches, and a reply that arrives before the listener is attached is
    // lost, which would look like an unreachable command. The deadline resolves
    // as `unreached` rather than rejecting, so the page can say what happened.
    async sendPetCommand(
      command: string,
      value?: unknown,
      options: PetCommandOptions = {},
    ): Promise<PetCommandReceipt> {
      const operationId = `wb-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
      let settle: (receipt: PetCommandReceipt) => void = () => {};
      const reply = new Promise<PetCommandReceipt>((resolve) => {
        settle = resolve;
      });
      const timer = setTimeout(
        () =>
          settle({
            command,
            ok: false,
            status: "unreached",
            reason: "pet_command_unreached",
          }),
        options.timeoutMs ?? PET_COMMAND_TIMEOUT_MS,
      );
      const stop = await getCurrentWebviewWindow().listen<Record<string, any>>(
        SETTINGS_RESULT_EVENT,
        (event) => {
          const result = event.payload?.settingsCommandResult;
          if (!result || String(result.operationId || "") !== operationId) return;
          settle({
            command,
            ok: result.ok === true,
            status: String(result.status || (result.ok === true ? "completed" : "failed")),
            reason: String(result.reason || ""),
          });
        },
      );
      try {
        const payload = { command, value, operationId, source: "workbench" };
        try {
          await emitTo("main", SETTINGS_COMMAND_EVENT, payload);
        } catch {
          await emit(SETTINGS_COMMAND_EVENT, payload);
        }
        return await reply;
      } finally {
        clearTimeout(timer);
        stop();
      }
    },
    // Same native command the control center uses. It refuses unless this
    // process carries the local QQ launch environment, so a mismatch fails
    // loudly instead of starting some other NapCat.
    qqSetup: (action, binding) =>
      invoke<Record<string, unknown>>("local_qq_setup", {
        request: { action, backendUrl: binding.backendUrl, botId: binding.botId },
      }),
    backendRestart: (action, binding) =>
      invoke<Record<string, unknown>>("memory_backend_restart", {
        request: { action, backendUrl: binding.backendUrl, botId: binding.botId },
      }),
    openWorkshop: () => invoke("open_workshop_window"),
    deviceControl: {
      invoke: (command, args) => invoke<Record<string, unknown>>(command, args),
    },
    voiceBinding: {
      listPacks: () => invoke("list_character_packs"),
      async assign(request) {
        const result = await invoke("set_character_voice_profile", { request });
        const payload = {
          command: "refreshCharacterPacks",
          value: { selectPackId: request.packId, apply: true },
          source: "workbench",
        };
        try {
          await emitTo("main", SETTINGS_COMMAND_EVENT, payload);
        } catch {
          await emit(SETTINGS_COMMAND_EVENT, payload);
        }
        return result;
      },
      async clear(packId) {
        const result = await invoke("clear_character_voice_profile", { packId });
        const payload = {
          command: "refreshCharacterPacks",
          value: { selectPackId: packId, apply: true },
          source: "workbench",
        };
        try {
          await emitTo("main", SETTINGS_COMMAND_EVENT, payload);
        } catch {
          await emit(SETTINGS_COMMAND_EVENT, payload);
        }
        return result;
      },
    },
    capabilities: {
      openSkillsFolder: () => invoke("open_managed_skills_folder"),
      pickPluginPath: (kind) => invoke<Record<string, unknown>>("pick_local_plugin_path", { kind }),
    },
    admin: (request) =>
      invoke<AdminResponse>("backend_admin_request", {
        request: { method: "GET", body: "", ...request },
      }),
    async choose(state, agentId) {
      const paths = await invoke<string[]>("choose_workspace_files");
      if (!paths.length) return { items: [] };
      return this.importPaths!(state, agentId, paths);
    },
    async listenDrops(callback) {
      return getCurrentWebviewWindow().onDragDropEvent(event => callback(event.payload));
    },
    async importPaths(state, agentId, paths) {
      const result = await invoke<Record<string, any>>("import_dropped_files", {
        backendUrl: state.backendUrl,
        botId: state.boundBotId,
        paths,
        userId: state.sessionId,
        sessionId: state.sessionId,
        realUserId: state.profileUserId,
        characterPackId: state.characterPackId,
        agentId,
        workbench: true,
      });
      if (result.ok === false && !result.items?.length)
        throw Error(String(result.reason || "附件导入失败"));
      return result as { items: Record<string, any>[]; skipped?: Record<string, any>[] };
    },
    async file(state, handle, name, action, agentId) {
      const result = await invoke<Record<string, any>>("open_workspace_item", {
        handle,
        workbench: true, characterPackId: state.characterPackId, agentId,
        fileName: name,
        action,
        itemType: handle.startsWith("gen_") ? "generated" : "attachments",
        backendUrl: state.backendUrl,
        botId: state.boundBotId,
        userId: state.sessionId,
        sessionId: state.sessionId,
        realUserId: state.profileUserId,
      });
      if (result.ok === false)
        throw Error(String(result.reason || "文件操作失败"));
      return result;
    },
  };
}
