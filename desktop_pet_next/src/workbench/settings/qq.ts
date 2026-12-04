/**
 * 消息页的「QQ 扫码登录」：本机 NapCat 的状态整形与提示。
 *
 * 执行发生在桌面进程里——只有它能启动这份受信任的本机 NapCat，并把带密钥的
 * 登录页直接交给系统浏览器。所以这个模块只做两件事：把返回值收成几个能渲染
 * 的布尔值，以及在失败时把原因码翻成能照着做的中文。
 *
 * 它有意不接收登录地址与密钥：那两个东西不该进入界面状态、日志或截图。
 */

import type { QqProfileInput } from './qq-profile';

export const QQ_SETUP_ACTIONS = {
  detect: "detect",
  select: "select",
  start: "start",
  openLogin: "openLogin",
} as const;

export type QqSetupAction = (typeof QQ_SETUP_ACTIONS)[keyof typeof QQ_SETUP_ACTIONS];
export type QqProfileAction = 'profileStatus' | 'profileSave' | 'profileDisable';

/** What the page is allowed to run. `openFolder` stays in the control center. */
export interface QqSetupPort {
  run(action: QqSetupAction | QqProfileAction, input?: QqProfileInput): Promise<unknown>;
}

export interface QqNativeState {
  /** The command itself answered with `ok: true`. */
  ok: boolean;
  status: string;
  installed: boolean;
  configured: boolean;
  webuiReady: boolean;
  /** Raw reason code, kept so the page can translate instead of guessing. */
  reason: string;
  botAccount: string;
  /** The install actually in use, shown so the owner can tell which one it is. */
  directory: string;
  /** This call started the shell, so its console window is the login entry. */
  launched: boolean;
  /** A launch happened moments ago and was not repeated. */
  recentLaunch: boolean;
  backendPort: number | null;
  onebotPort: number | null;
}

export type QqTone = "ok" | "warn" | "err" | "neutral";

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
const flag = (value: unknown) => value === true;
const port = (value: unknown) =>
  typeof value === "number" && Number.isInteger(value) && value > 0 && value < 65536 ? value : null;

/**
 * Only the fields the page renders survive. Anything else the native side might
 * add later — a login URL, a token, a filesystem path — is dropped here rather
 * than landing in reactive state.
 */
export function readQqNative(raw: unknown): QqNativeState {
  if (!isRecord(raw)) {
    return {
      ok: false,
      status: "unreadable",
      installed: false,
      configured: false,
      webuiReady: false,
      reason: "local_qq_unreadable",
      botAccount: "",
      directory: "",
      launched: false,
      recentLaunch: false,
      backendPort: null,
      onebotPort: null,
    };
  }
  const reason = text(raw.reason);
  return {
    ok: flag(raw.ok),
    status: text(raw.status) || (flag(raw.ok) ? "available" : "unavailable"),
    installed: flag(raw.installed),
    configured: flag(raw.configured),
    webuiReady: flag(raw.webuiReady),
    reason,
    botAccount: /^\d{5,20}$/.test(text(raw.botQq)) ? text(raw.botQq) : "",
    directory: text(raw.directory),
    launched: flag(raw.launched),
    recentLaunch: flag(raw.recentLaunch),
    backendPort: port(raw.backendPort),
    onebotPort: port(raw.onebotPort),
  };
}

const REASONS: Record<string, string> = {
  local_qq_settings_only: "这个窗口不能执行本机 QQ 操作。",
  local_qq_busy: "另一项 QQ 接入操作还在进行，等它结束再试。",
  local_qq_profile_failed: "无法读写这份便携实例的配置。请确认从原包启动、目录可写，再重新检查。",
  portable_qq_busy: "便携实例正在处理另一项配置，稍后重新检查。",
  portable_qq_binding_changed: "便携包和运行实例不匹配，请从原包重新打开。",
  portable_qq_external_manifest: "这份实例使用单独维护的 QQ 配置，书桌不会改写它。",
  portable_qq_invalid_bot: "机器人 QQ 号应为 5 至 20 位数字。",
  portable_qq_invalid_master: "主人 QQ 号应留空或填写与机器人不同的有效账号。",
  portable_qq_invalid_port: "请换一个有效的本机 OneBot 端口，不要占用后端端口。",
  portable_qq_credentials_unavailable: "当前 Windows 用户读不到这份实例的 QQ 凭据，请用原用户打开，或重新保存并配置 NapCat。",
  portable_qq_profile_invalid: "这份便携实例的 QQ 配置无法识别；请检查原包或从备份恢复。",
  portable_qq_profile_unavailable: "无法读取便携配置，请确认原包仍完整、目录可读写。",
  local_qq_windows_only: "本机启动目前只支持 Windows 的 NapCat Shell。",
  local_qq_binding_unavailable: "读不到当前桌宠绑定，重新打开书桌再试。",
  local_qq_binding_changed: "当前 Bot 或后端地址与本地启动配置不一致，切回本地 QQ Bot 再试。",
  local_qq_invalid_url: "本地 QQ 连接地址还没配置，用本地 QQ 启动入口重开桌宠。",
  local_qq_requires_loopback:
    "当前接的不是本机后端，扫码登录只能在本机做；这里不会去启动远端服务。",
  local_qq_launch_profile_missing:
    "这个桌宠窗口不是从本地 QQ 启动入口打开的，读不到本次连接配置；用那个入口重开后再试。",
  local_qq_unknown_action: "不认识的操作，页面和客户端版本可能不一致。",
  local_qq_unreadable: "没有读到本机 NapCat 的状态。",
  napcat_not_found: "没找到 NapCat；如果确实装了，点「选择 NapCat 目录」指定你信任的那一份。",
  napcat_multiple_installations: "找到不止一份 NapCat，请指定要用哪一份。",
  napcat_installation_incomplete: "这个目录不像完整的 NapCat Shell（缺启动文件或配置）。",
  napcat_path_escape: "所选目录不在允许范围内，已拒绝。",
  napcat_selection_running: "这份 NapCat 还在运行，先退出它才能更换目录。",
  napcat_selection_failed: "没能打开目录选择窗口，再试一次。",
  napcat_selection_invalid: "所选目录不可用。",
  napcat_config_missing: "NapCat 的配置文件不在，先确认安装是完整的。",
  napcat_config_unreadable: "读不了 NapCat 配置，检查一下文件权限。",
  napcat_config_invalid: "NapCat 配置认不出来，原配置没有被覆盖。",
  napcat_config_write_failed: "配置没写进去，检查权限后重试。",
  napcat_backup_failed: "没能先备份原配置，所以这次没有写。",
  napcat_account_config_missing:
    "这个 QQ 的 OneBot 配置还没生成：先在登录页扫码完成首次登录，退出 NapCat 后再点配置并启动。",
  napcat_restart_required:
    "NapCat 在跑，但连接配置不匹配。退出这份 NapCat 再点配置并启动；这里不会去关你现有的 QQ。",
  napcat_onebot_port_in_use: "OneBot 端口已被占用，可能已经有一份在跑；这里没有重复启动。",
  napcat_not_started: "登录页还没就绪，先启动 NapCat。",
  napcat_start_failed: "NapCat 启动失败，确认 QQ 已安装、这份 NapCat 可用。",
  napcat_webui_disabled: "NapCat 没启用登录管理页，检查它自己的 WebUI 配置。",
  napcat_webui_port_conflict: "登录管理端口被别的服务占了或变了，在 NapCat 里确认端口。",
  napcat_webui_unavailable: "登录管理页还没响应，过一会重新检查。",
  napcat_webui_token_missing: "NapCat 的登录密钥缺失，先修好它的 WebUI 配置。",
  napcat_open_failed: "没能打开页面或目录，检查系统默认浏览器与资源管理器。",
  picker_cancelled: "已取消目录选择。",
};

/** Reason code → one plain sentence the owner can act on. */
export function describeQqFailure(reason: string): string {
  const code = reason.trim();
  if (REASONS[code]) return REASONS[code];
  // A bare snake_case token is an unknown code (version mismatch); anything
  // else is already a sentence from the caller and is worth showing as is.
  if (!code) return "操作没有完成，先看上面检测到的状态再试。";
  return /^[a-z0-9_]+$/.test(code)
    ? `操作没有完成（${code}），先看上面检测到的状态再试。`
    : code;
}

export interface QqSetupStep {
  label: string;
  ok: boolean;
  note: string;
}

/** The three things this flow can actually know, in the order they happen. */
export function qqSetupSteps(state: QqNativeState | null): QqSetupStep[] {
  if (!state) return [];
  return [
    {
      label: "安装位置",
      ok: state.installed,
      note: state.installed
        ? state.directory || "已经找到一份完整的 NapCat Shell"
        : "还没确认安装位置",
    },
    {
      label: "扫码登录页",
      ok: state.webuiReady,
      note: state.webuiReady
        ? "管理页能访问，扫码要在那个页面里完成"
        : "还没起来，点「扫码登录」会拉起它的命令行窗口",
    },
    {
      label: "Akane 连接配置",
      ok: state.configured,
      note: state.configured ? "这份 NapCat 的连接配置和当前 Bot 对得上" : "还没确认对得上",
    },
  ];
}

/** One-line verdict; never claims login succeeded. */
export function qqSetupHeadline(state: QqNativeState | null): string {
  if (!state) return "还没检查本机 NapCat。";
  if (!state.ok) return `检查没完成：${describeQqFailure(state.reason)}`;
  if (!state.installed) return "没找到 NapCat 安装。";
  if (state.webuiReady) return "登录页就绪，可以打开它扫码。";
  return "NapCat 已装好，点「扫码登录」会拉起它的命令行窗口。";
}

export function qqSetupTone(state: QqNativeState | null): QqTone {
  if (!state) return "neutral";
  if (!state.ok || !state.installed) return "err";
  return state.webuiReady ? "ok" : "warn";
}

/**
 * The login button depends on having a shell, not on the page being up yet:
 * clicking it launches NapCat when needed. Nothing is enabled before the
 * native side has confirmed an installation.
 */
export function qqLoginEnabled(state: QqNativeState | null): boolean {
  return state?.installed === true;
}

/**
 * What just happened, said as an observation rather than a success claim.
 * Starting a process is not logging in, and opening a page is not either.
 */
export function qqActionNotice(action: QqSetupAction, after: QqNativeState): string {
  if (after.status === "cancelled") return describeQqFailure("picker_cancelled");
  if (!after.ok) return describeQqFailure(after.reason);
  if (action === QQ_SETUP_ACTIONS.select) return "已记下这份 NapCat 安装目录。";
  if (action === QQ_SETUP_ACTIONS.start) {
    if (after.launched) {
      return `已经把 NapCat 拉起来了，去它弹出的命令行窗口里扫码。${after.configured ? '连接配置也写好了。' : '首次登录后若配置仍未就绪，退出 NapCat，再点「只配置并启动」。'}`;
    }
    if (after.recentLaunch) {
      return "刚才已经拉起过 NapCat，去看那个命令行窗口里的二维码；这次没有重复启动。";
    }
    if (after.webuiReady) return "启动后登录页能访问了，接下来打开它扫码。";
    if (after.configured) {
      return "NapCat 已经在跑，配置也写好了；扫码去它自己的命令行窗口或登录页。";
    }
    return "首次登录还没完成：先扫码登录这个账号，退出 NapCat 后再点配置并启动。";
  }
  if (action === QQ_SETUP_ACTIONS.openLogin) {
    if (after.launched && after.webuiReady) {
      return "已拉起 NapCat 的命令行窗口，也把登录页交给了浏览器；二维码在这两处都能扫。打开不等于登录成功，扫完回来「重新检查」。";
    }
    if (after.launched) {
      return "已拉起 NapCat 的命令行窗口，扫那个窗口里的二维码登录。登录页没起来不影响扫码，扫完回来「重新检查」。";
    }
    if (after.recentLaunch) {
      return "刚才已经拉起过 NapCat，去看那个命令行窗口里的二维码；这次没有重复启动。";
    }
    return "已把登录页交给系统浏览器。打开页面不等于登录成功，扫完码回来重新检查。";
  }
  // A plain re-check needs no second sentence: the headline above it already
  // says what the state is, and repeating it reads like two different facts.
  return "";
}

/** Reading state is the `detect` action; there is no separate read route. */
export async function readQqSetup(port: QqSetupPort): Promise<QqNativeState> {
  return readQqNative(await port.run(QQ_SETUP_ACTIONS.detect));
}
