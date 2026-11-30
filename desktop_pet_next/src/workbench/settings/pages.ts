/**
 * Settings navigation registry. `ready` marks pages that actually read live
 * configuration; everything else is an explicit placeholder so the nav never
 * pretends a page exists.
 */
export type SettingsPageId =
  | "capabilities"
  | "perception"
  | "rhythm"
  | "appearance"
  | "character"
  | "model"
  | "voice"
  | "memory"
  | "messages"
  | "system";

export interface SettingsPageMeta {
  id: SettingsPageId;
  label: string;
  hint: string;
  icon: string;
  group: string;
  ready: boolean;
}

export const SETTINGS_GROUPS = ["她能做什么", "她是谁", "这间屋子"] as const;

export const SETTINGS_PAGES: SettingsPageMeta[] = [
  {
    id: "capabilities",
    label: "能力",
    hint: "工具与命令、插件、Skills、MCP、权限策略",
    icon: "capabilities",
    group: "她能做什么",
    ready: true,
  },
  {
    id: "perception",
    label: "感知",
    hint: "看屏幕、抓屏节奏与适度主动。开关住在桌宠窗口里",
    icon: "eye",
    group: "她能做什么",
    ready: true,
  },
  {
    id: "rhythm",
    label: "执行节律",
    hint: "长程任务里的阶段性提醒、触发条件、状态抑制与提示文案",
    icon: "compass",
    group: "她能做什么",
    ready: true,
  },
  {
    id: "character",
    label: "角色",
    hint: "当前角色包、立绘与表情。换角色在这页，改档案仍在角色工坊",
    icon: "user",
    group: "她是谁",
    ready: true,
  },
  {
    id: "appearance",
    label: "桌宠外观",
    hint: "她这个窗口画多大、多透，换哪套服装、试哪个表情",
    icon: "sparkles",
    group: "她是谁",
    ready: true,
  },
  {
    id: "model",
    label: "模型",
    hint: "默认配置与套用预设。会话级覆盖在输入框下沿",
    icon: "cpu",
    group: "她是谁",
    ready: true,
  },
  {
    id: "voice",
    label: "声音",
    hint: "语音服务状态与可用声线",
    icon: "volume",
    group: "她是谁",
    ready: true,
  },
  {
    id: "memory",
    label: "记忆",
    hint: "记忆范围，以及哪些群可以带回私聊",
    icon: "book",
    group: "她是谁",
    ready: true,
  },
  {
    id: "messages",
    label: "消息",
    hint: "各群主动搭话与识图/表情策略、本机 NapCat 扫码登录与通道自检",
    icon: "mail",
    group: "这间屋子",
    ready: true,
  },
  {
    id: "system",
    label: "系统",
    hint: "运行状态、要处理的事与服务连接",
    icon: "sliders",
    group: "这间屋子",
    ready: true,
  },
];

export function settingsPage(id: string): SettingsPageMeta {
  return SETTINGS_PAGES.find((page) => page.id === id) || SETTINGS_PAGES[0];
}

export function isSettingsPageId(id: string): id is SettingsPageId {
  return SETTINGS_PAGES.some((page) => page.id === id);
}
