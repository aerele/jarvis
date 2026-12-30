const { test, expect } = require("@playwright/test");

// The sidebar bell (#3226) in a real browser, with the Frappe API mocked: reachable
// expanded, collapsed and in the phone drawer, and absent while the switch is off.
const LIST = "jarvis.notifications.api.list_notices";
const MARK = "jarvis.notifications.api.mark_notices_read";
const TITLE = 'New supplier: Tom & "Sons" <Trading>';

async function openApp(
  page,
  baseURL,
  { on = true, collapsed = false, dark = false, down = false } = {}
) {
  const calls = [];
  const server = { down, marked: [] };
  await page
    .context()
    .addCookies([
      { name: "user_id", value: "review%40example.test", url: baseURL },
    ]);
  await page.addInitScript(
    ({ on, collapsed, dark }) => {
      Object.assign(window, {
        csrf_token: "test",
        time_zone: "Asia/Kolkata",
        agent_name: "Jarvis",
        is_system_manager: false,
        is_jarvis_admin: false,
        approval_notices_enabled: on,
        jarvis_desk_theme: dark ? "Dark" : "Light",
      });
      if (collapsed) localStorage.setItem("jarvis-sidebar", "collapsed");
    },
    { on, collapsed, dark }
  );
  const rows = [
    {
      name: "jarvis-appr-1",
      title: TITLE,
      link: "/jarvis/approvals?held=PA-1",
      read: false,
      created_at: "2026-12-24 09:00:00",
    },
    {
      name: "jarvis-appr-2",
      title: "Which warehouse should this go to? ".repeat(6),
      link: "/jarvis/approvals/AR-2",
      read: true,
      created_at: "2026-12-23 09:00:00",
    },
  ];
  await page.route("**/api/method/**", async (route) => {
    const method = new URL(route.request().url()).pathname.split(
      "/api/method/"
    )[1];
    calls.push(method);
    let message = {};
    if (server.down && method === LIST)
      return route.fulfill({ status: 500, json: {} });
    if (method.endsWith("is_ready_for_chat")) message = { ready: true };
    else if (method === LIST)
      message = { rows, unread: rows.filter((r) => !r.read).length };
    else if (method === MARK) {
      const body = route.request().postDataJSON() || {};
      server.marked.push(body);
      rows.forEach(
        (r) => (r.read = r.read || !body.name || r.name === body.name)
      );
      message = { ok: true };
    } else if (method.endsWith("list_approvals_page"))
      message = { rows: [], total: 0, facets: {} };
    else if (method.endsWith("list_pending_actions_lane"))
      message = { rows: [] };
    else if (method.endsWith("get_chat_ui_settings"))
      message = { time_zone: "Asia/Kolkata" };
    else if (method.includes("count")) message = 0;
    else if (method.includes("list")) message = [];
    await route.fulfill({ json: { message } });
  });
  await page.goto("/jarvis/approvals?nosocket");
  await expect(page.locator("#app-header")).toBeVisible({ timeout: 40000 });
  return { calls, server };
}

// Shown on top of everything: the point the user would click is the panel's own.
async function onTop(page, locator) {
  await expect(locator).toBeVisible();
  await expect
    .poll(() =>
      locator.evaluate((el) => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(
          r.x + r.width / 2,
          r.y + r.height / 2
        );
        return (
          !!hit &&
          el.contains(hit) &&
          r.left >= 0 &&
          r.right <= innerWidth &&
          r.bottom <= innerHeight
        );
      })
    )
    .toBe(true);
}

for (const view of [
  { name: "expanded", width: 1280 },
  { name: "dark", width: 1280, dark: true },
  { name: "collapsed", width: 1280, collapsed: true },
  { name: "phone", width: 390 },
]) {
  test(`the bell lists what waits and opens it (${view.name})`, async ({
    page,
    baseURL,
  }, testInfo) => {
    await page.setViewportSize({ width: view.width, height: 800 });
    const { calls, server } = await openApp(page, baseURL, view);
    if (view.name === "phone")
      await page.getByRole("button", { name: "Open navigation" }).click();
    const bell = page.getByTestId("notice-bell");
    await expect(bell).toHaveAttribute("aria-label", "Notifications, 1 unread");
    await bell.click();
    const panel = page.getByRole("dialog", { name: "Notifications" });
    const first = panel.getByRole("button", { name: /New supplier/ });
    await expect(panel).toBeFocused();
    await onTop(page, first);
    await expect(first).toContainText(TITLE);
    await page.screenshot({
      path: testInfo.outputPath(`bell-${view.name}.png`),
    });
    await page.keyboard.press("Escape");
    await expect(panel).toBeHidden();
    await bell.click();
    await first.click();
    await expect(page).toHaveURL(/\/jarvis\/approvals\?held=PA-1/);
    await expect(panel).toBeHidden();
    expect(calls).toEqual(expect.arrayContaining([LIST, MARK]));
    expect(server.marked).toEqual([{ name: "jarvis-appr-1" }]);
  });
}

test("marking all as read names no notice", async ({ page, baseURL }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const { server } = await openApp(page, baseURL);
  const bell = page.getByTestId("notice-bell");
  await bell.click();
  await page.getByRole("button", { name: "Mark all as read" }).click();
  await expect(bell).toHaveAttribute("aria-label", "Notifications");
  expect(server.marked).toEqual([{}]);
});

for (const view of [
  { name: "wide", width: 1280 },
  { name: "phone-dark", width: 390, dark: true },
]) {
  test(`a failed load says so, and Retry recovers (${view.name})`, async ({
    page,
    baseURL,
  }, testInfo) => {
    await page.setViewportSize({ width: view.width, height: 800 });
    const { server } = await openApp(page, baseURL, { ...view, down: true });
    if (view.width < 640)
      await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByTestId("notice-bell").click();
    const panel = page.getByRole("dialog", { name: "Notifications" });
    const retry = panel.getByRole("button", { name: "Retry" });
    await onTop(page, retry);
    await expect(panel).toContainText("could not be loaded");
    await expect(panel).not.toContainText("Nothing is waiting");
    await page.screenshot({
      path: testInfo.outputPath(`bell-failed-${view.name}.png`),
    });
    server.down = false;
    await retry.click();
    await expect(
      panel.getByRole("button", { name: /New supplier/ })
    ).toBeVisible();
    await expect(retry).toBeHidden();
  });
}

for (const view of [
  { name: "desktop", width: 1280 },
  { name: "phone-dark", width: 390, dark: true },
]) {
  test(`a pop-up opens from the keyboard (${view.name})`, async ({
    page,
    baseURL,
  }, testInfo) => {
    await page.setViewportSize({ width: view.width, height: 800 });
    await openApp(page, baseURL, view);
    await page.evaluate(async (title) => {
      const { pushToast } = await import("/src/notify/globalNotifier.js");
      window.opened = 0;
      pushToast({
        title: "Jarvis is waiting on you",
        body: title,
        waiting: true,
        onClick: () => window.opened++,
      });
    }, TITLE);
    const popUp = page.getByRole("button", { name: /waiting on you/ });
    await onTop(page, popUp);
    await popUp.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(popUp).toBeFocused();
    await page.screenshot({
      path: testInfo.outputPath(`pop-up-${view.name}.png`),
    });
    await page.keyboard.press("Enter");
    await expect(popUp).toHaveCount(0);
    expect(await page.evaluate(() => window.opened)).toBe(1);
  });
}

test("no bell and no request while the site switch is off", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const { calls } = await openApp(page, baseURL, { on: false });
  await expect(page.getByText("Approval Board").first()).toBeVisible();
  await expect(page.getByTestId("notice-bell")).toHaveCount(0);
  expect(calls.filter((m) => m.includes("jarvis.notifications"))).toEqual([]);
});
