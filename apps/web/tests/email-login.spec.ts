import { expect, test } from "@playwright/test";

test("unauthenticated reader requests an owner link without disclosing membership", async ({page}) => {
  await page.route("**/api/v1/dashboard", r => r.fulfill({status:401,json:{message:"请登录"}}));
  await page.route("**/api/v1/session/link", r => r.fulfill({status:202,json:{accepted:true,expiresInSeconds:900}}));
  await page.goto("/");
  await page.getByText("用邮件登录").click();
  await page.getByLabel("邮箱地址").fill("owner@example.invalid");
  await page.getByRole("button",{name:"发送登录链接"}).click();
  await expect(page.getByRole("status")).toContainText("如果这是账本授权的邮箱");
});

test("email callback removes only the secret parameter and verifies once", async ({page}) => {
  let calls = 0;
  await page.route("**/api/v1/session/verify", async route => {
    calls++;
    expect(route.request().postDataJSON()).toEqual({token:"synthetic"});
    await route.fulfill({status:200,json:{email:"owner@example.invalid",expiresAt:"2099-01-01T00:00:00Z"}});
  });
  await page.goto("/?keep=1&login_token=synthetic#overview");
  await expect(page.locator(".metrics")).toBeVisible();
  await expect(page).toHaveURL(/\?keep=1#overview$/);
  expect(calls).toBe(1);
});

test("username and password login, with a uniform message on failure", async ({page}) => {
  let signedIn = false;
  await page.route("**/api/v1/dashboard", r => signedIn ? r.fallback() : r.fulfill({status:401,json:{message:"请登录"}}));
  await page.route("**/api/v1/session/password", async route => {
    const body = route.request().postDataJSON();
    if (body.password !== "synthetic-pass") return route.fulfill({status:401,json:{code:"UNAUTHENTICATED",message:"x"}});
    signedIn = true;
    await route.fulfill({status:200,json:{email:"syn-user",expiresAt:"2099-01-01T00:00:00Z"}});
  });
  await page.goto("/");
  await page.getByLabel("用户名").fill("syn-user");
  await page.getByLabel("密码").fill("wrong");
  await page.getByRole("button",{name:"登录",exact:true}).click();
  await expect(page.getByRole("status").filter({hasText:"用户名或密码不对"})).toBeVisible();
  await page.getByLabel("密码").fill("synthetic-pass");
  await page.getByRole("button",{name:"登录",exact:true}).click();
  await expect(page.locator(".metrics")).toBeVisible();
});
