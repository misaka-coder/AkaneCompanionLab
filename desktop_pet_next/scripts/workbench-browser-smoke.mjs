// Runs the actual workbench page, with explicit local demo data and no backend.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { createServer } from "vite";

const { chromium } = await import(
  process.env.AKANE_PLAYWRIGHT_MODULE || "playwright"
);
const server = await createServer({ server: { host: "127.0.0.1", port: 0 } });
const output = resolve("tmp/workbench-smoke");
let browser;
try {
  await mkdir(output, { recursive: true });
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({
    channel: process.env.AKANE_BROWSER_CHANNEL || "msedge",
    headless: true,
  });
  const page = await browser.newPage({
    viewport: { width: 1600, height: 1000 },
    reducedMotion: "reduce",
  });
  page.setDefaultTimeout(8000);
  const errors = [],
    outsideRequests = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (!request.url().startsWith(origin) && !request.url().startsWith("data:"))
      outsideRequests.push(request.url());
  });
  await page.goto(`${origin}workbench.html?demo=1`, { timeout: 30000 });
  await page.getByRole("heading", { name: "樱花街角", exact: true }).waitFor();
  assert.equal(
    await page.getByRole("complementary", { name: "资源面板" }).count(),
    0,
  );
  assert.equal(
    (await page.getByText("场景助手", { exact: true }).count()) > 0,
    true,
  );
  await page.screenshot({ path: resolve(output, "desktop.png") });

  await page
    .locator(".tool-entry summary")
    .filter({ hasText: "读取文件" })
    .click();
  await page.getByRole("button", { name: "打开文件", exact: true }).click();
  await page.getByRole("complementary", { name: "资源面板" }).waitFor();
  await page
    .locator(".source-content")
    .filter({ hasText: "export function disposeScene" })
    .waitFor();
  const splitter = page.getByRole("separator", { name: "调整资源面板宽度" });
  await splitter.focus();
  await page.keyboard.press("ArrowLeft");
  assert.equal(await splitter.getAttribute("aria-valuenow"), "464");
  await page.getByRole('button', { name: '外观设置', exact: true }).click();
  await page.getByLabel('日夜模式').selectOption('dark');
  await page.getByRole('button', { name: '关闭外观设置' }).click();
  await page.screenshot({path:resolve(output,'dark-code.png')});
  assert.equal(await page.locator('.source-content .hljs-keyword').count()>0,true);
  await page.getByRole('button', { name: '外观设置', exact: true }).click();
  await page.getByLabel('日夜模式').selectOption('light');
  await page.getByRole('button', { name: '关闭外观设置' }).click();
  await page.getByRole("button", { name: "关闭资源面板" }).click();
  await page.getByRole("button", { name: "场景预览.svg" }).click();
  await page.getByRole('dialog', { name: '图片放大预览' }).waitFor();
  await page.waitForFunction(
    () => document.querySelector(".iv-image")?.naturalWidth > 0,
  );
  await page.getByLabel('图片缩放').selectOption('1');
  await page.getByRole("button", { name: "放大图片" }).click();
  assert.equal(
    await page.locator('.iv-image').evaluate(e => e.getBoundingClientRect().width),
    1125,
  );
  await page.getByLabel('图片缩放').selectOption('fit');
  assert.equal(await splitter.count(), 0, 'Images do not reserve sidebar layout');
  await page.screenshot({ path: resolve(output, "preview.png") });
  await page.getByRole("button", { name: "关闭图片预览" }).click();

  await page
    .locator(".tool-entry summary")
    .filter({ hasText: "修改文件" })
    .click();
  await page.getByRole("button", { name: "查看差异" }).click();
  assert.equal(
    await page
      .getByRole("tab", { name: "改动", exact: true })
      .getAttribute("aria-selected"),
    "true",
  );
  await page.locator(".diff-content .added").first().waitFor();
  await page.getByRole("button", { name: "关闭资源面板" }).click();
  await page.getByRole("button", { name: "index.html" }).click();
  assert.equal(
    await page.locator(".resource-panel iframe").getAttribute("sandbox"),
    "",
  );
  await page
    .frameLocator(".resource-panel iframe")
    .getByRole("heading", { name: "樱花街角", exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  assert.equal(
    await page.getByRole("complementary", { name: "资源面板" }).count(),
    0,
  );

  await page.getByRole("button", { name: "重命名会话" }).click();
  await page.getByLabel("会话名称").fill("樱花街角 · 第二轮调整");
  await page.getByRole("button", { name: "保存名称" }).click();
  await page
    .getByRole("heading", { name: "樱花街角 · 第二轮调整", exact: true })
    .waitFor();
  assert.equal(await page.locator(".tool-entry").count(), 4);

  await page.keyboard.press("Control+n");
  await page
    .getByLabel("会话名称")
    .fill("一个很长的会话名称用来检查侧栏和窗口标题的截断与排版");
  await page.getByRole("button", { name: "创建会话", exact: true }).click();
  await page.locator(".conversation-empty h1").filter({hasText:"一个很长的会话名称"}).waitFor();
  assert.equal(await page.locator(".tool-entry").count(), 0);
  const draft = page.getByRole("textbox", { name: "消息内容" });
  await draft.fill("这是一条尚未发送的草稿。");
  await page.getByRole("button", { name: /^日常对话/ }).click();
  assert.equal(await draft.inputValue(), "");
  await page
    .getByRole("button", {
      name: "一个很长的会话名称用来检查侧栏和窗口标题的截断与排版",
      exact: false,
    })
    .click();
  assert.equal(await draft.inputValue(), "这是一条尚未发送的草稿。");
  await page.getByRole("button", { name: "发送示例消息" }).click();
  await page.locator(".conversation-message.user").filter({hasText:"这是一条尚未发送的草稿。"}).waitFor();
  assert.equal(await draft.inputValue(), "");
  assert.equal(await page.locator(".workbench-header").getByRole("button", { name: /归档|恢复/ }).count(), 0);
  await page.getByRole("button", { name: "归档当前会话", exact: true }).click();
  await page.getByRole("button", { name: "确认归档", exact: true }).click();
  await page.getByRole("button", { name: /^已归档会话/ }).click();
  await page
    .getByRole("button", {
      name: "一个很长的会话名称用来检查侧栏和窗口标题的截断与排版",
      exact: false,
    })
    .click();
  assert.equal(await draft.isDisabled(), true);
  await page.getByRole("button", { name: "恢复当前会话", exact: true }).click();
  await page.getByRole("button", { name: "返回会话列表" }).click();

  await page
    .getByRole("button", { name: "整理代码职责", exact: false })
    .click();
  await page.getByRole("tab", { name: "轨迹", exact: true }).click();
  const failedTool = page.locator('.tool-entry[data-status="failed"]').first();
  await failedTool.waitFor();
  assert.equal(await failedTool.evaluate((el) => el.open), false);
  await failedTool.locator("summary").click();
  await page
    .locator(".tool-output.is-error")
    .filter({ hasText: "directory_not_found" })
    .waitFor();
  assert.equal(await page.locator(".exit-code").count(), 0);

  await page.getByRole('button', { name: '搜索会话', exact: true }).click();
  await page
    .getByRole("textbox", { name: "搜索会话或当前文件" })
    .fill("完全不存在的关键词");
  await page.getByText("没有找到匹配项。").waitFor();
  await page.getByRole("textbox", { name: "搜索会话或当前文件" }).fill("");
  await page.getByRole('button', { name: '关闭搜索' }).click();
  await page
    .getByRole("button", { name: "樱花街角 · 第二轮调整", exact: false })
    .click();
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByRole("button", { name: "场景预览.svg" }).click();
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
    true,
  );
  assert.equal(
    await page.locator('.send-button').isVisible(),
    true,
  );
  await page.screenshot({ path: resolve(output, "compact.png") });
  await page.setViewportSize({ width: 800, height: 700 });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
    true,
  );
  await page.getByRole("button", { name: "关闭图片预览" }).click();
  await page.getByRole("button", { name: "停止示例运行" }).click();
  await page
    .getByRole("status")
    .filter({ hasText: "示例运行已停止" })
    .waitFor();
  assert.equal(
    await page.locator('.tool-entry[data-status="running"]').count(),
    0,
  );
  assert.deepEqual(errors, []);
  assert.deepEqual(outsideRequests, []);
  console.log(`workbench browser smoke passed; screenshots: ${output}`);
} finally {
  await browser?.close();
  await server.close();
}
