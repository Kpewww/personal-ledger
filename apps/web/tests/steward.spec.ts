import { test, expect } from "@playwright/test";

test("dragging the launcher or the header moves the steward without toggling it", async ({ page }) => {
  await page.goto("/");
  const launcher = page.getByRole("button", { name: "打开管家对话" });
  const dialog = page.getByRole("dialog", { name: "和管家说" });
  await expect(launcher).toBeVisible();
  const box = (await launcher.boundingBox())!;
  await page.mouse.move(box.x + 20, box.y + 20);
  await page.mouse.down();
  await page.mouse.move(box.x - 300, box.y - 220, { steps: 8 });
  await page.mouse.up();
  await expect(dialog).toBeHidden();
  expect((await launcher.boundingBox())!.x).toBeLessThan(box.x - 200);
  await launcher.click();
  await expect(dialog.getByRole("textbox")).toBeFocused();
  const initial = (await dialog.boundingBox())!;
  const grip = dialog.getByRole("group", { name: /移动管家窗口/ });
  const header = (await grip.boundingBox())!;
  await page.mouse.move(header.x + 25, header.y + 20);
  await page.mouse.down();
  await page.mouse.move(1, 1, { steps: 8 });
  await page.mouse.up();
  const moved = (await dialog.boundingBox())!;
  expect(moved.x).toBeGreaterThanOrEqual(0);
  expect(moved.x).toBeLessThan(initial.x);
  expect(moved.y).toBeGreaterThanOrEqual(0);
  expect(moved.width).toBeCloseTo(initial.width, 1);
  await page.keyboard.press("Escape");
  await expect(launcher).toBeFocused();
  const parked = (await launcher.boundingBox())!;
  await page.reload();
  await expect(launcher).toBeVisible();
  await expect.poll(async () => Math.abs((await launcher.boundingBox())!.x - parked.x)).toBeLessThan(1);
  await launcher.focus();
  await page.keyboard.press("Home");
  expect((await launcher.boundingBox())!.x).toBeCloseTo(box.x, 0);
});

test("clear conversation requires confirmation and clears the local history and draft", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "打开管家对话" }).click();
  const dialog = page.getByRole("dialog", { name: "和管家说" });
  const clear = dialog.getByRole("button", { name: "清空对话", exact: true });
  const input = dialog.getByRole("textbox");
  await expect(clear).toBeDisabled();
  await input.fill("这笔是赠予");
  await dialog.getByRole("button", { name: "发送" }).click();
  await expect(dialog.locator(".from-assistant").last()).toContainText("已修改");
  const height = (await dialog.boundingBox())!.height;
  await input.fill("还没发的草稿");
  await clear.click();
  await expect(dialog.getByRole("button", { name: "取消" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(input).toHaveValue("还没发的草稿");
  await clear.click();
  await dialog.getByRole("button", { name: "确认清空" }).click();
  await expect(input).toHaveValue("");
  await expect(dialog.locator(".from-user")).toHaveCount(0);
  await expect(clear).toBeDisabled();
  expect((await dialog.boundingBox())!.height).toBe(height);
  expect(await page.evaluate(() => sessionStorage.getItem("finance-assistant-chat"))).toBeNull();
});

test("the window resizes by dragging its edges like a browser window, keeps a draft, and the composer has one focus border", async ({ page }) => {
  await page.goto("/");
  const launcher = page.getByRole("button", { name: "打开管家对话" });
  await launcher.click();
  const dialog = page.getByRole("dialog", { name: "和管家说" });
  const input = dialog.getByRole("textbox");
  await input.fill("保留这段草稿");
  expect(await input.evaluate(e => getComputedStyle(e).outlineStyle)).toBe("none");
  const centerDelta = await dialog.locator("form").evaluate(form => {
    const row = form.getBoundingClientRect();
    const button = form.querySelector("button")!.getBoundingClientRect();
    return (button.top + button.height / 2) - (row.top + row.height / 2);
  });
  expect(Math.abs(centerDelta)).toBeLessThan(0.5);
  const starting = (await dialog.boundingBox())!;
  await expect(dialog.getByRole("button", { name: "放大窗口" })).toHaveCount(0);   // 不再用放大/缩小按钮
  // 拖左上角：往左上拉变大，右下角不动（像浏览器窗口）
  const corner = (await dialog.locator(".assistant-resize.nw").boundingBox())!;
  await page.mouse.move(corner.x + 5, corner.y + 5);
  await page.mouse.down();
  await page.mouse.move(corner.x - 60, corner.y - 30, { steps: 4 });
  await page.mouse.move(corner.x - 115, corner.y - 75, { steps: 4 });
  await page.mouse.up();
  const bigger = (await dialog.boundingBox())!;
  expect(bigger.width).toBeCloseTo(starting.width + 120, -1);
  expect(bigger.height).toBeCloseTo(starting.height + 80, -1);
  expect(bigger.x + bigger.width).toBeCloseTo(starting.x + starting.width, 0);
  expect(bigger.y + bigger.height).toBeCloseTo(starting.y + starting.height, 0);
  // 拖左边：只改宽度
  const edge = (await dialog.locator(".assistant-resize.w").boundingBox())!;
  await page.mouse.move(edge.x + 3, edge.y + edge.height / 2);
  await page.mouse.down();
  await page.mouse.move(edge.x + 63, edge.y + edge.height / 2, { steps: 5 });
  await page.mouse.up();
  const narrower = (await dialog.boundingBox())!;
  expect(narrower.width).toBeCloseTo(bigger.width - 60, -1);
  expect(narrower.height).toBeCloseTo(bigger.height, 0);
  // 最小 300×300，拖不下去
  const edge2 = (await dialog.locator(".assistant-resize.w").boundingBox())!;
  await page.mouse.move(edge2.x + 3, edge2.y + edge2.height / 2);
  await page.mouse.down();
  await page.mouse.move(edge2.x + 900, edge2.y + edge2.height / 2, { steps: 5 });
  await page.mouse.up();
  expect((await dialog.boundingBox())!.width).toBeCloseTo(300, 0);
  // 键盘：聚焦把手，→ 变宽，Home 恢复默认
  const grip = dialog.getByRole("separator", { name: /调整窗口大小/ });
  await grip.focus();
  await page.keyboard.press("ArrowRight");
  expect((await dialog.boundingBox())!.width).toBeCloseTo(324, 0);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Home");
  expect((await dialog.boundingBox())!.width).toBeCloseTo(starting.width, 0);
  await expect(input).toHaveValue("保留这段草稿");
  // 改过的大小记在本机，刷新后还在
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  const saved = (await dialog.boundingBox())!.width;
  await page.reload();
  await launcher.click();
  expect((await dialog.boundingBox())!.width).toBeCloseTo(saved, 0);
  // 手机宽度：窗口不出屏幕，标题和按钮按顺序排开
  await page.setViewportSize({ width: 320, height: 568 });
  const phone = (await dialog.boundingBox())!;
  expect(phone.x).toBeGreaterThanOrEqual(0);
  expect(phone.x + phone.width).toBeLessThanOrEqual(320);
  const names = [dialog.locator(".assistant-identity h2"), dialog.getByRole("button", {name:"清空对话"}), dialog.getByRole("button", {name:"收起对话"})];
  let right = 0;
  for (const element of names) {
    const rect = (await element.boundingBox())!;
    expect(rect.x).toBeGreaterThanOrEqual(right - 1);
    right = rect.x + rect.width;
  }
});
