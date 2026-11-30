// Build/diagnostic consistency, not a native permission generator.
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { desktopFeatures } from "../src/desktop-features.js";

const desktop = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const escaped = value => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// Inspect one command body so another window in secondary.rs cannot satisfy it.
function commandBody(text, command) {
  const header = new RegExp(`#[\\s]*\\[tauri::command\\]\\s*(?:pub(?:\\([^)]*\\))?\\s+)?(?:async\\s+)?fn\\s+${escaped(command)}\\s*\\([^)]*\\)[^{]*\\{`).exec(text);
  if (!header) return "";
  const start = header.index + header[0].length;
  let depth = 1, quoted = false, escapedChar = false;
  for (let index = start; index < text.length; index += 1) {
    const char = text[index];
    if (quoted) {
      if (escapedChar) escapedChar = false;
      else if (char === "\\") escapedChar = true;
      else if (char === '"') quoted = false;
    } else if (char === '"') quoted = true;
    else if (char === "{") depth += 1;
    else if (char === "}" && --depth === 0) return text.slice(start, index);
  }
  return "";
}

export function checkDesktopFeatures(root = desktop, features = desktopFeatures) {
  const read = name => existsSync(resolve(root, name)) ? readFileSync(resolve(root, name), "utf8") : "";
  const source = name => read(name).replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, "");
  const checks = [];
  const record = (feature, name, ok, detail) => checks.push({ id: feature.id, name, ok: Boolean(ok), detail: `${feature.id}: ${detail}` });
  const names = new Set();
  for (const feature of features) {
    const { id, page, window, command, windowKind } = feature;
    record(feature, "功能描述", !names.has(id) && typeof feature.available === "function" &&
      (windowKind === "docked" || windowKind === "standard") &&
      (windowKind === "docked" ? typeof feature.createController === "function" : feature.createController === undefined) &&
      (windowKind !== "standard" || typeof feature.open === "function" ||
        (feature.openMode === "native" && typeof command === "string" && command.length > 0)),
      "功能 ID 唯一，窗口种类/可用条件和实际打开动作必须明确；控制器仅在需要桥接时提供");
    names.add(id);
    const html = read(page);
    record(feature, "页面", html, `${page} 页面必须存在`);
    const scripts = [...html.matchAll(/<script\b[^>]*\bsrc=["']([^"']+)["']/g)].map(match => match[1]);
    record(feature, "页面脚本", scripts.length && scripts.every(path => existsSync(resolve(root, path.replace(/^\//, "")))) , `${page} 的脚本入口必须存在`);
    record(feature, "打包入口", source("vite.config.js").includes("desktopFeatures.map"), "Vite input 必须消费 desktopFeatures.map");
    const nativePath = resolve(root, "src-tauri/src/pet_windows");
    const module = existsSync(nativePath) && readdirSync(nativePath).find(name => name.endsWith(".rs") &&
      commandBody(source(`src-tauri/src/pet_windows/${name}`), command));
    record(feature, "窗口命令", module, `需要显式 #[tauri::command] ${command}`);
    const native = module ? commandBody(source(`src-tauri/src/pet_windows/${module}`), command) : "";
    const docked = windowKind === "docked";
    const windowPattern = docked ? `open_docked_window\\s*\\(\\s*&app\\s*,\\s*"${escaped(window)}"`
      : `WebviewWindowBuilder::new\\s*\\(\\s*&app\\s*,\\s*"${escaped(window)}"`;
    const pagePattern = `WebviewUrl::App\\s*\\(\\s*"${escaped(page)}"`;
    const focusPattern = `focus_existing_window\\s*\\(\\s*&app\\s*,\\s*"${escaped(window)}"`;
    record(feature, "窗口名", new RegExp(windowPattern).test(native) && (docked || new RegExp(focusPattern).test(native)), `${command} 的创建/聚焦 label 必须为 ${window}`);
    record(feature, "窗口页面", docked ? page === `${window}.html` : new RegExp(pagePattern).test(native), `${command} 必须加载 ${page}`);
    record(feature, "Rust 模块", module && new RegExp(`\\bmod\\s+${escaped(module.slice(0, -3))}\\s*;`).test(source("src-tauri/src/pet_windows/mod.rs")), "窗口实现必须接入 pet_windows 模块树");
    const handler = source("src-tauri/src/main.rs").match(/generate_handler!\[([\s\S]*?)\]\)/)?.[1] || "";
    record(feature, "命令注册", new RegExp(`\\b${escaped(command)}\\b`).test(handler), `${command} 必须显式登记在 main.rs generate_handler`);
    const capabilityPath = resolve(root, "src-tauri/capabilities");
    const permissions = new Set();
    if (existsSync(capabilityPath)) for (const name of readdirSync(capabilityPath).filter(name => name.endsWith(".json"))) {
      try {
        const capability = JSON.parse(read(`src-tauri/capabilities/${name}`));
        if (capability.windows.includes(window)) for (const value of capability.permissions) permissions.add(value);
      } catch { record(feature, "窗口权限文件", false, `${name} 不是有效窗口权限文件`); }
    }
    record(feature, "窗口授权", permissions.size, `${window} 必须在原 Tauri capabilities 中显式授权`);
    for (const action of ["close", "start-dragging"]) record(feature, `窗口权限 ${action}`, permissions.has(`core:window:allow-${action}`), `${window} 需要 core:window:allow-${action}`);
    if (feature.requiresEvents !== false) record(feature, "跨窗口事件", permissions.has("core:default") || permissions.has("core:event:default") ||
      ["listen", "emit-to"].every(action => permissions.has(`core:event:allow-${action}`)), "窗口需要事件监听/定向发送权限");
    for (const [surface, htmlPath, script] of [["main", "index.html", "src/pet/ui.js"], ["panel", "panel.html", "src/panel.js"]]) {
      record(feature, `${surface} 菜单`, read(htmlPath).includes(`data-feature-menu="${surface}-${id}"`) && feature.menus?.[surface]?.label && source(script).includes(`mountFeatureMenu(document, "${surface}")`), `${htmlPath} / ${script} 必须接入共享菜单描述`);
    }
    const app = source("src/pet/application.js");
    if (feature.createController) record(feature, "主窗口控制器组合", app.includes("desktopFeatures.filter(feature => feature.createController).map") && app.includes("feature.createController(") && app.includes("port.registerBridge()"), "application.js 必须显式注入控制器依赖并登记桥接");
    record(feature, "面板打开入口", source("src/pet/panel.js").includes("desktopFeatures.find") && source("src/pet/panel.js").includes("openDesktopFeature(feature"), "panel.js 必须沿描述分发原生命令");
    if (!feature.createController) continue;
    const controller = source(`src/pet/${id}.js`), pageScript = scripts.map(path => source(path.replace(/^\//, ""))).join("\n");
    const events = (text, method, target = "") => new Set([...text.matchAll(new RegExp(
      `\\b${method}\\s*\\(\\s*${target ? `["']${escaped(target)}["']\\s*,\\s*` : ""}["'](${escaped(window)}:[^"']+)["']`, "g"))].map(match => match[1]));
    for (const [name, sends, receives] of [["请求事件接线", events(pageScript, "emitTo", "main"), events(controller, "listen")],
      ["响应事件接线", events(controller, "emitTo", window), events(pageScript, "listen")]]) {
      record(feature, name, sends.size && receives.size && [...sends].every(event => receives.has(event)) && [...receives].every(event => sends.has(event)), "页面与主窗口跨窗事件必须配对");
    }
  }
  return checks;
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  const window = process.argv[process.argv.indexOf("--window") + 1];
  const features = process.argv.includes("--window") ? desktopFeatures.filter(feature => feature.window === window) : desktopFeatures;
  const checks = checkDesktopFeatures(desktop, features);
  if (process.argv.includes("--json")) console.log(JSON.stringify({ described: features.length > 0, checks }));
  else for (const check of checks) console.log(`${check.ok ? "OK" : "FAIL"} ${check.name}: ${check.detail}`);
  if (checks.some(check => !check.ok)) process.exitCode = 1;
}
