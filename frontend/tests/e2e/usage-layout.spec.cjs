const { test, expect } = require("@playwright/test");

function dashboard() {
  const daily = Array.from({ length: 7 }, (_, index) => ({
    date: `2026-12-0${index + 1}`,
    turns: 1,
    userMessages: 1,
    assistantMessages: 1,
    uncachedInput: 900,
    output: 100,
    processedTokens: 1000,
    estimatedCostUsd: (index + 1) / 100,
  }));
  const totals = {
    turns: 7,
    userMessages: 7,
    assistantMessages: 7,
    uncachedInput: 6300,
    output: 700,
    processedTokens: 7000,
    estimatedCostUsd: 0.28,
    costStatus: "complete",
  };
  return {
    period: "7d",
    scope: "me",
    daily,
    totals,
    startDate: daily[0].date,
    endDate: daily[6].date,
    availableAgents: [{ id: "full", label: "Main Assistant" }],
    subscriptionProviders: ["anthropic"],
    apiBalanceProviders: ["deepseek"],
    models: [
      {
        ...totals,
        model: "custom-" + "longmodel".repeat(12),
        provider: "deepseek",
      },
    ],
    agents: [{ ...totals, agentId: "full", agentName: "Main Assistant" }],
    skills: [
      { skillId: "sample", skillName: "Example", calls: 1, users: 1, share: 1 },
    ],
    providerDaily: daily.map((row) => ({ ...row, provider: "deepseek" })),
  };
}

for (const theme of ["light", "dark"]) {
  test(`Usage history, capacity and keyboard navigation in ${theme} mode`, async ({
    page,
    baseURL,
  }) => {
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
      theme,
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
      get_subscription_usage: {
        providers: [
          {
            provider: "anthropic",
            plan: "Max",
            updatedAt,
            windows: {
              weekly: {
                used_pct: 89,
                resets_at: new Date(Date.now() + 86400000).toISOString(),
              },
            },
          },
        ],
      },
      get_provider_balances: {
        authorized: true,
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
    await page.route("**/api/method/**", (route) => {
      const method = new URL(route.request().url()).pathname.split(".").pop();
      return route.fulfill({ json: { message: responses[method] ?? {} } });
    });
    await page.goto("/jarvis/?settings=usage&nosocket", {
      waitUntil: "domcontentloaded",
    });
    const summary = page.locator('[aria-label="Usage summary"]');
    await expect(summary).toBeVisible({ timeout: 20000 });
    await expect(summary).toContainText("US$0.28");
    await expect(page.getByText("Workspace pool", { exact: true })).toHaveCount(
      0,
    );
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(page.getByTestId("plan-limit")).toContainText("11% remaining");
    await expect(page.getByTestId("api-credit-row")).toContainText(
      "123,456.78",
    );
    const trigger = page.getByRole("button", {
      name: "Breakdown",
      exact: true,
    });
    await expect(trigger).toHaveAttribute("aria-expanded", "false");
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
    await trigger.focus();
    await page.keyboard.press("Enter");
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    const scroll = summary.locator(
      'xpath=ancestor::*[contains(@class,"jv-scroll-overlay")][1]',
    );
    await expect(scroll.locator(".jv-echart svg").first()).toBeVisible();
    await expect(
      scroll.getByRole("region", { name: "Usage by model" }),
    ).toContainText("custom-" + "longmodel".repeat(12));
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
          { message: `Refresh and close controls overlap at ${width}px` },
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
        /NaN|Infinity|Invalid Date|undefined/,
      );
    }
    await scroll.getByText("Details", { exact: true }).click();
    await expect(scroll.getByText("Replies", { exact: true })).toBeVisible();
    await trigger.press("Space");
    await expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(errors).toEqual([]);
  });
}
