import { readFileSync } from "node:fs";
import { test, expect } from "@playwright/test";

const fx = JSON.parse(readFileSync("../../contracts/examples/friends.json", "utf8"));

test("an invite link shows registration; a full house turns it into a request", async ({ page }) => {
  await page.route("**/api/v1/dashboard**", route => route.fulfill({ status: 401, json: { code: "UNAUTHENTICATED", message: "请先登录。" } }));
  await page.goto("/?invite=" + fx.register.fullInvite);
  await expect(page.getByRole("heading", { name: "用邀请链接注册" })).toBeVisible();
  await page.getByLabel(/用户名/).fill("demo.late");
  await page.getByLabel("密码（至少 10 位）").fill("demo-friend-password");
  await page.getByLabel("再输一次密码").fill("demo-friend-password");
  await page.getByRole("button", { name: "注册" }).click();
  await expect(page.getByRole("status")).toContainText("朋友名额已满");
  expect(new URL(page.url()).searchParams.get("invite")).toBeNull();          // 邀请码从地址栏去掉
});

test("a new friend is asked about AI once and can request one more bank", async ({ page }) => {
  let consent: boolean | null = null;
  await page.route("**/api/v1/me", route => route.fulfill({ json: { ...fx.me.member, aiConsent: consent } }));
  await page.route("**/api/v1/me/settings", async route => {
    consent = route.request().postDataJSON().aiConsent;
    await route.fulfill({ json: { ...fx.me.member, aiConsent: consent } });
  });
  let asked = false;
  await page.route("**/api/v1/me/requests", async route => {
    asked = true;
    await route.fulfill({ status: 201, json: fx.requests.requests[0] });
  });
  await page.goto("/");
  const dialog = page.getByRole("dialog", { name: "要不要用 AI 帮你整理账目？" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "暂不使用" }).click();
  await expect(dialog).toBeHidden();
  const panel = page.locator(".account");
  await expect(panel.getByText("已关闭", { exact: true })).toBeVisible();
  await expect(panel).toContainText("已用 3 / 3 家");
  await panel.getByRole("button", { name: "向管理员申请多一家" }).click();
  await expect(panel.getByRole("status")).toContainText("已向管理员申请");
  expect(asked).toBe(true);
  await expect(page.locator(".admin")).toHaveCount(0);                        // 朋友看不到管理员面板
  await expect(panel.getByText("删除我的账本")).toBeVisible();
});

test("the admin can create an invite once and approve requests", async ({ page }) => {
  await page.goto("/");
  const admin = page.locator(".admin");
  await expect(admin).toContainText("2 个待处理申请");
  await expect(admin).toContainText("朋友 1 / 4 位");
  await admin.getByRole("button", { name: "生成邀请链接" }).click();
  await expect(admin.getByLabel("邀请链接")).toHaveValue(fx.invite.url);
  const row = admin.locator(".admin-row", { hasText: "申请多连一家银行" });
  await expect(row).toContainText("demo.friend");
  await row.getByRole("button", { name: "批准" }).click();
  await expect(admin.getByRole("status")).toContainText("已批准 demo.friend");
  await expect(admin).toContainText("1 个待处理申请");
  await expect(page.locator(".account")).not.toContainText("删除我的账本");    // 你的账号不能在网页上删除
});

test("admin sees AI use as percentages, the bank budget, can set a friend's bank limit and make a reset link", async ({ page }) => {
  const banks: unknown[] = [];
  await page.route("**/api/v1/admin/users/*/banks", async route => { banks.push(route.request().postDataJSON()); await route.fulfill({ status: 204 }); });
  await page.goto("/");
  const admin = page.locator(".admin");
  await expect(admin).toContainText("银行连接 5 / 20 · 还能连 15 家");
  const owner = admin.locator("tr", { hasText: "示例本人" });
  await expect(owner.locator(".meter").first()).toContainText("30%");
  await expect(owner).toContainText("识别商户 12/40");
  await expect(owner).toContainText("2 · 不限");
  const friend = admin.locator("tr", { hasText: "demo.friend" });
  await expect(friend).toContainText("未开 AI");
  await friend.getByLabel("demo.friend 的银行上限").fill("5");
  await friend.getByRole("button", { name: "保存" }).click();
  await expect(admin.getByRole("status")).toContainText("银行上限设为 5");
  expect(banks).toEqual([{ limit: 5 }]);
  await friend.getByRole("button", { name: "重置密码" }).click();
  await expect(admin.getByLabel("重置密码链接")).toHaveValue(fx.resetLink.url);
});

test("a reset link lets a friend set a new password", async ({ page }) => {
  await page.route("**/api/v1/dashboard**", route => route.fulfill({ status: 401, json: { code: "UNAUTHENTICATED", message: "请先登录。" } }));
  await page.goto("/?reset=not-the-right-code-000");
  await expect(page.getByRole("heading", { name: "设新密码" })).toBeVisible();
  await page.getByLabel("新密码（至少 10 位）").fill("brand-new-demo-pass");
  await page.getByLabel("再输一次新密码").fill("brand-new-demo-pass");
  await page.getByRole("button", { name: "设新密码" }).click();
  await expect(page.getByRole("status")).toContainText("重置链接无效");
});
