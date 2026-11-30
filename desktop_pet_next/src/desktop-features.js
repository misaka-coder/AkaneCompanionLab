import { createGomokuController } from "./pet/gomoku.js";

// Build-time composition only: no game state, permissions or pending requests.
// Native commands/capabilities stay explicitly registered in Rust and Tauri.
export const desktopFeatures = [{
  id: "gomoku",
  windowKind: "docked",
  page: "gomoku.html",
  window: "gomoku",
  command: "open_gomoku_window",
  menus: {
    main: { label: "五子棋" },
    panel: {
      label: "五子棋", className: "action-btn", title: "和伴侣下五子棋",
      icon: '<svg class="action-icon" width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="14" height="14" rx="2"/><path d="M3 10h14M10 3v14"/><circle cx="7" cy="7" r="1.5" fill="currentColor"/><circle cx="13" cy="13" r="1.5" fill="currentColor"/></svg>',
    },
  },
  available: platform => platform.isTauriRuntime,
  createController: createGomokuController,
}, {
  id: "workspace",
  windowKind: "standard",
  page: "workspace.html",
  window: "workspace",
  command: "open_workspace_window",
  menus: {
    main: { label: "手边" },
    panel: {
      label: "手边", className: "action-btn",
      icon: '<svg class="action-icon" width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="14" height="13" rx="2"/><path d="M3 8h14M7 4V3m6 1V3"/></svg>',
    },
  },
  available: platform => platform.isTauriRuntime,
  open: windowPort => windowPort.openWorkspaceWindow(),
}, {
  id: "workshop",
  windowKind: "standard",
  page: "workshop.html",
  window: "workshop",
  command: "open_workshop_window",
  menus: {
    main: { label: "工坊" },
    panel: {
      label: "角色工坊", className: "footer-btn",
      icon: '<svg width="13" height="13" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" aria-hidden="true"><circle cx="10" cy="7.5" r="3.5"/><path d="M3 18c0-3.3 3.1-6 7-6s7 2.7 7 6"/></svg>',
    },
  },
  available: platform => platform.isTauriRuntime,
  open: windowPort => windowPort.openWorkshopWindow(),
}, {
  id: "meshTrial",
  windowKind: "standard",
  openMode: "native",
  requiresEvents: false,
  page: "mesh-trial.html",
  window: "mesh-trial",
  command: "open_mesh_trial_window",
  menus: {
    main: { label: "动态立绘试用" },
    panel: { label: "动态立绘试用", className: "action-btn", title: "打开独立动态立绘试用，不改变主宠" },
  },
  available: platform => platform.isTauriRuntime,
}];

/** Ordinary windows keep their owner's save, status and snapshot steps. */
export function openDesktopFeature(feature, { platform, window: windowPort }) {
  if (feature.open) return feature.open(windowPort);
  if (feature.available(platform)) return platform.tauriCall(feature.command, {});
}

/** Keep both menus in their original position; listeners belong to the caller. */
export function mountFeatureMenu(document, surface, features = desktopFeatures) {
  return features.flatMap(feature => {
    const menu = feature.menus[surface];
    const anchor = document.querySelector(`[data-feature-menu="${surface}-${feature.id}"]`);
    if (!anchor) return [];
    const button = document.createElement("button");
    button.type = "button";
    button.id = `${surface === "panel" ? "btn" : "open"}-${feature.id}`;
    if (menu.className) button.className = menu.className;
    if (menu.title) button.title = menu.title;
    if (menu.icon) {
      button.innerHTML = `${menu.icon}<span></span>`;
      button.querySelector("span").textContent = menu.label;
    } else button.textContent = menu.label;
    anchor.before(button);
    return [{ feature, button }];
  });
}
