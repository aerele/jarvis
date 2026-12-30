const { test, expect } = require("@playwright/test");

function dashboard() {
  const section = (provider, model, tokens, cost) => {
    const bucket = (n) => ({
      turns: 7,
      uncachedInput: n,
      cachedInput: null,
      cacheCreation: null,
      output: 0,
      displayedTokens: n,
      processedTokens: n,
      providerReportedCostUsd: cost,
      providerCostRecords: cost === null ? 0 : 7,
    });
    const daily = Array.from({ length: 7 }, (_, index) => ({
      ...bucket(tokens / 7),
      date: `2026-12-0${index + 1}`,
    }));
    return {
      totals: bucket(tokens),
      daily,
      providerDaily: daily.map((row) => ({ ...row, provider })),
      models: [{ ...bucket(tokens), provider, model }],
    };
  };
  const apiKey = section(
    "deepseek",
    "custom-" + "longmodel".repeat(12),
    7000,
    0.28
  );
  return {
    period: "7d",
    scope: "me",
    startDate: "2026-12-01",
    endDate: "2026-12-07",
    subscriptionProviders: ["anthropic"],
    apiKeyProviders: ["deepseek"],
    apiBalanceProviders: ["deepseek"],
    ...apiKey,
    apiKey,
    subscription: section("anthropic", "claude-sonnet-4-6", 21000, null),
    unknownAuthTokens: 1500,
  };
}

const USERS = [
  {
    user: "a.very.long.address.for.a.person@example.test",
    full_name: "Alexandria Featherstonehaugh-Montgomery",
    monthly_token_limit: 1000000,
    limit_period: "Weekly",
    period_tokens: 1200000,
    month_tokens: 1300000,
    total_tokens: 9500000,
    last_usage_at: null,
    per_model: [],
  },
  {
    user: "bo@example.test",
    full_name: "Bo",
    monthly_token_limit: 100000,
    limit_period: "All time",
    period_tokens: 0,
    month_tokens: 1000,
    total_tokens: 172000,
    total_tokens_at_reset: 120000,
    last_usage_at: null,
    per_model: [],
  },
];

function userReport() {
  const row = {
    provider: "deepseek",
    model: "custom-" + "longmodel".repeat(12),
    displayedTokens: 302500,
    turns: 3,
    providerReportedCostUsd: 0.28,
  };
  return {
    period: "30d",
    user: USERS[0],
    summary: row,
    models: [row],
    dailyModels: Array.from({ length: 20 }, (_, i) => ({
      ...row,
      date: `2026-12-${String(i + 1).padStart(2, "0")}`,
    })),
  };
}

for (const theme of ["light", "dark"]) {
  test(`Usage history, capacity and keyboard navigation in ${theme} mode`, async ({
    page,
    baseURL,
  }) => {
    test.setTimeout(150000);
    await page.setViewportSize({ width: 390, height: 840 });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page
      .context()
      .addCookies([
        { name: "user_id", value: "review%40example.test", url: baseURL },
      ]);
    await page.addInitScript(
      (mode) =>
        Object.assign(window, {
          csrf_token: "test",
          time_zone: "UTC",
          agent_name: "Jarvis",
          is_system_manager: true,
          is_jarvis_admin: true,
          jarvis_desk_theme: mode === "dark" ? "Dark" : "Light",
          support_available: false,
          has_support_access: false,
        }),
      theme
    );
    const updatedAt = new Date().toISOString();
    const responses = {
      is_ready_for_chat: { ready: true },
      get_chat_ui_settings: { time_zone: "UTC" },
      list_conversations: [],
      list_agent_profiles: { profiles: [] },
      get_presets: [],
      get_user_settings: { user: "review@example.test", model_limits: [] },
      get_llm_config: {
        models: [
          { provider: "deepseek", model: "deepseek-chat", enabled: true },
        ],
      },
      get_usage_dashboard: dashboard(),
      get_usage: {
        measured: {
          limit_period: "Weekly",
          monthly_token_limit: 10000,
          period_tokens: 7000,
        },
      },
      admin_list_user_usage: { ok: true, data: USERS },
      admin_get_user_usage_report: { ok: true, data: userReport() },
      get_subscription_usage: {
        providers: [
          {
            provider: "anthropic",
            plan: "Max",
            accountKey: "anthropic:sub_1",
            accountName: "accounts.and.finance@a-long-company-name.example.com",
            updatedAt,
            windows: {
              weekly: {
                used_pct: 89,
                remaining_pct: 11,
                resets_at: new Date(Date.now() + 86400000).toISOString(),
              },
            },
          },
          {
            provider: "openai",
            accountKey: "openai:sub_2",
            accountName: "second@example.com",
            plan: null,
            updatedAt: null,
            windows: {},
            signInExpired: true,
          },
        ],
        refreshing: false,
        cacheTtlSeconds: 300,
      },
      get_provider_balances: {
        authorized: true,
        refreshing: false,
        updatedAt,
        hasBalanceProviders: true,
        providers: [
          {
            provider: "deepseek",
            accountId: "test",
            status: "available",
            updatedAt,
            balances: [
              { currency: "USD", remaining: 123456.78 },
              { currency: "CNY", remaining: 100 },
            ],
          },
        ],
      },
    };
    // Hold the slow replies back to look at the page while it loads.
    const gate = () => {
      let open;
      const opened = new Promise((resolve) => (open = resolve));
      return { open, opened };
    };
    const held = {
      get_usage_dashboard: gate(),
      get_subscription_usage: gate(),
      get_provider_balances: gate(),
    };
    await page.route("**/api/method/**", async (route) => {
      const method = new URL(route.request().url()).pathname.split(".").pop();
      await held[method]?.opened;
      return route.fulfill({ json: { message: responses[method] ?? {} } });
    });
    await page.goto("/jarvis/?settings=usage&nosocket", {
      waitUntil: "domcontentloaded",
    });
    await expect(page.getByText("Loading your usage…")).toBeVisible({
      timeout: 60000,
    });
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    for (const width of [320, 1440]) {
      await page.setViewportSize({ width, height: 840 });
      await expect(page.getByText("Loading your usage…")).toBeInViewport();
      await test.info().attach(`loading-${theme}-${width}`, {
        body: await page.screenshot({ animations: "disabled" }),
        contentType: "image/png",
      });
    }
    held.get_usage_dashboard.open();
    await expect(page.getByTestId("plan-limits-note")).toHaveText(
      "Checking plan limits…"
    );
    await expect(page.getByTestId("usage-loading")).toHaveCount(0);
    held.get_subscription_usage.open();
    await expect(page.getByTestId("usage-section-toggle")).toBeVisible({
      timeout: 20000,
    });
    await expect(page.getByTestId("plan-limit")).toContainText("11% remaining");
    const summary = page.locator('[aria-label="Usage summary"]');
    await expect(summary).toContainText("21k");
    await page.getByRole("radio", { name: "API keys" }).click();
    await expect(page.getByTestId("api-credit-note")).toHaveText(
      "Checking API credit…"
    );
    held.get_provider_balances.open();
    await expect(summary).toBeVisible({ timeout: 20000 });
    await expect(summary).toContainText("Tokens");
    await expect(summary).toContainText("Reported cost");
    await expect(summary).toContainText("US$0.28");
    await expect(summary).not.toContainText("Estimated API cost");
    await expect(page.getByText("Workspace pool", { exact: true })).toHaveCount(
      0
    );
    await expect(page.getByText("Breakdown", { exact: true })).toHaveCount(0);
    await expect(page.getByTestId("api-credit-row")).toContainText(
      "123,456.78"
    );
    await expect(page.getByTestId("api-credit-note")).toHaveCount(0);
    const refresh = page.getByRole("button", {
      name: "Refresh usage",
      exact: true,
    });
    const close = page.getByRole("button", {
      name: "Close settings",
      exact: true,
    });
    await expect(refresh).toBeVisible();
    await expect(close).toBeVisible();
    const scroll = summary.locator(
      'xpath=ancestor::*[contains(@class,"jv-scroll-overlay")][1]'
    );
    await expect(scroll.locator(".jv-echart svg").first()).toBeVisible();
    for (const width of [320, 360, 390, 414, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 840 });
      await expect
        .poll(() => scroll.evaluate((el) => el.scrollWidth - el.clientWidth), {
          message: `Usage pane overflow at ${width}px`,
        })
        .toBeLessThanOrEqual(1);
      await expect
        .poll(
          async () => {
            const [refreshBox, closeBox] = await Promise.all([
              refresh.boundingBox(),
              close.boundingBox(),
            ]);
            if (!refreshBox || !closeBox) return false;
            return (
              refreshBox.x + refreshBox.width <= closeBox.x ||
              closeBox.x + closeBox.width <= refreshBox.x ||
              refreshBox.y + refreshBox.height <= closeBox.y ||
              closeBox.y + closeBox.height <= refreshBox.y
            );
          },
          { message: `Refresh and close controls overlap at ${width}px` }
        )
        .toBe(true);
      if (width === 320 || width === 1440) {
        await scroll.evaluate((el) => {
          el.scrollTop = 0;
        });
        await test.info().attach(`usage-${theme}-${width}`, {
          body: await page.screenshot({ animations: "disabled" }),
          contentType: "image/png",
        });
      }
      await expect(scroll).not.toContainText(
        /NaN|Infinity|Invalid Date|undefined/
      );
    }

    // Limits that cannot be read: a message with a way to try again, then the limits.
    const limits = responses.get_subscription_usage;
    responses.get_subscription_usage = { providers: [], refreshing: false };
    await page.getByRole("radio", { name: "Chat subscription" }).click();
    await page.reload({ waitUntil: "domcontentloaded" });
    const failed = page.getByTestId("plan-limits-error");
    await expect(failed).toBeVisible({ timeout: 60000 });
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 840 });
      await test.info().attach(`limits-failed-${theme}-${width}`, {
        body: await page.screenshot({ animations: "disabled" }),
        contentType: "image/png",
      });
    }
    responses.get_subscription_usage = limits;
    await failed.getByRole("button", { name: "Retry" }).click();
    await expect(page.getByTestId("plan-limit")).toContainText("11% remaining");
    await expect(failed).toHaveCount(0);
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 840 });
      await test.info().attach(`limits-${theme}-${width}`, {
        body: await page.screenshot({ animations: "disabled" }),
        contentType: "image/png",
      });
    }

    // Users & limits: a table on a desktop, stacked rows without room for one. Never wider than the page.
    await page.getByTestId("users-limits-button").click();
    const users = page.getByTestId("users-usage-section");
    await expect(users.getByTestId("plain-row")).toHaveCount(2);
    const wasReset = users.getByTestId("plain-row").nth(1);
    await expect(wasReset).toContainText("52k of 100k since last reset · 52%");
    await expect(wasReset).toContainText("172k all time");
    const pane = users.locator(
      'xpath=ancestor::*[contains(@class,"jv-scroll-overlay")][1]'
    );
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 840 });
      if (width < 1024) {
        const list = users.locator(".overflow-x-auto").first();
        expect(
          await list.evaluate((el) => el.scrollWidth - el.clientWidth),
          `Nothing to scroll sideways at ${width}px`
        ).toBeLessThanOrEqual(1);
        for (const name of [
          /^Edit token limit for Alexandria/,
          /^Reset tokens for Alexandria/,
        ])
          await expect(
            users.getByRole("button", { name }).first()
          ).toBeInViewport({ ratio: 1 });
        await expect(
          users.getByText("Over limit", { exact: true })
        ).toBeInViewport({ ratio: 1 });
      }
      await expect
        .poll(() => pane.evaluate((el) => el.scrollWidth - el.clientWidth), {
          message: `Users list overflow at ${width}px`,
        })
        .toBeLessThanOrEqual(1);
      const clipped = await users.getByTestId("plain-row").evaluateAll((rows) =>
        rows.some((row) => {
          const grid = row.firstElementChild;
          return [...grid.children].some(
            (cell) => cell.scrollHeight > grid.clientHeight + 1
          );
        })
      );
      expect(clipped, `Cut-off text in a user row at ${width}px`).toBe(false);
      if (width >= 1024) {
        const list = users.locator(".overflow-x-auto").first();
        const hidden = await list.evaluate(
          (el) => el.scrollWidth - el.clientWidth
        );
        expect(
          hidden,
          "Every user column is visible on a desktop"
        ).toBeLessThanOrEqual(1);
      }
      await test.info().attach(`users-${theme}-${width}`, {
        body: await page.screenshot({ animations: "disabled" }),
        contentType: "image/png",
      });
    }
    const reset = users.getByRole("button", { name: "Reset tokens for Bo" });
    await reset.scrollIntoViewIfNeeded();
    await expect(reset).toBeInViewport();

    // The report opens from the keyboard and its table never scrolls sideways.
    await users
      .getByRole("button", { name: /^Open usage report for Alexandria/ })
      .press("Enter");
    const report = page.getByTestId("user-usage-report-dialog");
    await expect(report.getByTestId("plain-row")).toHaveCount(20);
    for (const width of [320, 390, 767, 768, 1440]) {
      await page.setViewportSize({ width, height: 840 });
      await expect
        .poll(() => report.evaluate((el) => el.scrollWidth - el.clientWidth), {
          message: `Report overflow at ${width}px`,
        })
        .toBeLessThanOrEqual(1);
      const list = report.locator(".overflow-x-auto").first();
      await expect
        .poll(() => list.evaluate((el) => el.scrollWidth - el.clientWidth), {
          message: `Every report column is visible at ${width}px`,
        })
        .toBeLessThanOrEqual(1);
      const row = report.getByTestId("plain-row").first();
      for (const text of [/302\.5k/, /US\$0\.28/, /2026-12-01/])
        await expect(row.getByText(text)).toBeInViewport();
      await test.info().attach(`report-${theme}-${width}`, {
        body: await page.screenshot({ animations: "disabled" }),
        contentType: "image/png",
      });
    }

    // A dialog opened from the report is on top of it, and the report on top of the settings.
    const zIndex = (inside) =>
      inside.evaluate((el) =>
        Number(getComputedStyle(el.closest(".dialog-overlay")).zIndex)
      );
    await report
      .getByRole("button", { name: /Edit.*limit/i })
      .first()
      .click();
    const editor = page.getByLabel("Quick cap presets");
    await expect(editor).toBeVisible();
    const [settingsZ, reportZ, editorZ] = await Promise.all(
      [users, report, editor].map(zIndex)
    );
    expect(reportZ).toBeGreaterThan(settingsZ);
    expect(editorZ).toBeGreaterThan(reportZ);
    expect(errors).toEqual([]);
  });
}
