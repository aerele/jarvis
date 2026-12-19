const { test, expect } = require("@playwright/test");

// End to end: a workspace that has paid but never connected an AI model goes from the
// "Finish setting up" poster, through the wizard's Connect step, to a first chat message.
//
// The server is faked (no bench needed), like the other specs here. The one honest gap is
// the Pay step: it hands the customer to an external hosted checkout page, which a faked
// server cannot drive. So the fake reports "already paid, AI model missing", which is the
// state a customer is in when they come back from checkout, and the wizard resumes at
// Connect exactly as it does in production.
//
// Method-name suffixes below are matched with endsWith, like chat-bootstrap.spec.js.

const APPLY_OPERATION = {
  operation_id: "op-e2e",
  state: "pending",
  code: "LLM_APPLY_PENDING",
  retry_after_seconds: 0,
};

async function mockServer(page, { applyOutcome = "ready" } = {}) {
  const calls = { saves: [], sends: [], keyTests: [] };
  const server = { ready: false };

  await page.context().addCookies([
    {
      name: "user_id",
      value: "admin%40example.test",
      url: "http://127.0.0.1:8080",
    },
  ]);
  await page.addInitScript(() => {
    Object.assign(window, {
      csrf_token: "test",
      time_zone: "Asia/Kolkata",
      agent_name: "Jarvis",
      // The poster only offers "Complete setup" to an administrator.
      is_system_manager: true,
      is_jarvis_admin: true,
      support_available: false,
      has_support_access: false,
      release_notice: "",
    });
  });

  await page.route("**/api/method/**", async (route) => {
    const method = new URL(route.request().url()).pathname.split(
      "/api/method/"
    )[1];
    const body = route.request().postData() || "";
    const ends = (suffix) => method.endsWith(suffix);
    let message = {};

    if (ends("is_ready_for_chat")) {
      message = server.ready
        ? { ready: true }
        : { ready: false, reason: "llm_setup" };
    } else if (ends("get_onboarding_state")) {
      // Paid and active: the wizard asks readiness what is left, hears "llm_setup",
      // and resumes at Connect.
      message = {
        ok: true,
        contract_version: 2,
        data: {
          code: "PAYMENT_ALREADY_ACTIVE",
          attempt_id: "att-e2e",
          generation: 1,
        },
        context: {},
      };
    } else if (ends("get_model_catalog_ui")) {
      message = {
        catalog_available: true,
        provider_base_urls: { OpenAI: "https://api.openai.com/v1" },
        api_key_models: { OpenAI: [{ model_id: "gpt-e2e", is_default: 1 }] },
        subscription_models: {},
        default_models: {},
      };
    } else if (ends("test_llm_api_key")) {
      calls.keyTests.push(body);
      message = {
        ok: true,
        verdict: "pass",
        checks: [],
        provider: "OpenAI",
        local_endpoint: false,
        caveat: "",
      };
    } else if (ends("save_llm_pool")) {
      calls.saves.push(body);
      message = {
        apply_operation: { ...APPLY_OPERATION },
        idempotency_key: "key-e2e",
        resumable: false,
      };
    } else if (ends("get_llm_apply_operation")) {
      if (applyOutcome === "ready") server.ready = true;
      message =
        applyOutcome === "ready"
          ? { ...APPLY_OPERATION, state: "ready", code: "LLM_READY" }
          : {
              ...APPLY_OPERATION,
              state: "failed",
              code: "LLM_APPLY_REJECTED",
              message: "That AI configuration was rejected.",
            };
    } else if (ends("run_chat_preflight")) {
      message = {
        plugin: "ok",
        persona: "ok",
        usable: { state: "ok", detail: "" },
      };
    } else if (ends("get_chat_ui_settings")) {
      message = { time_zone: "Asia/Kolkata" };
    } else if (ends("send_message")) {
      calls.sends.push(route.request().postDataJSON());
      message = { ok: true, run_id: "run-e2e", conversation_id: "chat-e2e" };
    } else if (ends("list_plans") || ends("list_payment_providers")) {
      message = ends("list_plans") ? [] : { providers: [], default: "" };
    } else if (method.includes("count")) {
      message = 0;
    } else if (method.includes("list")) {
      message = [];
    }
    await route.fulfill({ json: { message } });
  });

  return { calls, server };
}

async function connectWithApiKey(page) {
  await page.getByText("API key", { exact: true }).first().click();
  await page.getByRole("button", { name: "Provider" }).click();
  await page
    .getByRole("option", { name: "OpenAI logo OpenAI", exact: true })
    .click();
  await page.getByPlaceholder("API key").fill("sk-test-not-a-real-key");
  await page.getByRole("button", { name: "Test", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Start chatting" })
  ).toBeEnabled();
}

test("a paid workspace goes from the setup poster to its first chat message", async ({
  page,
}) => {
  const { calls } = await mockServer(page);

  // 1. Not set up: the poster replaces the app and offers the wizard.
  await page.goto("/?nosocket");
  await expect(
    page.getByRole("heading", { name: "Finish setting up Jarvis" })
  ).toBeVisible({
    timeout: 30000,
  });
  await page.getByRole("button", { name: "Complete setup" }).click();

  // 2. The wizard resumes at Connect because payment is already done.
  await expect(
    page.getByRole("heading", { name: "Connect an AI model" })
  ).toBeVisible({
    timeout: 20000,
  });

  // 3. Connect an API key, test it, start.
  await connectWithApiKey(page);
  await page.getByRole("button", { name: "Start chatting" }).click();

  // 4. The apply finishes and the app opens chat with the composer ready.
  const input = page.locator(".jv-composer-wrap textarea");
  await expect(input).toBeVisible({ timeout: 30000 });
  await expect(input).toBeEnabled();
  await expect(
    page.getByRole("heading", { name: "Finish setting up Jarvis" })
  ).toHaveCount(0);

  // The model was saved once, with the key the customer typed.
  expect(calls.saves).toHaveLength(1);
  expect(calls.saves[0]).toContain("gpt-e2e");

  // 5. The first message goes out.
  await input.fill("Hello from the first chat");
  await page.locator(".jv-sendbtn").click();
  await expect.poll(() => calls.sends.length).toBe(1);
  expect(calls.sends[0].message).toBe("Hello from the first chat");
});

test("a rejected AI configuration keeps the customer on Connect, not in chat", async ({
  page,
}) => {
  const { calls } = await mockServer(page, { applyOutcome: "rejected" });

  await page.goto("/?nosocket");
  await page
    .getByRole("button", { name: "Complete setup" })
    .click({ timeout: 30000 });
  await expect(
    page.getByRole("heading", { name: "Connect an AI model" })
  ).toBeVisible({
    timeout: 20000,
  });
  await connectWithApiKey(page);
  await page.getByRole("button", { name: "Start chatting" }).click();

  await expect(
    page.getByText("That AI configuration was rejected.")
  ).toBeVisible({
    timeout: 20000,
  });
  await expect(page.locator(".jv-composer-wrap textarea")).toHaveCount(0);
  expect(calls.sends).toHaveLength(0);
});
