// Settings shell inside the real workbench page: gear switches the left column
// into settings navigation, the desk background stays behind it, no window opens.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { createServer } from "vite";

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || "playwright");
const server = await createServer({ server: { host: "127.0.0.1", port: 0 } });
const output = resolve("tmp/settings-shell-smoke");
let browser;
try {
  await mkdir(output, { recursive: true });
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, reducedMotion: "reduce" });
  page.setDefaultTimeout(8000);
  const errors = [];
  const outside = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (!request.url().startsWith(origin) && !request.url().startsWith("data:")) outside.push(request.url());
  });
  await page.goto(`${origin}workbench.html?demo=1`, { timeout: 30000 });
  await page.getByRole("heading", { name: "樱花街角", exact: true }).waitFor();

  const rail = page.getByRole("navigation", { name: "书桌功能导航" });
  assert.equal(await rail.getByRole("button").count(), 5, "rail keeps five real entries");
  assert.equal(await rail.getByRole("button", { name: "她的角落", exact: true }).count(), 1);
  assert.equal(await rail.getByRole("button", { name: "设置" }).count(), 1);
  // The appearance modal and the 角色 settings page are different things, so the
  // rail entry must not also be called 角色.
  assert.equal(await rail.getByRole("button", { name: "外观 · 书桌配色与背景" }).count(), 1);
  assert.equal(await rail.getByRole("button", { name: /角色/ }).count(), 0);
  await page.screenshot({ path: resolve(output, "01-chat.png") });

  await rail.getByRole("button", { name: "设置" }).click();
  const nav = page.getByRole("complementary", { name: "设置导航" });
  await nav.waitFor();
  assert.equal(await page.getByRole("complementary", { name: "会话导航" }).count(), 0, "session list is replaced");
  assert.equal(await page.getByRole("region", { name: "设置内容" }).count(), 1);
  assert.equal(await nav.locator(".settings-nav-row").count(), 10, "ten settings entries");
  assert.equal(await page.getByRole("heading", { name: "能力", exact: true }).count(), 1);
  assert.match(await page.locator(".desk-identity").innerText(), /设置 · 能力/);
  // No backend in demo: the page must say so instead of inventing numbers.
  assert.equal(await page.getByText("未连接后端，能力数据不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText(/%/).count(), 0, "no invented percentage metrics");
  await page.screenshot({ path: resolve(output, "02-settings-capabilities.png") });

  await nav.getByRole("button", { name: /感知/ }).click();
  await page.getByRole("heading", { name: "感知", exact: true }).waitFor();
  assert.match(await page.locator(".desk-identity").innerText(), /设置 · 感知/);
  // Every value on this page lives in the pet window. Without the live channel
  // the page must say it cannot change anything, not draw dead switches.
  assert.equal(
    await page
      .getByText("这一版的桌宠窗口没有开放实时通道，这一页只能看，不能改。", { exact: true })
      .count(),
    1,
  );
  assert.equal(await page.getByText("还没收到桌宠窗口的状态，这一页暂时没有可改的值。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "02b-settings-perception.png") });

  await nav.getByRole("button", { name: /执行节律/ }).click();
  await page.getByRole("heading", { name: "执行节律", exact: true }).waitFor();
  assert.equal(await page.getByText("未连接后端，执行节律设置不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "02d-settings-rhythm.png") });

  await nav.getByRole("button", { name: /桌宠外观/ }).click();
  await page.getByRole("heading", { name: "桌宠外观", exact: true }).waitFor();
  // Scale, opacity, outfit and expression all live in the pet window; without
  // the live channel the page must say which half it cannot read or change.
  assert.equal(
    await page
      .getByText("这一版的桌宠窗口没有开放实时通道，大小与透明度只能看，不能改。", { exact: true })
      .count(),
    1,
  );
  assert.equal(
    await page.getByText("没连上后端，读不到这个角色包的服装与表情。", { exact: true }).count(),
    1,
  );
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "02c-settings-appearance.png") });

  // Background must still be painted behind the settings view, not covered by a page wash.
  const painted = await page.evaluate(() => {
    const main = document.querySelector(".settings-main");
    const body = document.querySelector(".settings-body");
    const read = (el) => (el ? getComputedStyle(el).backgroundColor : "missing");
    const layer = document.querySelector(".workbench");
    const before = layer ? getComputedStyle(layer, "::before").backgroundImage : "missing";
    return { main: read(main), body: read(body), before };
  });
  assert.match(painted.before, /url\(/, "desk background layer still active");
  assert.ok(!/^rgb\(2[0-9]{2}, 2[0-9]{2}, 2[0-9]{2}\)$/.test(painted.main), "settings main is not an opaque wash");

  await nav.getByRole("button", { name: /模型/ }).click();
  await page.getByRole("heading", { name: "模型", exact: true }).waitFor();
  // Demo mode has no admin transport: the page must say so, not show fixtures.
  assert.equal(await page.getByText("未连接后端，模型配置不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "03-settings-model.png") });

  await nav.getByRole("button", { name: /系统/ }).click();
  await page.getByRole("heading", { name: "系统", exact: true }).waitFor();
  assert.equal(await page.getByRole("heading", { name: "电脑操作与个人 Chrome", exact: true }).count(), 1);
  assert.equal(
    await page.getByText("需要桌面原生窗口才能读写本机电脑操作与个人 Chrome。", { exact: true }).count(),
    1,
  );
  assert.equal(await page.getByText("未连接后端，运行状态不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "03b-settings-system.png") });

  await nav.getByRole("button", { name: /记忆/ }).click();
  await page.getByRole("heading", { name: "记忆", exact: true }).waitFor();
  assert.equal(await page.getByText("未连接后端，记忆设置不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "03c-settings-memory.png") });

  await nav.getByRole("button", { name: /声音/ }).click();
  await page.getByRole("heading", { name: "声音", exact: true }).waitFor();
  // The backend only feeds the service/voice list; the switches belong to the
  // pet window. Without either channel both halves must say so, not fake a value.
  assert.equal(
    await page
      .getByText("未连接后端，语音服务与声线读不到；下面这些开关仍然改的是桌宠窗口。", { exact: true })
      .count(),
    1,
  );
  assert.equal(
    await page
      .getByText("这一版的桌宠窗口没有开放实时通道，开关暂时不可用。", { exact: true })
      .count(),
    1,
  );
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "03d-settings-voice.png") });

  await nav.getByRole("button", { name: /角色/ }).click();
  await page.getByRole("heading", { name: "角色", exact: true }).waitFor();
  assert.equal(await page.getByText("未连接后端，角色设置不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "03e-settings-character.png") });

  await nav.getByRole("button", { name: /消息/ }).click();
  await page.getByRole("heading", { name: "消息", exact: true }).waitFor();
  assert.equal(await page.getByText("未连接后端，消息设置不可用。", { exact: true }).count(), 1);
  assert.equal(await page.getByText("这一页还没做。", { exact: true }).count(), 0);
  await page.screenshot({ path: resolve(output, "03f-settings-messages.png") });

  await nav.getByRole("button", { name: "返回对话" }).click();
  await page.getByRole("complementary", { name: "会话导航" }).waitFor();
  assert.equal(await page.getByRole("complementary", { name: "设置导航" }).count(), 0);
  await page.screenshot({ path: resolve(output, "04-back-to-chat.png") });

  // Gear is a toggle: second press returns to the conversation.
  await rail.getByRole("button", { name: "设置" }).click();
  await page.getByRole("complementary", { name: "设置导航" }).waitFor();
  await rail.getByRole("button", { name: "设置" }).click();
  await page.getByRole("complementary", { name: "会话导航" }).waitFor();

  await page.setViewportSize({ width: 900, height: 900 });
  await page.getByRole("navigation", { name: "书桌功能导航" }).getByRole("button", { name: "设置" }).click();
  await page.getByRole("complementary", { name: "设置导航" }).waitFor();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert.ok(overflow <= 1, `no horizontal overflow at 900px (got ${overflow})`);
  await page.screenshot({ path: resolve(output, "05-settings-900.png") });

  await page.goto(`${origin}workbench.html?demo=1&settings=1&settingsPage=system`, { timeout: 30000 });
  await page.getByRole("complementary", { name: "设置导航" }).waitFor();
  await page.getByRole("heading", { name: "系统", exact: true }).waitFor();
  assert.equal(await page.getByRole("heading", { name: "电脑操作与个人 Chrome", exact: true }).count(), 1);

  assert.deepEqual(errors, [], "no page errors");
  assert.deepEqual(outside, [], "no outside requests");
  console.log("settings shell check: ok");
} finally {
  await browser?.close();
  await server.close();
}
