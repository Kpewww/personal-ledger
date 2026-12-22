import { readFileSync } from "node:fs";
import { test, expect } from "@playwright/test";
import type { Dashboard } from "../lib/data";

const dashboardFixture: Dashboard = JSON.parse(
  readFileSync("../../contracts/examples/dashboard.json", "utf8"),
);

test("app shell and offline page send framing protections", async ({ request }) => {
  for (const path of ["/", "/offline.html"]) {
    const response = await request.get(path);
    expect(response.status()).toBe(200);
    expect(response.headers()["x-frame-options"]).toBe("DENY");
    const directives = response.headers()["content-security-policy"].split("; ");
    expect(directives).toContain("frame-ancestors 'none'");
    expect(directives).toContain("frame-src https://cdn.plaid.com");
    expect(directives.find(d => d.startsWith("script-src "))).toContain(
      "https://cdn.plaid.com/link/v2/stable/link-initialize.js",
    );
  }
});

test("both charts reconcile and respond to desktop hover", async ({ page }) => {
  await page.goto("/");
  const plot = page.locator(".plot"),
    selector = page.getByRole("combobox", { name: "同期对照" });
  await expect(plot.locator("path")).toHaveCount(2);
  await expect(page.locator("main svg")).toHaveCount(2);
  await expect(plot.locator("circle")).toHaveCount(0);
  const current = await plot.locator("path").first().getAttribute("d");
  await expect(selector).toHaveValue("previous");
  for (const [value, end] of [
    ["previous", "$90.00"],
    ["january", "$77.00"],
    ["historical_mean", "$83.50"],
    ["2026-01", "$77.00"],
    ["2026-02", "$90.00"],
  ]) {
    await selector.selectOption(value);
    const rect = (await plot.boundingBox())!;
    await plot.hover({ position: { x: rect.width - 20, y: 100 } });
    await expect(page.getByRole("tooltip")).toContainText(end);
    await expect(page.getByRole("tooltip")).toContainText("$100.00");
    const guide = plot.locator("line[data-guide]");
    await expect(guide).toHaveCount(1);
    const [x1, x2, y1, y2] = await guide.evaluate((el) =>
      ["x1", "x2", "y1", "y2"].map((key) => parseFloat(el.getAttribute(key) ?? "")),
    );
    expect(x1).toBe(x2);
    expect(y2).toBeGreaterThan(y1);
    await expect(plot.locator("path").first()).toHaveAttribute("d", current!);
  }
  await expect(selector.locator("option:disabled")).toHaveCount(10);
  await plot.focus();
  await page.keyboard.press("Home");
  await expect(page.getByRole("tooltip")).toContainText("2026-03-01");
  const pie = (await page.locator(".pie").boundingBox())!;
  for (const [fraction, text] of [
    [0.7, "杂货　$70.00　60.9%"],
    [0.3, "餐饮　$45.00　39.1%"],
  ] as const) {
    await page.locator(".pie").hover({ position: { x: pie.width * fraction, y: pie.height / 2 } });
    await expect(page.getByRole("tooltip")).toHaveText(text);
  }
  await page.locator("summary").filter({ hasText: "餐饮" }).click();
  await expect(page.getByText("$30.00 · 66.7%")).toBeVisible();
});

test("mobile viewport, subscriptions, frozen report and touch", async ({
  browser,
}) => {
  const ctx = await browser.newContext({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    serviceWorkers: "block",
  });
  try {
    const page = await ctx.newPage();
    await page.goto("http://127.0.0.1:4317");
    const pie = page.locator(".pie");
    await pie.scrollIntoViewIfNeeded();
    const rect = (await pie.boundingBox())!;
    await page.touchscreen.tap(
      rect.x + rect.width * 0.7,
      rect.y + rect.height * 0.5,
    );
    await expect(page.getByRole("tooltip")).toContainText("60.9%");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await page.getByRole("link", { name: "订阅", exact: true }).click();
    await expect(
      page.getByRole("columnheader", { name: "本年", exact: true }),
    ).toBeVisible();
    await expect(page.getByText("结束日未知")).toBeVisible();
    await page.getByRole("link", { name: "报告", exact: true }).click();
    await expect(page.getByText("本周消费", {exact:true})).toBeVisible();
    await expect(page.locator(".brief-dates")).toContainText("共 7 天");
    await expect(page.getByRole("navigation")).toHaveAttribute("data-view", "reports");
    await expect(page.locator("main svg")).toHaveCount(0);
    await page.getByRole("link", { name: /查看详细报告/ }).click();
    await expect(page.getByText("本周重点", { exact: true })).toBeVisible();
    await expect(page.locator("main svg")).toHaveCount(2);
  } finally {
    await ctx.close();
  }
});

test("explicit simulated refresh, answer and save", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /账户与更新时间/ }).click();
  await expect(page.getByText(/App 上次成功读取/).first()).toBeVisible();
  await page.getByRole("button", { name: "向银行请求更新" }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "没有变化" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "提问", exact: true }).click();
  await page.getByRole("button", { name: "保存分析" }).click();
  await expect(page.getByText("已保存", { exact: true })).toBeVisible();
});

test("session expiry clears displayed private amounts", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator(".metrics")).toBeVisible();
  await page.route("**/api/v1/dashboard", (route) =>
    route.fulfill({ status: 401, json: { message: "请登录" } }),
  );
  await page.getByRole("button", { name: "刷新看板" }).click();
  await expect(page.locator(".metrics")).toHaveCount(0);
  await expect(page.getByRole("alert").filter({ hasText: "登录" })).toBeVisible();
});

test("dashboard keeps four cards and shows the categories in the checked-out contract", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator(".metrics article")).toHaveCount(4);
  const leader = page.locator(".metrics .leader");
  await expect(leader).toContainText("杂货");
  await expect(leader).toContainText("60.9%");
  await leader.getByRole("combobox").selectOption("year");
  if (dashboardFixture.categoryPeriods?.year?.coverage === "complete") {
    await expect(leader).toContainText("杂货");
    await expect(leader).toContainText("$165.00 · 占正分类 36.8%");
    await leader.getByRole("combobox").selectOption("week");
    await expect(leader).toContainText("$90.00 · 占正分类 66.7%");
  } else {
    await expect(leader.locator(".partial-note")).toContainText("部分覆盖");
  }
  await expect(page.locator(".stack")).toHaveCount(2);
});

test("a partially covered period still names the largest category with a caveat", async ({ page }) => {
  await page.route("**/api/v1/dashboard", async route => {
    const response = await route.fetch();
    const dashboard: Dashboard = await response.json();
    dashboard.categoryPeriods = {
      ...dashboard.categoryPeriods,
      year: {
        period: { from: "2026-01-01", through: dashboard.cutoff },
        coverage: "partial",
        categories: dashboard.spending.categories,
        pieDenominatorCents: dashboard.spending.pieDenominatorCents,
      },
    };
    await route.fulfill({ response, json: dashboard });
  });
  await page.goto("/");
  const leader = page.locator(".metrics .leader");
  await leader.getByRole("combobox").selectOption("year");
  await expect(leader.locator("strong")).toHaveText("杂货");
  await expect(leader).toContainText("2026-01-01");
  await expect(leader.locator(".partial-note")).toContainText("部分覆盖");
});

test("custom months keep unknown days blank and clip current-month comparisons", async ({ page }) => {
  // 契约 #10 起历史月是完整自然月（1 月 31 天、2 月 28 天）。把 1 月 31 日改成未知，验证留空而不补 0。
  await page.route("**/api/v1/dashboard", async route => {
    const response = await route.fetch();
    const dashboard = await response.json();
    const jan = dashboard.spending.series.find((s: {id: string}) => s.id === "full-2026-01");
    jan.points[30].cumulativeCents = null;
    await route.fulfill({response, json: dashboard});
  });
  await page.goto("/");
  await page.getByRole("button", {name:"自选月份"}).click();
  await expect(page.getByText("截至 6 日 · 共同覆盖 6 天")).toBeVisible();
  await page.getByRole("combobox", {name:"基准月份"}).selectOption("2026-01");
  await expect(page.getByText("按自然月 · 共同覆盖 28 天")).toBeVisible();
  await page.locator(".plot").press("End");
  await expect(page.getByRole("tooltip")).toContainText("未提供");
  await expect(page.getByRole("tooltip")).toContainText("已结束");
  await page.getByRole("button", {name:"自选月份"}).click();
  await expect(page.getByRole("combobox", {name:"同期对照"})).toHaveValue("previous");
});

test("duplicate bank exchange displays the server hint and offers reconnect on a ready connection", async ({ page }) => {
  const hint = "示例银行已经连接。如需更新授权，请使用“重新连接”。";
  await page.route("**/api/v1/dashboard", async route => {
    const response = await route.fetch();
    const dashboard = await response.json();
    await route.fulfill({response, json: {...dashboard, sourceMode: "connected"}});
  });
  await page.route("**/api/v1/connections/link-token", route => route.fulfill({
    status: 201, json: {linkToken: "synthetic", connectionId: null, mode: "create",
      environment: "sandbox", expiration: "2099-01-01T00:00:00Z"},
  }));
  await page.route("https://cdn.plaid.com/link/v2/stable/link-initialize.js", route => route.fulfill({
    contentType: "application/javascript",
    body: "window.Plaid = {create: ({onSuccess}) => ({open: () => onSuccess('synthetic'), destroy() {}})}",
  }));
  await page.route("**/api/v1/connections/exchange", route => route.fulfill({
    status: 409, json: {code: "UNSUPPORTED", message: hint},
  }));
  await page.goto("/");
  await page.getByRole("button", {name:"连接银行", exact:true}).click();
  await expect(page.getByRole("status").filter({hasText:hint})).toBeVisible();
  await expect(page.getByRole("button", {name:"重新连接", exact:true}).first()).toBeEnabled();
  await expect(page.getByRole("button", {name:"继续查询或重试"})).toHaveCount(0);
});

test("report job: authorize plan, review blog draft, approve and read frozen report", async ({ page }) => {
  await page.goto("/#reports");
  const card = page.locator(".job-card");
  await expect(card).toContainText("Plan 待放行");
  await expect(card).toContainText("2026年2月1日（周日） 至 2月28日（周六）");
  await card.getByRole("button", { name: "放行生成" }).click();
  await expect(card).toContainText("草稿待验收");
  const draft = card.locator(".draft-preview");
  await expect(draft.locator(".blog-title")).toHaveText(/^2026 年 2 月账目 · \d+ 月 \d+ 日生成$/);
  await expect(draft).toContainText("由规则模板撰写");
  // 重点数字加粗高亮；文稿里不出现说不清时间的“本期”
  await expect(draft.locator(".blog-lede strong.num")).toHaveText(["$172.50", "$16.50"]);
  await expect(draft.locator(".blog-section strong.num").first()).toHaveText("$182.50");
  await expect(draft).not.toContainText("本期");
  await expect(draft.locator(".blog-callout")).toHaveCount(0);   // 合成数据该月没有提示
  await card.getByRole("button", { name: "验收并冻结" }).click();
  await expect(page.locator(".job-card")).toHaveCount(0);
  await expect(page.getByRole("status").filter({ hasText: "已验收并冻结" })).toBeVisible();
  await page.locator("details.plain summary").click();
  const link = page.getByRole("link", { name: /2026 年 2 月账目 · / });
  await link.click();
  await expect(page.getByRole("heading", { name: "可疑支付提示" })).toBeVisible();
  await expect(page.getByText("这个月没有发现可疑支付。")).toBeVisible();
  await expect(page.locator(".blog-title")).toHaveText(/^2026 年 2 月账目 · /);
});

test("blog brief shows at most three alerts and the portal lists all", async ({ page }) => {
  const alerts = JSON.parse(readFileSync("../../contracts/examples/alerts.json", "utf8")).positive;
  const sample = JSON.parse(readFileSync("../../contracts/examples/report-job.json", "utf8")).report;
  const report = { ...sample, alerts, header: { ...sample.header, alertCount: alerts.length } };
  await page.route("**/api/v1/reports", route => route.fulfill({ json: { reports: [report.header] } }));
  await page.route("**/api/v1/reports/" + report.header.id, route => route.fulfill({ json: report }));
  await page.route("**/api/v1/report-jobs", route => route.fulfill({ json: { jobs: [] } }));
  await page.goto("/#reports");
  const brief = page.locator("article.blog");
  await expect(brief.locator(".blog-title")).toHaveText(report.brief.title);
  await expect(brief.locator(".blog-lede")).toHaveText(report.brief.lede);
  const callout = brief.locator(".blog-callout");
  await expect(callout.locator(".alert-item")).toHaveCount(3);
  await expect(callout.locator(".alert-warn")).toHaveCount(2);
  await expect(callout).toContainText("示例家电 单笔 $350.00");
  await callout.getByRole("link", { name: "还有 3 条提示，见详细报告 →" }).click();
  await expect(page.getByRole("heading", { name: "可疑支付提示" })).toBeVisible();
  await expect(page.locator(".alerts").first().locator(".alert-item")).toHaveCount(6);
});

test("old reports without brief fall back to the classic brief", async ({ page }) => {
  await page.goto("/#reports");
  await expect(page.locator("article.brief")).toContainText("个人资产周报");
  await expect(page.locator("article.blog")).toHaveCount(0);
});

test("overview cards keep large amounts on one line and list runners-up", async ({ browser }) => {
  for (const opts of [{ viewport: { width: 1280, height: 900 } }, { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }]) {
    const ctx = await browser.newContext({ ...opts, serviceWorkers: "block" });
    const page = await ctx.newPage();
    const big = { ...dashboardFixture, netWorthCents: 6939945, outstandingCreditCardCents: 168637 };
    await page.route("**/api/v1/dashboard", route => route.fulfill({ json: big }));
    await page.goto("/");
    for (const card of await page.locator(".metrics article strong").all()) {
      const box = (await card.boundingBox())!;
      const size = await card.evaluate(el => parseFloat(getComputedStyle(el).fontSize));
      expect(box.height, await card.textContent() ?? "").toBeLessThan(size * 1.7);   // 一行
      expect(await card.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true); // 没被裁切
    }
    await expect(page.locator(".metrics article strong").nth(3)).toHaveText("$69,399.45");
    await page.locator(".runners-up summary").click();
    await expect(page.locator(".runners-up .balance-row")).toHaveCount(1);   // 本月正分类只有杂货、餐饮
    await expect(page.locator(".runners-up")).toContainText("2. 餐饮");
    await ctx.close();
  }
});

test("trend shows where the money went on the hovered day; pending items have their own panel", async ({ page }) => {
  await page.goto("/");
  const day = page.locator(".day-breakdown");
  await expect(day).toContainText("3 月 6 日（周五）花在哪");
  const plot = page.locator(".plot");
  const rect = (await plot.boundingBox())!;
  // 第 2 天（共 6 天）：x 约在 1/5 处（左侧留有坐标轴）
  await plot.hover({ position: { x: 66 + (rect.width - 81) * 0.2, y: 100 } });
  await expect(day).toContainText("3 月 2 日（周一）花在哪");
  await expect(day).toContainText("示例餐厅");
  await expect(day).toContainText("$50.00");
  const pending = page.locator(".pending-panel");
  await expect(pending.getByRole("heading", { name: "待入账" })).toBeVisible();
  await expect(pending).toContainText("银行还没正式入账的 1 笔");
  await expect(pending.locator(".pending-row")).toHaveCount(1);
  const issues = page.locator("section.panel", { has: page.getByRole("heading", { name: "待核实事项" }) });
  await expect(issues).not.toContainText("待入账");
});

test("pie tooltip shows colour, category, amount and share", async ({ page }) => {
  await page.goto("/");
  const pie = (await page.locator(".pie").boundingBox())!;
  await page.locator(".pie").hover({ position: { x: pie.width * 0.7, y: pie.height / 2 } });
  const tip = page.getByRole("tooltip");
  await expect(tip).toHaveText("杂货　$70.00　60.9%");
  await expect(tip.locator(".swatch")).toHaveCount(1);
});

test("one-click report generates a draft without waiting for the schedule", async ({ page }) => {
  await page.goto("/#reports");
  await page.getByRole("button", { name: "立即生成：近 7 天" }).click();
  await expect(page.getByRole("status").filter({ hasText: "草稿已生成" })).toBeVisible();
  await expect(page.locator(".job-card.job-draft").filter({ hasText: "周报" })).toHaveCount(1);
});

test("tiny-slice note keeps the category list aligned at desktop and phone widths", async ({ page }) => {
  const dashboard = structuredClone(dashboardFixture);
  dashboard.spending.categories.push(
    { id: "travel", label: "旅行", netCents: 123456, breakdown: [] },
    { id: "tiny", label: "娱乐", netCents: 1, breakdown: [] },
  );
  dashboard.spending.pieDenominatorCents = (dashboard.spending.pieDenominatorCents ?? 0) + 123457;
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: dashboard }));
  for (const width of [1024, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    await expect(page.locator(".pie-note")).toBeVisible();
    const row = page.locator(".category-list summary").filter({ hasText: "旅行" });
    const label = row.locator("span");
    await expect(label).toBeVisible();
    expect(await label.evaluate(el => el.getBoundingClientRect().height <= parseFloat(getComputedStyle(el).lineHeight) + 1)).toBe(true);
    expect(await row.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await expect(row).toContainText("$1,234.56");
    await page.locator(".category-list summary").filter({ hasText: "娱乐" }).click();
    await expect(page.getByText("占图中支出 <0.1%")).toBeVisible();
  }
});

test("daily details distinguish unavailable history from a confirmed empty day", async ({ page }) => {
  await page.route("**/api/v1/dashboard", route => route.fulfill({
    json: { ...dashboardFixture, spending: { ...dashboardFixture.spending, dayItems: [] } },
  }));
  await page.goto("/");
  const detail = page.locator(".day-breakdown");
  await expect(detail).toContainText("这天没有计入的消费");
  await page.getByRole("button", { name: "自选月份" }).click();
  await page.getByRole("combobox", { name: "基准月份" }).selectOption("2026-01");
  await page.locator(".plot").press("End");
  await expect(detail).toContainText("2026 年 1 月 31 日");
  await expect(detail).toContainText("这天的消费明细未提供");
});

test("expanding a category lists its individual transactions", async ({ page }) => {
  await page.goto("/");
  const dining = page.locator(".category-list > details").filter({ hasText: "餐饮" });
  await dining.locator(":scope > summary").click();
  const rows = dining.locator(".category-item");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("3/2");
  await expect(rows.nth(0)).toContainText("示例餐厅");
  await expect(rows.nth(0)).toContainText("$30.00");
  await expect(rows.nth(1)).toContainText("示例外卖平台");
  await expect(dining.locator(".category-items-note")).toHaveCount(0);   // 逐笔合计与分类净额一致
  const shopping = page.locator(".category-list > details").filter({ hasText: "购物" });
  await shopping.locator(":scope > summary").click();
  await expect(shopping.locator(".category-item b.refund")).toContainText("$5.00");
});

test("an expanded category shows every transaction without folding", async ({ page }) => {
  const dashboard = structuredClone(dashboardFixture);
  const items = Array.from({ length: 15 }, (_, i) => ({ merchant: `合成店${i + 1}`, categoryId: "dining", amountCents: 100 }));
  dashboard.spending.dayItems = [{ date: "2026-03-03", items }];
  dashboard.spending.categories = dashboard.spending.categories.map(c =>
    c.id === "dining" ? { ...c, netCents: 1500 } : c);
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: dashboard }));
  await page.goto("/");
  const dining = page.locator(".category-list > details").filter({ hasText: "餐饮" });
  await dining.locator(":scope > summary").click();
  await expect(dining.locator(".category-item")).toHaveCount(15);
  await expect(dining).not.toContainText("其余");
});

test("receipt push panel generates a ready-to-paste script once", async ({ page }) => {
  await page.goto("/");
  const panel = page.locator(".receipts");
  await expect(panel).toContainText("还没有生成脚本");
  await panel.getByRole("button", { name: "生成脚本" }).click();
  const box = panel.getByRole("textbox", { name: "收据推送脚本" });
  await expect(box).toHaveValue(/var TOKEN = 'demo-evidence-token-0123456789abcdef';/);
  await expect(panel).toContainText("脚本只显示这一次");
  await expect(panel).toContainText("已生成脚本");
  page.once("dialog", d => d.accept());
  await panel.getByRole("button", { name: "停用" }).click();
  await expect(panel).toContainText("还没有生成脚本");
});

test("phone widget panel shows a read-only token once and can revoke it", async ({ page }) => {
  await page.goto("/");
  const panel = page.locator(".phone-widget");
  await expect(panel).toContainText("还没有生成令牌");
  await panel.getByRole("button", { name: "生成令牌" }).click();
  await expect(panel.getByRole("textbox", { name: "小组件令牌" })).toHaveValue("demo-widget-token-0123456789abcdef");
  await expect(panel).toContainText("令牌只显示这一次");
  await expect(panel).toContainText("已生成令牌");
  page.once("dialog", d => d.accept());
  await panel.getByRole("button", { name: "作废" }).click();
  await expect(panel).toContainText("还没有生成令牌");
  await expect(panel.getByRole("textbox", { name: "小组件令牌" })).toHaveCount(0);
});

test("categories can switch to an earlier month and each transaction opens its details", async ({ page }) => {
  await page.goto("/");
  const panel = page.locator(".categories");
  await panel.getByRole("combobox", { name: "分类月份" }).selectOption("2026-02");
  await expect(panel.locator("h2")).toHaveText("2026 年 2 月消费分类");
  await expect(panel).toContainText("分类合计");
  const first = panel.locator(".category-list > details").first();
  await first.locator(":scope > summary").click();
  const item = first.locator(".category-item-detail").first();
  await item.locator("summary").click();
  await expect(item.locator(".item-facts")).toContainText("分类依据");
  await panel.getByRole("combobox", { name: "分类月份" }).selectOption("");
  await expect(panel.locator("h2")).toHaveText("本月消费分类");
});

test("subscriptions show the next due date and can be marked or added by hand", async ({ page }) => {
  const sent: unknown[] = [];
  await page.route("**/api/v1/subscriptions/marks", async (route) => {
    sent.push(route.request().postDataJSON());
    await route.continue();
  });
  await page.goto("/#subscriptions");
  const monthly = page.locator("section.panel", { has: page.getByRole("heading", { name: /月付/ }) }).first();
  await expect(monthly).toContainText("03/12 扣款");                  // 还没到扣款日，不显示“未扣款”
  await monthly.getByRole("button", { name: "已停" }).click();
  await expect(page.getByRole("status").filter({ hasText: "已把 示例月付会员 标为已停" })).toBeVisible();
  await page.getByRole("button", { name: "添加一个没被识别出来的订阅" }).click();
  await page.getByLabel("名称（和账单上的商户名一致）").fill("示例手动订阅");
  await page.getByLabel("金额（美元，可不填）").fill("20");
  await page.getByRole("button", { name: "添加", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "已添加 示例手动订阅" })).toBeVisible();
  expect(sent).toEqual([
    { action: "stopped", key: "示例月付会员" },
    { action: "active", name: "示例手动订阅", cadence: "monthly", amountCents: 2000 },
  ]);
});

test("unpaid cards are sorted by amount owed and show owed / limit; net worth shows its math", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.connections[1].accounts[1] = { ...d.connections[1].accounts[1], positionCents: -123456, creditLimitCents: 500000 };
  d.connections[0].accounts[1] = { ...d.connections[0].accounts[1], creditLimitCents: 550050 };
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const card = page.locator(".balance-card", { hasText: "未还信用卡" });
  const rows = card.locator(".balance-list > .balance-row");
  await expect(rows.nth(0)).toContainText("示例信用卡乙");
  await expect(rows.nth(0).locator("b")).toHaveText("$1,234.56 / $5,000");
  await expect(rows.nth(1).locator("b")).toHaveText("$120.00 / $5,500.50");
  const net = page.locator(".balance-card", { hasText: "已连接净资产" });
  const lines = net.locator(".networth-list > .balance-row");
  await expect(lines).toHaveText([
    "示例支票账户$1,000.00", "示例储蓄账户$400.00",          // 资产为正，从大到小
    "示例信用卡乙-$1,234.56", "示例信用卡甲-$120.00",        // 欠款为负，欠得多的在前
    "信用卡待入账-$8.00", "合计$1,292.00",                   // 分割线下是看板顶上的总额
  ]);
  await expect(net).not.toContainText("其余");
});

test("assistant chat changes rules and the page shows refresh times to the second", async ({ page }) => {
  await page.goto("/");
  const bar = page.locator(".sync-bar");
  await expect(bar).toContainText(/页面刷新于 \d{2}:\d{2}:\d{2}/);
  await expect(bar).toContainText("数据同步于");
  await expect(bar).toContainText("下次自动同步");
  const panel = page.getByRole("dialog", { name: "和管家说" });
  await expect(panel).toBeHidden();                                         // 平时只是右下角的小按钮
  await page.getByRole("button", { name: "打开管家对话" }).click();
  await expect(panel).toBeVisible();
  await expect(panel.getByRole("textbox", { name: "对管家说" })).toBeFocused();
  await panel.getByRole("textbox", { name: "对管家说" }).fill("转给示例朋友的 Zelle 是赠予");
  const dashboardReads = page.waitForRequest(r => r.url().includes("/api/v1/dashboard"));
  await panel.getByRole("button", { name: "发送" }).click();
  await expect(panel.locator(".from-user")).toHaveText("转给示例朋友的 Zelle 是赠予");
  await expect(panel.locator(".from-assistant").last()).toContainText("已修改：转给 示例朋友 的钱 → 赠予");
  await dashboardReads;                                                     // 有改动后自动重新读取看板
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await page.locator("a[href='#subscriptions']").first().click();
  await expect(page.getByRole("button", { name: "打开管家对话" })).toBeVisible();   // 每个页面都在
});

test("each pending item shows when it was spent", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.issues = d.issues.map(i => i.kind === "pending" ? { ...i, occurredAt: "2026-03-05T21:15:00Z" } : i);
  d.issues.push({ kind: "pending", text: "合成咖啡，尚无已入账记录。", amountCents: 450, includedInSpending: false,
    currentImpactCents: 0, occurredOn: "2026-03-04" });
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const rows = page.locator(".pending-panel .pending-row");
  await expect(rows.nth(0).locator("time")).toHaveText("3/5 13:15");       // 美西时间，新的在前
  await expect(rows.nth(1).locator("time")).toHaveText("3/4");             // 只有日期
  for (const row of await rows.all()) {                                    // 时间、商户、金额在同一行
    const [t, m, a] = await Promise.all(["time", "span", "b"].map(sel => row.locator(sel).boundingBox()));
    expect(Math.abs(t!.y - m!.y)).toBeLessThan(6);
    expect(Math.abs(a!.y - m!.y)).toBeLessThan(6);
    expect(t!.x).toBeLessThan(m!.x);
  }
});

test("pending charges show as a dashed placeholder in the trend and are tagged in the day list", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.spending.pendingDays = [{ date: "2026-03-04", totalCents: 1290, items: [{ merchant: "合成火锅", amountCents: 1290 }] }];
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  await expect(page.locator(".plot path[data-series='with-pending']")).toHaveCount(1);
  await expect(page.locator(".legend")).toContainText("含待入账 $12.90（未计入）");
  const plot = page.locator(".plot");
  const rect = (await plot.boundingBox())!;
  await plot.hover({ position: { x: 66 + (rect.width - 81) * 0.6, y: 100 } });   // 第 4 天（共 6 天）
  const day = page.locator(".day-breakdown");
  await expect(day).toContainText("3 月 4 日");
  await expect(day.locator(".day-row.pending")).toContainText("合成火锅");
  await expect(day.locator(".pending-tag")).toHaveText("待入账");
});

test("categories include pending by default, show the month total and let a category be left out", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.spending.pendingDays = [{ date: "2026-03-05", totalCents: 1790, items: [
    { merchant: "合成火锅", amountCents: 1290, categoryId: "dining" }, { merchant: "合成小店", amountCents: 500, categoryId: null }] }];
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const panel = page.locator(".categories");
  const total = panel.locator(".month-spent strong");
  await expect(total).toHaveText("$117.90");                                   // 已入账 $100 + 待入账 $17.90
  await expect(panel.locator(".month-spent small")).toContainText("待入账 $17.90");
  await expect(panel.locator(".category-list")).toContainText("待入账·类别未定");
  await panel.getByLabel("含待入账").uncheck();
  await expect(total).toHaveText("$100.00");
  await panel.getByLabel("含待入账").check();
  await panel.getByRole("button", { name: "去掉杂货" }).click();
  await expect(total).toHaveText("$47.90");
  await expect(panel.locator(".month-spent small")).toContainText("去掉 杂货 $70.00");
  await page.reload();
  await expect(page.locator(".categories .month-spent strong")).toHaveText("$47.90");   // 记在本机
  await page.locator(".categories").getByRole("button", { name: "全部加回" }).click();
  await expect(page.locator(".categories .month-spent strong")).toHaveText("$117.90");
  // 每天花费的柱子、近七日卡片上的本月和本年、第二第三默认展开
  await expect(page.locator(".daily-bars .daily-bar").first()).toBeAttached();
  await expect(page.locator(".week-more > div").nth(0)).toContainText(/本月\s*\$100\.00/);
  await expect(page.locator(".week-more > div").nth(1)).toContainText(/本年\s*\$428\.50/);
  await expect(page.locator(".runners-up")).toHaveAttribute("open", "");
});

test("each category keeps its own colour, also after another category is left out", async ({ page }) => {
  await page.goto("/");
  const panel = page.locator(".categories");
  const swatches = async () => Object.fromEntries(await panel.locator(".category-list > details > summary").evaluateAll(rows =>
    rows.map(r => [r.querySelector("span")?.textContent?.trim(), (r.querySelector(".swatch") as HTMLElement | null)?.style.background ?? null])));
  await expect(panel.locator(".category-list > details")).toHaveCount(3);
  const before = await swatches();
  const colours = Object.values(before).filter(Boolean);
  expect(colours.length).toBeGreaterThan(1);
  expect(new Set(colours).size).toBe(colours.length);                     // 互不相同
  await panel.getByRole("button", { name: "去掉杂货" }).click();
  const after = await swatches();
  for (const [name, colour] of Object.entries(after))
    if (name !== "杂货" && colour) expect(colour).toBe(before[name]);     // 其他类别颜色不变
  await panel.getByRole("button", { name: "加回杂货" }).click();
});

test("leaving a category out animates its pie slice away", async ({ page }) => {
  await page.goto("/");
  const panel = page.locator(".categories");
  await expect(panel.locator(".pie .slice-face")).toHaveCount(2);
  await panel.getByRole("button", { name: "去掉餐饮" }).click();
  await expect(panel.locator(".pie .slice-gone")).toHaveCount(1);          // 动画进行中：餐饮扇区正在收拢
  await expect(panel.locator(".pie .slice-gone")).toHaveCount(0, { timeout: 2000 });   // 很快结束
  await expect(panel.locator(".pie .slice-face")).toHaveCount(1);
  await panel.getByRole("button", { name: "加回餐饮" }).click();
  await expect(panel.locator(".pie .slice-face")).toHaveCount(2);
});

test("on day 1 with no posted data yet, pending still shows in the pie total and the trend; the year total fits", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.cutoff = "2026-03-01";
  const cur = d.spending.series.find(z => z.id === d.spending.currentSeriesId)!;
  cur.points = [{ day: 1, date: "2026-03-01", cumulativeCents: null, sampleCount: 0 }];
  d.month = { ...d.month, personalNetCents: null, categoryNetCents: null, zelleSplitCents: null, coverage: "unavailable" };
  d.spending.categories = [];
  d.spending.pieDenominatorCents = null;
  d.spending.dayItems = [];
  d.spending.pendingDays = [{ date: "2026-03-01", totalCents: 13996, items: [
    { merchant: "合成超市", amountCents: 10370, categoryId: "groceries" },
    { merchant: "合成餐馆", amountCents: 3346, categoryId: "dining" },
    { merchant: "合成交通", amountCents: 280, categoryId: "transport" }] }];
  d.year = { ...d.year!, personalNetCents: 10050432, coverage: "partial" };
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const cat = page.locator(".categories");
  await expect(cat.locator(".month-spent strong")).toHaveText("$139.96");
  await expect(cat.locator(".month-spent small")).toContainText("银行还没有本月数据");
  await expect(page.locator(".plot [data-series='with-pending-dot']")).toHaveCount(1);   // 只有 1 天：画一个点
  await expect(page.locator(".daily-bars .daily-bar.pending")).toHaveCount(1);
  const year = page.locator(".week-more > div").nth(1).locator("b");
  await expect(year).toHaveText("$100,504.32");
  expect(await year.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().right
    <= el.closest(".week-card")!.getBoundingClientRect().right)).toBe(true);
});

test("a single transaction can be left out of a category, the total and the pie", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.spending.pendingDays = [{ date: "2026-03-06", totalCents: 1290, items: [{ merchant: "合成火锅", amountCents: 1290, categoryId: "dining" }] }];
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const panel = page.locator(".categories");
  const total = panel.locator(".month-spent strong");
  await expect(total).toHaveText("$112.90");
  const groceries = panel.locator(".category-list > details").filter({ hasText: "杂货" });
  await groceries.locator("> summary > span").click();
  await groceries.getByRole("button", { name: "去掉 Weee! $40.00" }).click();
  await expect(total).toHaveText("$72.90");
  await expect(panel.locator(".month-spent small")).toContainText("去掉 1 笔 $40.00");
  await expect(groceries.locator("> summary > strong")).toHaveText("$30.00");
  await expect(groceries.locator("> small")).toContainText("已去掉 1 笔 $40.00");
  await expect(panel.locator(".pie .slice-face[aria-label^=\"杂货\"]")).toHaveAttribute("aria-label", /\$30\.00/);   // 饼图跟着变
  const dining = panel.locator(".category-list > details").filter({ hasText: "餐饮" });
  await dining.locator("> summary > span").click();
  await dining.getByRole("button", { name: "去掉 合成火锅 $12.90" }).click();   // 待入账的一笔也能去掉
  await expect(total).toHaveText("$60.00");
  await page.reload();
  await expect(page.locator(".categories .month-spent strong")).toHaveText("$60.00");   // 记在本机
  const again = page.locator(".categories .category-list > details").filter({ hasText: "杂货" });
  await again.locator("> summary > span").click();
  await again.getByRole("button", { name: "加回 Weee! $40.00" }).click();
  await expect(page.locator(".categories .month-spent strong")).toHaveText("$100.00");
  await page.locator(".categories").getByRole("button", { name: "全部加回" }).click();
  await expect(page.locator(".categories .month-spent strong")).toHaveText("$112.90");
});

test("this month's income shows in its own card: balance, income vs spending bars and the deposits", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.spending.incomeDays = [
    { date: "2026-03-02", totalCents: 300000, items: [{ merchant: "SYN EMPLOYER PAYROLL", amountCents: 300000 }] },
    { date: "2026-03-05", totalCents: 125, items: [{ merchant: "INTEREST PAYMENT", amountCents: 125 }] }];
  d.spending.pendingDays = [{ date: "2026-03-06", totalCents: 1290, items: [{ merchant: "合成火锅", amountCents: 1290, categoryId: "dining" }] }];
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const trend = page.locator(".trend");
  await expect(trend.locator('path[data-series="income"]')).toHaveCount(0);        // 趋势图里不再画收入
  await expect(trend.locator(".income-axis")).toHaveCount(0);
  const card = page.getByRole("region", { name: "本月收支" });
  await expect(card.locator(".cashflow-head strong")).toHaveText("$2,901.25");      // $3,001.25 − $100.00
  await expect(card.locator(".cashflow-head small")).toContainText("存下了收入的 97%");
  await expect(card.locator(".cashflow-head small")).toContainText("算上待入账 $2,888.35");
  await expect(card.locator(".cashflow-row").nth(0)).toContainText("$3,001.25");
  await expect(card.locator(".cashflow-row").nth(1)).toContainText("$100.00");
  await expect(card.locator(".cashflow-bar.pending")).toHaveCount(1);
  await expect(card.locator(".cashflow-items li")).toHaveCount(2);
  await expect(card.locator(".cashflow-items li").first()).toContainText("+$3,000.00");
  // 当天明细里仍列出收入
  await trend.locator("svg.plot").focus();
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowRight");
  await expect(trend.locator(".day-row.income")).toContainText("+$3,000.00");
});

test("no income card when the month has no income", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator(".trend .plot")).toBeVisible();
  await expect(page.locator(".cashflow")).toHaveCount(0);
});

test("the pie tooltip sits above the pointer so the cursor never covers it", async ({ page }) => {
  await page.goto("/");
  const slice = page.locator(".categories .pie .slice-face").first();
  await page.locator(".categories .pie").scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollBy(0, -200));      // 让饼图上方留出空间
  const box = (await slice.boundingBox())!;
  const at = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await page.mouse.move(at.x, at.y);
  const tip = page.getByRole("tooltip");
  await expect(tip).toBeVisible();
  const t = (await tip.boundingBox())!;
  expect(t.y + t.height).toBeLessThanOrEqual(at.y - 10);                 // 整个在指针上方
  expect(at.x).toBeGreaterThan(t.x); expect(at.x).toBeLessThan(t.x + t.width);   // 水平居中对着指针
  // 贴近页面顶部、上方放不下时放到指针下方；无论哪种，都不和指针箭头（约 14×22px）重叠
  const trend = page.locator(".trend svg.plot");
  await trend.scrollIntoViewIfNeeded();
  const p = (await trend.boundingBox())!;
  await page.evaluate(y => window.scrollBy(0, y - 80), p.y);
  const q = (await trend.boundingBox())!;
  const pointer = { x: q.x + q.width / 2, y: q.y + 12 };
  await page.mouse.move(pointer.x, pointer.y);
  const t2 = (await page.getByRole("tooltip").boundingBox())!;
  const overlaps = t2.x < pointer.x + 14 && t2.x + t2.width > pointer.x - 2 && t2.y < pointer.y + 22 && t2.y + t2.height > pointer.y - 2;
  expect(overlaps).toBe(false);
  expect(t2.y).toBeGreaterThan(pointer.y);                              // 上方放不下，放在下方
});

test("the first card shows yesterday by default and switches to 3 days, 7 days or any one day", async ({ page }) => {
  await page.clock.setFixedTime(new Date("2026-03-07T18:00:00Z"));   // 洛杉矶 3 月 7 日上午，昨天是报告日 3 月 6 日
  await page.goto("/");
  const card = page.locator(".week-card");
  await expect(card.locator(".week-head > span")).toHaveText("昨日消费");
  await expect(card.locator(".week-main strong")).toHaveText(/5\.00/);
  await expect(card.locator(".week-main small")).toContainText("3 月 6 日");
  await card.getByRole("button", { name: "近三日" }).click();
  await expect(card.locator(".week-main strong")).toHaveText("$10.00");
  await expect(card.locator(".week-main small")).toContainText("2026-03-04 至 2026-03-06");
  await card.getByRole("button", { name: "近七日" }).click();
  await expect(card.locator(".week-main strong")).toHaveText("$120.00");
  await expect(card.locator(".week-main small")).toContainText("已扣分摊");
  await card.getByRole("button", { name: "某一日" }).click();
  await card.getByLabel("选择日期").fill("2026-03-02");
  await expect(card.locator(".week-main strong")).toHaveText("$50.00");
  await expect(card.getByRole("button", { name: "某一日" })).toHaveAttribute("aria-pressed", "true");
  await page.reload();                                                 // 记住上次选的区间
  await expect(card.locator(".week-head > span")).toHaveText("某一日消费");
});

test("days the bank has not posted yet show their pending spending instead of $0", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  d.spending.pendingDays = [
    { date: "2026-03-05", totalCents: 1200, items: [{ merchant: "示例咖啡", categoryId: "dining", amountCents: 1200 }] },
    { date: "2026-03-07", totalCents: 15573, items: [{ merchant: "示例餐厅", categoryId: "dining", amountCents: 15573 }] }];
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.clock.setFixedTime(new Date("2026-03-08T18:00:00Z"));   // 昨天是 3 月 7 日，银行只到 3 月 6 日
  await page.goto("/");
  const card = page.locator(".week-card");
  await expect(card.locator(".week-head > span")).toHaveText("昨日消费");
  await expect(card.locator(".week-main strong")).toHaveText("$155.73");
  await expect(card.locator(".week-head .week-tag")).toHaveText("待入账");
  await expect(card.locator(".week-main small")).toContainText("全部为待入账");
  await expect(card.locator(".week-main small")).toContainText("银行数据截至 3 月 6 日");
  // 已入账加待入账：近三日 3 月 4 日—6 日 已入账 $10.00 + 3 月 5 日待入账 $12.00
  await card.getByRole("button", { name: "近三日" }).click();
  await expect(card.locator(".week-main strong")).toHaveText("$22.00");
  await expect(card.locator(".week-main small")).toContainText("含待入账 $12.00");
  await expect(card.locator(".week-head .week-tag")).toHaveCount(0);
});

test("an older dashboard without daily totals keeps the 7-day card", async ({ page }) => {
  const d = structuredClone(dashboardFixture);
  delete d.recentDays;
  await page.route("**/api/v1/dashboard", route => route.fulfill({ json: d }));
  await page.goto("/");
  const card = page.locator(".week-card");
  await expect(card.locator(".week-head > span")).toHaveText("近七日消费");
  await expect(card.locator(".week-main strong")).toHaveText("$120.00");
  await expect(card.getByRole("group", { name: "消费区间" })).toHaveCount(0);
});
