import type { WorkbenchData } from "./models";
import sceneUrl from "../resources/spring-preview.svg";

/** All names, tool results and files below are hand-authored layout examples. */
export function demoFixture(): WorkbenchData {
  return {
    sessions: [
      {
        id: "character",
        name: "日常对话",
        speaker: "塞西莉亚",
        kind: "character",
        status: "idle",
        archived: false,
        model: "角色模型预设",
      },
      {
        id: "scene",
        name: "樱花街角",
        speaker: "场景助手",
        kind: "agent",
        status: "running",
        archived: false,
        model: "工作模型预设",
      },
      {
        id: "search",
        name: "搜索工具接入",
        speaker: "开发助手",
        kind: "agent",
        status: "completed",
        archived: false,
        model: "工作模型预设",
      },
      {
        id: "audit",
        name: "整理代码职责",
        speaker: "代码助手",
        kind: "agent",
        status: "failed",
        archived: false,
        model: "工作模型预设",
      },
      {
        id: "archived",
        name: "上一次布局讨论",
        speaker: "设计助手",
        kind: "agent",
        status: "completed",
        archived: true,
        model: "工作模型预设",
      },
    ],
    messages: {
      character: [
        {
          id: "hello",
          role: "assistant",
          speaker: "塞西莉亚",
          time: "14:18",
          text: "这里是我们的日常对话。也可以在左边新建一个工作会话，单独讨论、执行任务。",
        },
      ],
      scene: [
        {
          id: "request",
          role: "user",
          speaker: "我",
          time: "14:20",
          text: "把樱花街角的电车速度放慢一些，检查花瓣动画，再把文件交给我。",
        },
        {
          id: "work",
          role: "assistant",
          speaker: "场景助手",
          time: "14:20",
          text: "我会先调整动画参数，再检查预览效果。页面和修改说明会放在一起，方便你继续调整。",
          tools: [
            {
              id: "read",
              name: "读取文件",
              target: "scene.js · 120–210 行",
              status: "completed",
              duration: "0.1 秒",
              input: { path: "scene.js", start_line: 120, end_line: 210 },
              output:
                "const tramSpeed = 0.8;\nconst petalCount = 180;\n// Animation loop…",
              resourceId: "code",
            },
            {
              id: "edit",
              name: "修改文件",
              target: "scene.js",
              status: "completed",
              duration: "0.2 秒",
              input: { path: "scene.js", changes: "+3 −2" },
              output: "已更新电车速度与花瓣数量。",
              resourceId: "diff",
            },
            {
              id: "build",
              name: "执行命令",
              target: "npm run build",
              status: "completed",
              duration: "1.4 秒",
              input: { command: "npm run build", cwd: "sakura-corner" },
              output:
                "> sakura-corner build\n> vite build\n\n✓ 42 modules transformed.\n✓ built in 1.4s",
              exitCode: 0,
            },
            {
              id: "capture",
              name: "检查预览",
              target: "浏览器截图",
              status: "running",
              input: { page: "本地场景预览", action: "screenshot" },
              output: "尚未返回结果。",
            },
          ],
          resources: ["image", "readme", "html"],
        },
        {
          id: "handoff",
          role: "event",
          speaker: "场景助手 → 塞西莉亚",
          time: "14:22",
          text: "已发送进度 · 等待显式回复",
        },
      ],
      search: [
        {
          id: "search-result",
          role: "assistant",
          speaker: "开发助手",
          time: "昨天",
          text: "搜索与正文抓取已接入。这里展示完成任务的阅读状态；实际运行时会保留对应工具记录和文件。",
        },
      ],
      audit: [
        {
          id: "audit-result",
          role: "assistant",
          speaker: "代码助手",
          time: "昨天",
          text: "检查在读取目录时中断，尚未修改文件。",
          tools: [
            {
              id: "failed",
              name: "读取目录",
              target: "example/missing",
              status: "failed",
              input: { path: "example/missing" },
              output: "directory_not_found：指定的示例目录不存在。",
            },
          ],
        },
      ],
      archived: [
        {
          id: "archive-result",
          role: "assistant",
          speaker: "设计助手",
          time: "上周",
          text: "归档保留会话内容。恢复后可以继续讨论。",
        },
      ],
    },
    resources: {
      character: [],
      search: [],
      audit: [],
      archived: [],
      scene: [
        {
          id: "image",
          name: "场景预览.svg",
          path: "sakura-corner/preview.svg",
          kind: "image",
          description: "静态示例插图 · 可缩放查看",
          content: "",
          url: sceneUrl,
        },
        {
          id: "readme",
          name: "开发说明.md",
          path: "sakura-corner/README.md",
          kind: "markdown",
          description: "Markdown 示例文件",
          content:
            "# 樱花街角\n\n## 本次调整\n\n- 降低电车行驶速度。\n- 减少花瓣数量，保持画面流畅。\n- 预览关闭后释放动画资源。\n\n## 查看方式\n\n打开 index.html 查看页面。\n\n这是一份布局示例，并非真实开发产物。",
        },
        {
          id: "code",
          name: "scene.js",
          path: "sakura-corner/scene.js",
          kind: "code",
          description: "JavaScript · 示例源码",
          content:
            "const tramSpeed = 0.45;\nconst petalCount = 120;\n\nexport function updateScene(delta) {\n  tram.position.x += tramSpeed * delta;\n  petals.update(delta);\n}\n\nexport function disposeScene() {\n  cancelAnimationFrame(animationId);\n  renderer.dispose();\n}",
        },
        {
          id: "diff",
          name: "scene.js",
          path: "sakura-corner/scene.js",
          kind: "diff",
          description: "本次编辑示例 · 非工作区 Git 统计",
          content:
            "--- a/scene.js\n+++ b/scene.js\n@@ -12,2 +12,3 @@ 动画参数\n-const tramSpeed = 0.8;\n+const tramSpeed = 0.45;\n-const petalCount = 180;\n+const petalCount = 120;\n+// Stop owned rendering when preview closes.",
        },
        {
          id: "html",
          name: "index.html",
          path: "sakura-corner/index.html",
          kind: "html",
          description: "隔离的静态 HTML 示例 · 不执行脚本",
          content:
            "<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>樱花街角示例</title><style>body{margin:0;display:grid;place-content:center;min-height:100vh;background:#f6f3ef;color:#39434a;text-align:center;font:18px system-ui}small{color:#7c8388}span{font-size:64px}</style><span>🌸</span><h1>樱花街角</h1><p>一个安静的春日下午。</p><small>这是布局预览中的静态页面示例。</small></html>",
        },
      ],
    },
  };
}
