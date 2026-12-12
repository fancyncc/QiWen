import { expect, test, type Page } from "@playwright/test";

async function register(page: Page) {
  await page.goto("/login");
  await page.getByRole("tab", { name: "注册", exact: true }).click();
  await page.getByLabel("用户名", { exact: true }).fill(`browser_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`);
  await page.getByLabel("密码", { exact: true }).fill("synthetic-browser-password");
  await page.getByLabel("确认密码", { exact: true }).fill("synthetic-browser-password");
  await page.getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/chat/);
}

async function send(page: Page, text: string) {
  await page.getByPlaceholder("请描述您的症状...").fill(text);
  await page.getByRole("button", { name: "发送", exact: true }).click();
}

test("默认本人、复合消息与发布后的四阶段说明", async ({ page }) => {
  await register(page);
  await send(page, "失眠三天，白天疲劳。另外湿热质是什么意思？不用查古籍");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
  await page.getByText("查看四阶段依据", { exact: true }).click();
  await expect(page.getByRole("list", { name: "四阶段执行情况" })).toContainText("已执行");
  await expect(page.locator("main")).not.toContainText("本次主要为谁咨询");
  await expect(page).toHaveURL(/\/chat\/[^/]+$/);
  await page.reload();
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
});

test("疾病史和家族史保存新版本并可查看旧版本", async ({ page }) => {
  await register(page);
  await page.getByText("用户信息", { exact: false }).first().click();
  await page.getByRole("button", { name: "编辑疾病史与家族史" }).click();
  await page.getByLabel("疾病史", { exact: true }).fill("合成疾病史记录");
  await page.getByLabel("家族史", { exact: true }).fill("合成家族史记录");
  await page.getByRole("button", { name: "保存新版本" }).click();
  await expect(page.getByText("疾病史：合成疾病史记录", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "查看画像版本" }).click();
  await expect(page.getByLabel("画像历史版本")).toContainText("版本 1");
  await expect(page.getByLabel("画像历史版本")).toContainText("版本 2");
});

test("新聊天不恢复旧聊天内容或待答状态", async ({ page }) => {
  await register(page);
  const original = "本人失眠三天，白天疲劳，不用查古籍";
  await send(page, original);
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
  await page.getByRole("button", { name: "新对话", exact: true }).click();
  await expect(page.locator("main")).not.toContainText(original);
  await send(page, "你好");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
  await expect(page.locator("main")).not.toContainText(original);
});

for (const item of [
  { outcome: "no_match", retry_count: 0, text: "未找到相关证据" },
  { outcome: "retry_exhausted", retry_count: 3, text: "重试次数已用完，未取得有效结果" },
]) {
  test(`工具进度准确展示 ${item.outcome}`, async ({ page }) => {
    await register(page);
    // Controlled progress response tests the real browser projection; the
    // consultation itself still runs against the isolated application.
    await page.route("**/api/runs/*/replay?*", async route => {
      await route.fulfill({ json: { status: "completed", timeline: [{ sequence: 1, type: "agent.observation", tool: "search_classics", status: "success", ...item }], stage_acceptances: [] } });
    });
    await send(page, "本人失眠三天，白天疲劳，不用查古籍");
    const summary = page.getByText(/取证与验收/).first();
    await expect(summary).toBeVisible();
    await summary.click();
    await expect(page.getByText(item.text, { exact: false })).toBeVisible();
    await expect(page.locator("main")).not.toContainText("查询古籍：已返回结果");
  });
}

test("紧急规则命中暂停主链", async ({ page }) => {
  await register(page);
  await send(page, "本人现在胸痛、呼吸困难");
  await expect(page.locator("main")).toContainText(/急救|医疗机构/);
  await expect(page.getByRole("status", { name: "审核验收结果" })).toContainText("未完成四阶段主链");
});

test("最终事件丢失后刷新可从已提交消息恢复", async ({ page }) => {
  await register(page);
  await page.route("**/api/chat?stream=true", async route => {
    const response = await route.fetch();
    const text = await response.text();
    const withoutFinal = text.split("\n\n").filter(event => !event.includes('"type": "answer.final"') && !event.includes('"type":"answer.final"')).join("\n\n") + "\n\n";
    await route.fulfill({ response, body: withoutFinal });
  });
  await send(page, "本人失眠三天，白天疲劳，不用查古籍");
  await expect(page.getByRole("button", { name: "发送", exact: true })).toBeVisible({ timeout: 60_000 });
  await expect(page).toHaveURL(/\/chat\/[^/]+$/);
  await page.reload();
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
  await expect(page.locator("main").getByText("本人失眠三天，白天疲劳，不用查古籍", { exact: true })).toHaveCount(1);
});

test("普通账号访问运行诊断被拒绝", async ({ page }) => {
  await register(page);
  await send(page, "你好");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
  await page.goto("/ops/runs/synthetic-denied-run");
  await expect(page.locator("main").getByRole("alert")).toContainText("需要运行诊断权限");
  await expect(page.getByText("运行状态与预算", { exact: true })).toHaveCount(0);
});

test("更正保留旧版本且只能在原聊天召回", async ({ page }) => {
  await register(page);
  await send(page, "失眠三天，白天疲劳，不用查古籍");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toHaveCount(1);
  await send(page, "更正一下，失眠不是三天，是五天，白天疲劳，不用查古籍");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toHaveCount(2);
  await send(page, "我之前说失眠多久？");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toHaveCount(3);
  const last = page.getByRole("region", { name: "问诊消息" });
  await expect(last).toContainText("本会话历史报告");
  await page.getByRole("button", { name: "新对话", exact: true }).click();
  await expect(page.locator("main").getByRole("heading", { name: "岐问问诊" })).toBeVisible();
  await send(page, "我之前说失眠多久？");
  await expect(page.locator("main")).toContainText("当前会话未找到可核验的相应历史事实记录");
});

test("停止生成后不展示未验收的答复", async ({ page }) => {
  await register(page);
  await send(page, "失眠三天，白天疲劳，不用查古籍");
  await page.getByRole("button", { name: "停止生成", exact: true }).click();
  await expect(page.getByRole("button", { name: "发送", exact: true })).toBeVisible();
  await expect(page.locator("main")).toContainText("已停止");
});

test("切换聊天清除待发送附件，迟到的上传响应不会带入新聊天", async ({ page }) => {
  await register(page);
  await send(page, "你好");
  await expect(page.getByRole("status", { name: "审核验收结果" })).toBeVisible();
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let acknowledged!: () => void;
  const acknowledgement = new Promise<void>(resolve => { acknowledged = resolve; });
  await page.route("**/api/upload", async route => {
    const response = await route.fetch();
    acknowledged();
    await gate;
    await route.fulfill({ response });
  });
  await page.locator('input[type="file"]').setInputFiles({ name: "synthetic-old-chat.txt", mimeType: "text/plain", buffer: Buffer.from("synthetic attachment") });
  await acknowledgement;
  await page.getByRole("button", { name: "新对话", exact: true }).click();
  await expect(page.locator("main").getByRole("heading", { name: "岐问问诊" })).toBeVisible();
  const uploadResponse = page.waitForResponse(response => response.url().endsWith("/api/upload"));
  release();
  await (await uploadResponse).finished();
  await expect(page.locator("main")).not.toContainText("synthetic-old-chat.txt");
  await expect(page.getByRole("button", { name: "上传病历文件", exact: true })).toBeEnabled();
  const sent = page.waitForRequest(request => request.url().includes("/api/chat?stream=true"));
  await send(page, "你好");
  expect((await sent).postDataJSON().files).toEqual([]);
});
