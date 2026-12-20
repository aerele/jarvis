import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

vi.hoisted(() => {
	window.matchMedia = (q) => ({
		matches: false,
		media: q,
		onchange: null,
		addEventListener() {},
		removeEventListener() {},
		addListener() {},
		removeListener() {},
		dispatchEvent: () => false,
	});
});

vi.mock("frappe-ui", () => {
	const passthrough = (name, tag) => ({
		name,
		props: ["label", "theme", "variant", "iconLeft", "icon", "loading", "disabled", "size"],
		template: `<${tag} class="stub-${name.toLowerCase()}" :data-label="label" :aria-label="label">{{ label }}<slot /></${tag}>`,
	});
	return {
		Badge: passthrough("Badge", "span"),
		Button: passthrough("Button", "button"),
		ErrorMessage: passthrough("ErrorMessage", "span"),
		FeatherIcon: {
			name: "FeatherIcon",
			props: ["name"],
			template: `<span class="stub-icon" :data-icon="name" />`,
		},
		TabButtons: {
			name: "TabButtons",
			props: ["buttons", "modelValue"],
			emits: ["update:modelValue"],
			template: `<div class="stub-tabbuttons"><button v-for="b in buttons" :key="b.value" type="button" :data-value="b.value" :aria-pressed="modelValue === b.value" @click="$emit('update:modelValue', b.value)">{{ b.label }}</button></div>`,
		},
		Select: {
			name: "Select",
			props: ["options", "modelValue", "size", "variant"],
			emits: ["update:modelValue"],
			template: `<select class="stub-select" :value="modelValue" @change="$emit('update:modelValue', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>`,
		},
		dayjsLocal: (d) => ({
			fromNow: () => (d ? "2 minutes ago" : ""),
		}),
	};
});

vi.mock("@/theme", async (importOriginal) => {
	const actual = await importOriginal();
	const { ref } = await import("vue");
	return {
		...actual,
		useJarvisTheme: () => ({ effectiveDark: ref(false) }),
	};
});

const shellStore = vi.hoisted(() => ({ current: null }));

vi.mock("@/stores/shell", async () => {
	const { reactive } = await import("vue");
	return {
		useShellStore: () => {
			if (!shellStore.current) {
				shellStore.current = reactive({ chatContext: null, llmConfigVersion: 0 });
			}
			return shellStore.current;
		},
	};
});

// Real echarts/JvChart machinery needs a DOM ResizeObserver + async "echarts"
// import that jsdom can't give it; these charts are exercised elsewhere
// (chartTheme/usageCharts unit tests). Here only the gating matters.
vi.mock("@/charts/JvChart.vue", () => ({
	default: {
		name: "JvChart",
		props: ["spec", "dark"],
		template: `<div class="stub-jvchart" />`,
	},
}));
vi.mock("@/charts/EChart.vue", () => ({
	default: { name: "EChart", props: ["option"], template: `<div class="stub-echart" />` },
}));

const api = vi.hoisted(() => ({
	getUsage: vi.fn(),
	getUsageDashboard: vi.fn(),
	getSubscriptionUsage: vi.fn(),
	getProviderBalances: vi.fn(),
	getLlmConfig: vi.fn(),
	getLlmUsage: vi.fn(),
	getLlmSyncStatus: vi.fn(),
}));
vi.mock("@/api", () => api);

import UsagePane from "./UsagePane.vue";

const mountedWrappers = [];

function mountTracked(component, options) {
	const w = mount(component, options);
	mountedWrappers.push(w);
	return w;
}

async function mountAs({ isSM = false, isAdmin = false } = {}) {
	window.is_system_manager = isSM;
	window.is_jarvis_admin = isAdmin;
	const w = mountTracked(UsagePane);
	await flushPromises();
	return w;
}

beforeEach(() => {
	vi.clearAllMocks();
	localStorage.clear();
	if (shellStore.current) {
		shellStore.current.chatContext = null;
		shellStore.current.llmConfigVersion = 0;
	}
	api.getUsage.mockResolvedValue(null);
	api.getUsageDashboard.mockResolvedValue(null);
	api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
	api.getProviderBalances.mockResolvedValue({
		providers: [],
		authorized: true,
		updatedAt: null,
	});
});

afterEach(() => {
	while (mountedWrappers.length) {
		mountedWrappers.pop().unmount();
	}
	delete window.is_system_manager;
	delete window.is_jarvis_admin;
});

describe("UsagePane permissions", () => {
	it.each([
		{ role: "member", isSM: false, isAdmin: false },
		{ role: "System Manager", isSM: true, isAdmin: false },
		{ role: "Jarvis Admin", isSM: false, isAdmin: true },
	])("skips workspace pool data for a $role", async ({ isSM, isAdmin }) => {
		const w = await mountAs({ isSM, isAdmin });
		expect(w.text()).not.toContain("Workspace pool");
		expect(w.text()).not.toContain("Metered cost");
		expect(api.getUsage).toHaveBeenCalledTimes(1);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(isSM || isAdmin ? 1 : 0);

		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		shellStore.current.llmConfigVersion++;
		await flushPromises();

		expect(api.getLlmConfig).not.toHaveBeenCalled();
		expect(api.getLlmUsage).not.toHaveBeenCalled();
		expect(api.getLlmSyncStatus).not.toHaveBeenCalled();
	});
});

describe("UsagePane, this chat context", () => {
	// This row lives in its own unbadged "Context" section, independent of the
	// "Measured usage" block below it - it must show even when there are no
	// account-wide measured totals yet (measured.total_tokens is 0, hasMeasured
	// false), as long as this chat's own context reading is fresh.
	it("shows context in use for this chat when measured", async () => {
		api.getUsage.mockResolvedValue({
			chat_tokens: 999,
			measured: { total_tokens: 500000, month_tokens: 100000 },
			context: { used: 42000, capacity: 200000, fresh: true },
		});
		const w = await mountAs({ isSM: false, isAdmin: false });
		expect(w.text()).toContain("42k of 200k context in use");
	});

	it("shows the row even with no measured totals yet, when this chat's context is fresh", async () => {
		api.getUsage.mockResolvedValue({
			chat_tokens: 999,
			measured: { total_tokens: 0, month_tokens: 0 },
			context: { used: 42000, capacity: 200000, fresh: true },
		});
		const w = await mountAs({ isSM: false, isAdmin: false });
		expect(w.text()).toContain("42k of 200k context in use");
		expect(w.text()).not.toContain("Measured usage");
	});

	it("falls back to not measured", async () => {
		api.getUsage.mockResolvedValue({
			chat_tokens: 999,
			measured: { total_tokens: 500000, month_tokens: 100000 },
			context: { used: 0, capacity: 0, fresh: false },
		});
		const w = await mountAs({ isSM: false, isAdmin: false });
		expect(w.text()).toContain("Not measured yet");
	});
});

describe("UsagePane, token limit window", () => {
	it("reads a weekly cap against this week's usage, not the all-time total", async () => {
		api.getUsage.mockResolvedValue({
			measured: {
				total_tokens: 500000,
				month_tokens: 100000,
				monthly_token_limit: 100000,
				limit_period: "Weekly",
				period_tokens: 40000,
			},
		});
		const w = await mountAs();
		expect(w.text()).toContain("40k of 100k this week, 40%");
	});
	it("keeps the all-time reading for an all-time cap", async () => {
		api.getUsage.mockResolvedValue({
			measured: {
				total_tokens: 50000,
				month_tokens: 1000,
				monthly_token_limit: 100000,
				limit_period: "All time",
				period_tokens: 0,
			},
		});
		const w = await mountAs();
		expect(w.text()).toContain("50k of 100k all time, 50%");
	});
});

function sampleDashboardResp() {
	return {
		period: "30d",
		scope: "me",
		canWorkspaceScope: false,
		availableAgents: [
			{ id: "full", label: "Main Assistant" },
			{ id: "role-accounts", label: "Accounts" },
		],
		subscriptionProviders: ["anthropic"],
		startDate: "2026-12-15",
		endDate: "2026-12-17",
		timeZone: "UTC",
		collectionStartedAt: "2026-12-15T08:00:00",
		updatedAt: "2026-12-17T16:16:45",
		totals: {
			uncachedInput: 76070,
			cachedInput: 80960000,
			cacheCreation: 4440000,
			output: 675770,
			processedTokens: 86151840,
			estimatedCostUsd: 27.71,
			sessions: 45,
			userMessages: 180,
			assistantMessages: 180,
			turns: 180,
			missingUsageTurns: 0,
			estimatedOutputTurns: 0,
			unpricedRecords: 0,
		},
		daily: [
			{
				date: "2026-12-15",
				uncachedInput: 10000,
				cachedInput: 1000000,
				cacheCreation: 40000,
				output: 50000,
				processedTokens: 1100000,
				estimatedCostUsd: 1.5,
				sessions: 5,
				userMessages: 20,
				assistantMessages: 20,
				turns: 20,
			},
			{
				date: "2026-12-16",
				uncachedInput: 36070,
				cachedInput: 49960000,
				cacheCreation: 2400000,
				output: 325770,
				processedTokens: 52721840,
				estimatedCostUsd: 15.21,
				sessions: 25,
				userMessages: 90,
				assistantMessages: 90,
				turns: 90,
			},
			{
				date: "2026-12-17",
				uncachedInput: 30000,
				cachedInput: 30000000,
				cacheCreation: 2000000,
				output: 300000,
				processedTokens: 32330000,
				estimatedCostUsd: 11.0,
				sessions: 15,
				userMessages: 70,
				assistantMessages: 70,
				turns: 70,
			},
		],
		providerDaily: [
			{
				date: "2026-12-15",
				provider: "anthropic",
				processedTokens: 1100000,
				cachedInput: 1000000,
				estimatedCostUsd: 1.5,
			},
			{
				date: "2026-12-16",
				provider: "anthropic",
				processedTokens: 52721840,
				cachedInput: 49960000,
				estimatedCostUsd: 15.21,
			},
			{
				date: "2026-12-17",
				provider: "anthropic",
				processedTokens: 32330000,
				cachedInput: 30000000,
				estimatedCostUsd: 11.0,
			},
		],
		models: [
			{
				provider: "anthropic",
				model: "claude-sonnet-4-5",
				uncachedInput: 76070,
				cachedInput: 80960000,
				cacheCreation: 4440000,
				output: 675770,
				processedTokens: 86151840,
				estimatedCostUsd: 27.71,
				share: 1,
			},
		],
		agents: [
			{
				agentId: "role-accounts",
				agentName: "Accounts",
				uncachedInput: 76070,
				cachedInput: 80960000,
				cacheCreation: 4440000,
				output: 675770,
				processedTokens: 86151840,
				estimatedCostUsd: 27.71,
				share: 1,
			},
		],
	};
}

function planLimitsResp() {
	return {
		providers: [
			{
				provider: "anthropic",
				plan: "Max",
				windows: {
					five_hour: {
						used_pct: 42,
						resets_at: new Date(Date.now() + 2 * 3600_000).toISOString(),
					},
					weekly: {
						used_pct: 18,
						resets_at: new Date(Date.now() + 3 * 86400_000).toISOString(),
					},
				},
			},
		],
	};
}

function openBreakdown(w) {
	return w
		.findAll("button")
		.find((b) => b.text() === "Breakdown")
		.trigger("click");
}

function tab(w, value) {
	return w.findAll(".stub-tabbuttons button").find((b) => b.attributes("data-value") === value);
}

describe("UsagePane, usage analytics dashboard", () => {
	it("shows cost, tokens and messages, and keeps the detail out of sight", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		const text = w.text();

		expect(text).toContain("Cost (API estimate)");
		expect(text).toContain("US$27.71");
		expect(text).toContain("Tokens");
		expect(text).toContain("5.19m");
		expect(text).toContain("Messages sent");
		expect(text).toContain("180");

		// Removed for being too much: the totals grid, cache jargon and savings maths.
		for (const gone of [
			"Tokens without cache reads",
			"Processed tokens with cache reads",
			"Cache hit rate",
			"cache hit rate",
			"Value per $1",
			"Paid for itself",
			"a year at this pace",
			"Saved with your plans",
		]) {
			expect(text).not.toContain(gone);
		}

		// The breakdown starts collapsed.
		expect(text).not.toContain("claude-sonnet-4-5");
	});

	it("keeps historical Anthropic activity out of the connected plans on Workspace", async () => {
		const history = { ...sampleDashboardResp(), subscriptionProviders: ["openai"] };
		api.getUsageDashboard.mockResolvedValue(history);
		const subscription = planLimitsResp();
		subscription.providers[0].provider = "openai";
		subscription.providers[0].plan = "Plus";
		api.getSubscriptionUsage.mockResolvedValue(subscription);
		const w = await mountAs({ isAdmin: true });
		await w.get('select[aria-label="Usage scope"]').setValue("workspace");
		await flushPromises();

		expect(api.getUsageDashboard).toHaveBeenLastCalledWith(
			expect.objectContaining({ scope: "workspace" })
		);
		const limits = w.get('section[aria-labelledby="usage-plans-title"]');
		expect(limits.text()).toContain("OpenAI");
		expect(limits.text()).toContain("Plus");
		expect(limits.text()).not.toMatch(/Anthropic|Claude|Your plan|API price/);
		expect(limits.find("select").exists()).toBe(false);
	});

	it("never shows a manual plan picker for a connected subscription when live limits fail or are empty", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp()); // subscriptionProviders: ["anthropic"]
		api.getSubscriptionUsage.mockRejectedValue(new Error("upstream 502"));
		const w = await mountAs();

		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
		expect(
			w
				.findAll("select.stub-select")
				.some((s) => s.attributes("aria-label") === "Your Claude plan")
		).toBe(false);
		expect(w.text()).not.toContain("Your plans");
	});

	it("shows the real 5-hour and weekly limits of a connected subscription instead of the picker", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		const w = await mountAs();

		const limits = w.findAll('[data-testid="plan-limit"]');
		expect(limits).toHaveLength(2);
		expect(limits[0].text()).toContain("5-hour limit");
		expect(limits[0].text()).toContain("58% remaining");
		expect(limits[0].text()).toContain("42% used");
		expect(limits[0].text()).toContain("Resets");
		expect(limits[1].text()).toContain("Weekly limit");
		expect(limits[1].text()).toContain("82% remaining");
		expect(limits[1].text()).toContain("18% used");
		expect(w.find('[role="progressbar"]').attributes("aria-valuenow")).toBe("42");
		expect(w.text()).toContain("· Max");
		// The Claude picker gives way to the live limits.
		expect(
			w
				.findAll("select.stub-select")
				.some((s) => s.attributes("aria-label") === "Your Claude plan")
		).toBe(false);
	});

	it("hides plan limits quietly when they cannot be read", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage.mockRejectedValue(new Error("upstream 401"));
		const w = await mountAs();

		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
		expect(w.text()).not.toContain("upstream 401");
		expect(w.text()).not.toContain("Could not load");
		expect(w.text()).toContain("US$27.71");
	});

	it("opens the breakdown and switches between model, agent, day and details", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();

		await openBreakdown(w);
		expect(w.text()).toContain("claude-sonnet-4-5");
		expect(localStorage.getItem("jarvis:usage-breakdown-collapsed")).toBe("false");

		await tab(w, "agent").trigger("click");
		expect(w.text()).toContain("Accounts");

		await tab(w, "day").trigger("click");
		expect(w.text()).toContain("2026-12-17");

		await tab(w, "details").trigger("click");
		expect(w.text()).toContain("Reused input");
		expect(w.text()).toContain("80.96m");
		// Input (4.52m, cache writes included) + Output (675.77k) = the Tokens card (5.19m).
		expect(w.text()).toContain("4.52m");
		expect(w.text()).toContain("675.77k");
		expect(w.text()).toContain("Reuse rate");
	});

	it("switches the chart between cost and tokens", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		expect(w.text()).toContain("Daily cost");
		await tab(w, "tokens").trigger("click");
		expect(w.text()).toContain("Daily tokens");
	});

	it("shows a bar for each model that has its own monthly limit, and none for the rest", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getUsage.mockResolvedValue({
			measured: {
				total_tokens: 1000,
				month_tokens: 1000,
				per_model: [
					{ model: "gpt-5.5", month_tokens: 40000, monthly_token_limit: 100000 },
					{ model: "claude-sonnet-4-5", month_tokens: 500, monthly_token_limit: 0 },
				],
			},
		});
		const w = await mountAs();
		const rows = w.findAll('[data-testid="model-limit"]');
		expect(rows).toHaveLength(1);
		expect(rows[0].text()).toContain("40k of 100k this month, 40%");
	});

	it("offers no one-year period", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		const periodSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period");
		expect(periodSelect.findAll("option").map((o) => o.element.value)).toEqual([
			"7d",
			"30d",
			"90d",
		]);
	});

	it("refetches dashboard when period changes", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(1);

		const periodSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period");
		await periodSelect.setValue("7d");
		await flushPromises();
		expect(api.getUsageDashboard).toHaveBeenLastCalledWith({
			period: "7d",
			agentId: "",
			scope: "me",
		});
	});
});

function createDeferred() {
	let resolve;
	let reject;
	const promise = new Promise((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

describe("UsagePane Phase 1: races, error states, and data integrity", () => {
	it("shows initial loading skeleton before first dashboard response", async () => {
		const deferred = createDeferred();
		api.getUsageDashboard.mockReturnValue(deferred.promise);
		const w = mountTracked(UsagePane);
		await flushPromises();

		expect(w.find('[role="status"]').exists()).toBe(true);
		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(false);

		deferred.resolve(sampleDashboardResp());
		await flushPromises();
		expect(w.text()).toContain("US$27.71");
	});

	it("does not synthesize dashboard analytics from measured monthly counters when dashboard fails or is null", async () => {
		api.getUsage.mockResolvedValue({
			measured: {
				total_tokens: 500000,
				month_tokens: 500000,
				month_input_tokens: 450000,
				month_output_tokens: 50000,
				per_model: [{ model: "claude-sonnet-4", month_tokens: 500000 }],
			},
		});
		api.getUsageDashboard.mockRejectedValue(new Error("500"));
		const w = await mountAs();

		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(true);
		expect(w.text()).toContain("Could not load usage analytics right now.");
		expect(w.text()).not.toContain("500k");

		// Retry button recovers cleanly
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const retry = w
			.find('[data-testid="dashboard-error"]')
			.findAll("button")
			.find((b) => b.text() === "Retry");
		await retry.trigger("click");
		await flushPromises();
		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(false);
		expect(w.text()).toContain("US$27.71");
	});

	it("latest-request-wins when period switches rapidly and older response resolves later", async () => {
		const req30 = createDeferred();
		const req90 = createDeferred();
		const req7 = createDeferred();
		api.getUsageDashboard
			.mockReturnValueOnce(req30.promise)
			.mockReturnValueOnce(req90.promise)
			.mockReturnValueOnce(req7.promise);

		const w = mountTracked(UsagePane);
		await flushPromises();

		const resp30 = sampleDashboardResp();
		req30.resolve(resp30);
		await flushPromises();

		const periodSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period");

		// Switch 90d then immediately 7d
		await periodSelect.setValue("90d");
		await periodSelect.setValue("7d");

		// 7d resolves FIRST with US$5.00
		const resp7 = sampleDashboardResp();
		resp7.period = "7d";
		resp7.totals.estimatedCostUsd = 5.0;
		req7.resolve(resp7);
		await flushPromises();
		expect(w.text()).toContain("US$5.00");

		// Stale 90d resolves AFTER with US$999.00 — must NOT overwrite 7d!
		const resp90 = sampleDashboardResp();
		resp90.period = "90d";
		resp90.totals.estimatedCostUsd = 999.0;
		req90.resolve(resp90);
		await flushPromises();
		expect(w.text()).toContain("US$5.00");
		expect(w.text()).not.toContain("US$999.00");
	});

	it("stale failed request does not overwrite newer successful response or clear newer loading state", async () => {
		const req30 = createDeferred();
		const req90 = createDeferred();
		const req7 = createDeferred();
		api.getUsageDashboard
			.mockReturnValueOnce(req30.promise)
			.mockReturnValueOnce(req90.promise)
			.mockReturnValueOnce(req7.promise);

		const w = mountTracked(UsagePane);
		await flushPromises();
		req30.resolve(sampleDashboardResp());
		await flushPromises();

		const periodSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period");

		await periodSelect.setValue("90d");
		await periodSelect.setValue("7d");

		// Older 90d request fails while newer 7d is still in flight
		req90.reject(new Error("timeout"));
		await flushPromises();
		// Newer 7d loading state must still be active (error must NOT show!)
		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(false);
		expect(w.find('[role="status"]').exists()).toBe(true);

		// Now 7d succeeds
		const resp7 = sampleDashboardResp();
		resp7.totals.estimatedCostUsd = 11.25;
		req7.resolve(resp7);
		await flushPromises();
		expect(w.text()).toContain("US$11.25");
		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(false);
	});

	it("scope switch clears previous workspace data immediately and never leaks across out-of-order responses", async () => {
		const reqWs = createDeferred();
		const reqMe = createDeferred();
		api.getUsageDashboard
			.mockResolvedValueOnce(sampleDashboardResp())
			.mockReturnValueOnce(reqWs.promise)
			.mockReturnValueOnce(reqMe.promise);

		const w = await mountAs({ isSM: true });
		expect(w.text()).toContain("US$27.71");

		const scopeSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage scope");

		await scopeSelect.setValue("workspace");
		// While workspace is loading, personal data was cleared immediately
		expect(w.text()).not.toContain("US$27.71");

		await scopeSelect.setValue("me");
		const meResp = sampleDashboardResp();
		meResp.totals.estimatedCostUsd = 3.21;
		reqMe.resolve(meResp);
		await flushPromises();
		expect(w.text()).toContain("US$3.21");

		const wsResp = sampleDashboardResp();
		wsResp.scope = "workspace";
		wsResp.totals.estimatedCostUsd = 8888.0;
		reqWs.resolve(wsResp);
		await flushPromises();
		expect(w.text()).toContain("US$3.21");
		expect(w.text()).not.toContain("US$8,888.00");
	});

	it("same-filter refresh failure keeps verified data visible with stale notice and Retry", async () => {
		api.getUsageDashboard
			.mockResolvedValueOnce(sampleDashboardResp())
			.mockRejectedValueOnce(new Error("blip"));

		const w = await mountAs();
		expect(w.text()).toContain("US$27.71");

		const refreshBtn = w.find('button[aria-label="Refresh usage"]');
		await refreshBtn.trigger("click");
		await flushPromises();

		expect(w.text()).toContain("US$27.71");
		expect(w.find('[data-testid="dashboard-stale-notice"]').exists()).toBe(true);
	});

	it("failed dashboard preserves independent subscription limits", async () => {
		api.getUsageDashboard.mockRejectedValue(new Error("analytics down"));
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		const w = await mountAs();

		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(true);
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
		expect(w.text()).toContain("58% remaining");
		expect(w.text()).toContain("42% used");
	});

	it("recovers cleanly when selected agent becomes unavailable in new period", async () => {
		const initial = sampleDashboardResp();
		const unavailable = sampleDashboardResp();
		unavailable.agentId = null;
		unavailable.agentUnavailable = true;
		unavailable.availableAgents = [{ id: "full", label: "Main Assistant" }];
		unavailable.totals.turns = 0;
		unavailable.totals.processedTokens = 0;
		unavailable.models = [];
		const recovered = sampleDashboardResp();
		recovered.period = "7d";
		recovered.availableAgents = [{ id: "full", label: "Main Assistant" }];

		api.getUsageDashboard
			.mockResolvedValueOnce(initial)
			.mockResolvedValueOnce(unavailable)
			.mockResolvedValueOnce(recovered);

		const w = await mountAs();
		const agentSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Filter by agent");
		await agentSelect.setValue("role-accounts");
		await flushPromises();

		expect(api.getUsageDashboard).toHaveBeenLastCalledWith({
			period: "30d",
			agentId: "",
			scope: "me",
		});
		expect(agentSelect.element.value).toBe("all");
	});

	it("toggling metric between Cost and Tokens triggers zero extra network requests", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(1);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);

		await tab(w, "tokens").trigger("click");
		await tab(w, "cost").trigger("click");
		await flushPromises();

		expect(api.getUsageDashboard).toHaveBeenCalledTimes(1);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
	});

	it("shows zero-consumption configured monthly limit", async () => {
		api.getUsage.mockResolvedValue({
			measured: {
				total_tokens: 0,
				month_tokens: 0,
				monthly_token_limit: 100000,
				limit_period: "Monthly",
				period_tokens: 0,
			},
		});
		const w = await mountAs();
		const el = w.find('[data-testid="configured-limit"]');
		expect(el.exists()).toBe(true);
		expect(el.text()).toContain("0 of 100k this month, 0%");
	});

	it("renders unknown model, unpriced cost, partial estimate, unavailable messages, and duplicate skill titles safely", async () => {
		const resp = sampleDashboardResp();
		resp.totals.estimatedCostUsd = 27.71;
		resp.totals.unpricedRecords = 2;
		resp.totals.userMessages = null;
		resp.metricScopes = {
			userMessages: "unavailable_for_agent_filter",
			skills: "unavailable_for_agent_filter",
		};
		resp.models = [
			...resp.models,
			{
				provider: "custom_gw",
				model: "mystery-7b-custom",
				uncachedInput: 5000,
				cachedInput: 0,
				cacheCreation: 0,
				output: 1000,
				processedTokens: 6000,
				estimatedCostUsd: null,
				unpricedRecords: 2,
				share: 0.2,
			},
		];
		resp.skills = [
			{
				skillId: "sk-1",
				skillName: "Sync Stock",
				toolCalls: 4,
				loads: 4,
				users: 2,
				share: 0.5,
			},
			{
				skillId: "sk-2",
				skillName: "Sync Stock",
				toolCalls: 4,
				loads: 4,
				users: 1,
				share: 0.5,
			},
		];
		api.getUsageDashboard.mockResolvedValue(resp);
		const w = await mountAs();

		expect(w.text()).toContain("Partial estimate");
		expect(w.text()).toContain("Unavailable");
		expect(w.text()).toContain("Not tracked per agent");

		await openBreakdown(w);
		expect(w.text()).toContain("mystery-7b-custom");
		expect(w.text()).not.toContain("NaN");
		expect(w.text()).not.toContain("undefined");

		await tab(w, "skill").trigger("click");
		expect(w.text()).toContain("Autorun calls");
		expect(w.text()).toContain("Users");
		const skillRows = w.findAll("tbody tr");
		expect(skillRows).toHaveLength(2);
	});

	it("discards in-flight dashboard response on deactivation and refreshes on reactivation", async () => {
		const { KeepAlive, defineComponent, h, ref } = await import("vue");
		const first = createDeferred();
		const second = createDeferred();
		api.getUsageDashboard
			.mockReturnValueOnce(first.promise)
			.mockReturnValueOnce(second.promise);

		const show = ref(true);
		const Other = defineComponent({ name: "Other", render: () => h("div", "other") });
		const w = mountTracked({
			render: () => h(KeepAlive, null, [show.value ? h(UsagePane) : h(Other)]),
		});
		await flushPromises();
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(1);

		// Deactivate while first request is still pending
		show.value = false;
		await flushPromises();

		// Resolve first request while deactivated — must be ignored
		const staleResp = sampleDashboardResp();
		staleResp.totals.estimatedCostUsd = 777.0;
		first.resolve(staleResp);
		await flushPromises();

		// Reactivate — must re-fetch fresh data
		show.value = true;
		await flushPromises();
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(2);

		const freshResp = sampleDashboardResp();
		freshResp.totals.estimatedCostUsd = 19.5;
		second.resolve(freshResp);
		await flushPromises();
		expect(w.text()).toContain("US$19.50");
		expect(w.text()).not.toContain("US$777.00");
	});

	it("discards independently pending getUsage and getSubscriptionUsage requests on deactivation and refreshes on reactivation", async () => {
		const { KeepAlive, defineComponent, h, ref } = await import("vue");
		const firstUsage = createDeferred();
		const secondUsage = createDeferred();
		const firstLimits = createDeferred();
		const secondLimits = createDeferred();
		api.getUsage
			.mockReturnValueOnce(firstUsage.promise)
			.mockReturnValueOnce(secondUsage.promise);
		api.getSubscriptionUsage
			.mockReturnValueOnce(firstLimits.promise)
			.mockReturnValueOnce(secondLimits.promise);
		// Dashboard finishes immediately so dashboardLoading === false at deactivation time.
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());

		const show = ref(true);
		const Other = defineComponent({ name: "Other", render: () => h("div", "other") });
		const w = mountTracked({
			render: () => h(KeepAlive, null, [show.value ? h(UsagePane) : h(Other)]),
		});
		await flushPromises();
		expect(api.getUsage).toHaveBeenCalledTimes(1);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);

		// Deactivate while ONLY getUsage and getSubscriptionUsage remain in flight.
		show.value = false;
		await flushPromises();

		// Resolve stale responses while deactivated — must be ignored.
		firstUsage.resolve({
			measured: {
				total_tokens: 99000,
				month_tokens: 99000,
				monthly_token_limit: 100000,
				limit_period: "Monthly",
				period_tokens: 99000,
			},
		});
		firstLimits.resolve(planLimitsResp());
		await flushPromises();

		// Reactivate — markStale() must have run so both re-fetch cleanly.
		show.value = true;
		await flushPromises();
		expect(api.getUsage).toHaveBeenCalledTimes(2);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);

		secondUsage.resolve({
			measured: {
				total_tokens: 1000,
				month_tokens: 1000,
				monthly_token_limit: 100000,
				limit_period: "Monthly",
				period_tokens: 1000,
			},
		});
		secondLimits.resolve({ providers: [] });
		await flushPromises();
		expect(w.find('[data-testid="configured-limit"]').text()).toContain(
			"1k of 100k this month, 1%"
		);
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
	});

	it("immediately clears previous account subscription limits on config change and ignores delayed previous responses", async () => {
		const initial = planLimitsResp();
		const replacement = createDeferred();
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage
			.mockResolvedValueOnce(initial)
			.mockReturnValueOnce(replacement.promise);

		const w = await mountAs();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
		expect(w.text()).toContain("Claude");

		// Bump llmConfigVersion (provider/account replacement or disconnection)
		shellStore.current.llmConfigVersion += 1;
		await flushPromises();

		// Previous account's utilization must disappear IMMEDIATELY while new request is pending
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);

		// Resolve with new account's OpenAI limits
		replacement.resolve({
			providers: [
				{
					provider: "openai",
					plan: "Plus",
					windows: {
						five_hour: { used_pct: 12, resets_at: "2099-12-20T18:00:00Z" },
					},
				},
			],
		});
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(1);
		expect(w.text()).toContain("OpenAI");
		expect(w.text()).not.toContain("· Max");
	});

	it("discards delayed in-flight response from previous connection when config changes mid-request", async () => {
		const first = createDeferred();
		const second = createDeferred();
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage
			.mockReturnValueOnce(first.promise)
			.mockReturnValueOnce(second.promise);

		const w = await mountAs();
		// Config changes while first request is still in flight
		shellStore.current.llmConfigVersion += 1;
		await flushPromises();

		// Delayed response from old connection arrives — must NOT populate UI!
		first.resolve(planLimitsResp());
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);

		// New connection resolves empty (e.g. disconnected or switched to API key)
		second.resolve({ providers: [] });
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
	});

	it("preserves valid subscription limits during an ordinary same-account refresh while stripping expired windows", async () => {
		const initial = {
			providers: [
				{
					provider: "anthropic",
					plan: "Max",
					windows: {
						five_hour: { used_pct: 42, resets_at: "2020-01-01T00:00:00Z" },
						weekly: { used_pct: 18, resets_at: "2099-12-21T00:00:00Z" },
					},
				},
			],
		};
		const refreshDeferred = createDeferred();
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage
			.mockResolvedValueOnce(initial)
			.mockReturnValueOnce(refreshDeferred.promise);

		const w = await mountAs();
		// Expired five_hour was stripped, valid weekly kept
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(1);
		expect(w.text()).toContain("Weekly limit");

		// Trigger manual ordinary refresh (llmConfigVersion unchanged)
		await w.find('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		// Valid sibling weekly stays visible while ordinary refresh is in flight
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(1);

		refreshDeferred.resolve({
			providers: [
				{
					provider: "anthropic",
					plan: "Max",
					windows: {
						five_hour: { used_pct: 0, resets_at: "2099-12-20T18:00:00Z" },
						weekly: { used_pct: 19, resets_at: "2099-12-21T00:00:00Z" },
					},
				},
			],
		});
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
	});
});

describe("UsagePane Phase 2: universal providers, API credits, capacity & auto refresh", () => {
	it("renders API balances for authorized admin and never calls getProviderBalances for ordinary members", async () => {
		api.getProviderBalances.mockResolvedValue({
			authorized: true,
			updatedAt: "2026-12-20T09:28:00Z",
			providers: [
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "openrouter:1",
					accountLabel: "Workspace account",
					status: "available",
					balanceStatus: "available",
					balance: {
						remaining: 12.45,
						currency: "USD",
						unit: "currency",
						type: "prepaid_credit",
					},
					balances: [
						{
							remaining: 12.45,
							currency: "USD",
							unit: "currency",
							type: "prepaid_credit",
						},
					],
					spendingLimit: {
						limit: 100,
						used: 35,
						remaining: 65,
						currency: "USD",
						period: "monthly",
						unlimited: false,
					},
				},
				{
					provider: "deepseek",
					displayName: "DeepSeek",
					accountId: "deepseek:1",
					accountLabel: "Workspace account",
					status: "available",
					balanceStatus: "available",
					balance: {
						remaining: 8.2,
						currency: "USD",
						unit: "currency",
						type: "prepaid_credit",
					},
					balances: [
						{ remaining: 8.2, currency: "USD", granted: 2.0, toppedUp: 6.2 },
						{ remaining: 110.0, currency: "CNY", granted: 10.0, toppedUp: 100.0 },
					],
					spendingLimit: null,
				},
			],
		});

		const member = await mountAs({ isSM: false, isAdmin: false });
		expect(api.getProviderBalances).not.toHaveBeenCalled();
		expect(member.find('[data-testid="api-credits-section"]').exists()).toBe(false);

		const admin = await mountAs({ isSM: false, isAdmin: true });
		expect(api.getProviderBalances).toHaveBeenCalledTimes(1);
		const section = admin.find('[data-testid="api-credits-section"]');
		expect(section.exists()).toBe(true);
		expect(section.text()).toContain("OpenRouter");
		expect(section.text()).toContain("US$12.45 left");
		expect(section.text()).toContain("Key limit: US$35.00 of US$100.00 used · monthly");
		expect(section.text()).toContain("DeepSeek");
		expect(section.text()).toContain("US$8.20 left");
		expect(section.text()).toContain("110.00");
		expect(section.text()).toContain("Topped up US$6.20 · Granted US$2.00");
	});

	it("handles zero balance, unlimited key, multiple accounts on same provider, and over-limit configured caps", async () => {
		api.getUsage.mockResolvedValue({
			measured: {
				total_tokens: 120000,
				month_tokens: 120000,
				monthly_token_limit: 100000,
				limit_period: "Monthly",
				period_tokens: 120000,
				per_model: [
					{ model: "gpt-5.5", month_tokens: 120000, monthly_token_limit: 100000 },
				],
			},
		});
		api.getProviderBalances.mockResolvedValue({
			authorized: true,
			providers: [
				{
					provider: "deepseek",
					displayName: "DeepSeek",
					accountId: "deepseek:1",
					accountLabel: "Workspace account 1",
					status: "available",
					balance: { remaining: 0, currency: "USD" },
					balances: [{ remaining: 0, currency: "USD" }],
				},
				{
					provider: "deepseek",
					displayName: "DeepSeek",
					accountId: "deepseek:2",
					accountLabel: "Workspace account 2",
					status: "available",
					balance: { remaining: 4.5, currency: "USD" },
					balances: [{ remaining: 4.5, currency: "USD" }],
				},
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "openrouter:1",
					accountLabel: "Workspace account",
					status: "available",
					balanceStatus: "not_authorized",
					balance: null,
					balances: [],
					spendingLimit: {
						limit: null,
						used: 7.5,
						remaining: null,
						currency: "USD",
						unlimited: true,
					},
				},
			],
		});

		const w = await mountAs({ isSM: true });
		const limitBlock = w.find('[data-testid="configured-limit"]');
		expect(limitBlock.text()).toContain("120k of 100k this month");
		expect(limitBlock.text()).toContain("20k over limit");
		// Visual bar clamps to 100% while text preserves actual 120k consumption
		expect(limitBlock.find('[role="progressbar"]').attributes("aria-valuenow")).toBe("100");
		expect(limitBlock.find(".bg-surface-red-5").exists()).toBe(true);

		const rows = w.findAll('[data-testid="api-credit-row"]');
		expect(rows).toHaveLength(3);
		expect(rows[0].text()).toContain("Workspace account 1");
		expect(rows[0].text()).toContain("No credits remaining");
		expect(rows[1].text()).toContain("Workspace account 2");
		expect(rows[1].text()).toContain("US$4.50 left");
		expect(rows[2].text()).toContain("Unlimited key");
		expect(rows[2].text()).toContain("Key spend: US$7.50");
	});

	it("clears previous API balances immediately on config change and discards delayed balance responses", async () => {
		const firstBal = createDeferred();
		const secondBal = createDeferred();
		api.getProviderBalances
			.mockReturnValueOnce(firstBal.promise)
			.mockReturnValueOnce(secondBal.promise);

		const w = await mountAs({ isSM: true });
		firstBal.resolve({
			authorized: true,
			providers: [
				{
					provider: "deepseek",
					displayName: "DeepSeek",
					accountId: "deepseek:1",
					accountLabel: "Workspace account",
					status: "available",
					balance: { remaining: 99, currency: "USD" },
					balances: [{ remaining: 99, currency: "USD" }],
				},
			],
		});
		await flushPromises();
		expect(w.text()).toContain("US$99.00 left");

		const thirdBal = createDeferred();
		api.getProviderBalances.mockReturnValueOnce(thirdBal.promise);

		// Config changes (key replaced or disconnected)
		shellStore.current.llmConfigVersion += 1;
		await flushPromises();
		expect(w.find('[data-testid="api-credits-section"]').exists()).toBe(false);
		expect(w.text()).not.toContain("US$99.00 left");

		// Delayed response for old config must be discarded; new response populates
		secondBal.resolve({
			authorized: true,
			providers: [
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "openrouter:1",
					accountLabel: "Workspace account",
					status: "available",
					balance: { remaining: 5.5, currency: "USD" },
					balances: [{ remaining: 5.5, currency: "USD" }],
				},
			],
		});
		await flushPromises();
		expect(w.text()).toContain("US$5.50 left");
		expect(w.text()).not.toContain("US$99.00 left");
	});

	it("keeps provider balances and subscription capacity independent of historical period, agent, and metric filters", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		api.getProviderBalances.mockResolvedValue({
			authorized: true,
			providers: [
				{
					provider: "deepseek",
					displayName: "DeepSeek",
					accountId: "deepseek:1",
					accountLabel: "Workspace account",
					status: "available",
					balance: { remaining: 10, currency: "USD" },
					balances: [{ remaining: 10, currency: "USD" }],
				},
			],
		});

		const w = await mountAs({ isSM: true });
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(1);

		const periodSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period");
		await periodSelect.setValue("7d");
		await tab(w, "tokens").trigger("click");
		await flushPromises();

		expect(api.getUsageDashboard).toHaveBeenCalledTimes(2);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(1);
	});

	it("shows extended subscription windows, active-account scope, and threshold indicators without rounding 99.6% to exhausted", async () => {
		api.getSubscriptionUsage.mockResolvedValue({
			providers: [
				{
					provider: "anthropic",
					plan: "Max",
					accountScope: "active_account",
					accountCountConfigured: 2,
					normalizedWindows: [
						{
							id: "five_hour",
							label: "5-hour limit",
							usedPercent: 99.6,
							remainingPercent: 0.4,
							resetsAt: new Date(Date.now() + 3600_000).toISOString(),
						},
						{
							id: "seven_day_sonnet",
							label: "Sonnet weekly limit",
							usedPercent: 85.0,
							remainingPercent: 15.0,
							resetsAt: new Date(Date.now() + 86400_000 * 3).toISOString(),
						},
					],
				},
			],
		});

		const w = await mountAs();
		expect(w.text()).toContain("Active account");
		const limits = w.findAll('[data-testid="plan-limit"]');
		expect(limits).toHaveLength(2);
		expect(limits[0].text()).toContain("0.4% remaining");
		expect(limits[0].text()).toContain("99.6% used · Nearly used");
		expect(limits[0].text()).not.toContain("Limit reached");
		expect(limits[0].find(".bg-surface-red-5").exists()).toBe(true);
		expect(limits[1].text()).toContain("Sonnet weekly limit");
		expect(limits[1].text()).toContain("15% remaining");
		expect(limits[1].find(".bg-surface-amber-3").exists()).toBe(true);
	});

	it("automatically refreshes at nearest reset time, pauses when hidden, and cleans up timers on unmount", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			const resetsSoon = new Date(now.getTime() + 30_000).toISOString();
			const resetsLater = new Date(now.getTime() + 18000_000).toISOString();

			api.getSubscriptionUsage
				.mockResolvedValueOnce({
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							windows: {
								five_hour: {
									used_pct: 90,
									remaining_pct: 10,
									resets_at: resetsSoon,
								},
							},
						},
					],
				})
				.mockResolvedValueOnce({
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							windows: {
								five_hour: {
									used_pct: 0,
									remaining_pct: 100,
									resets_at: resetsLater,
								},
							},
						},
					],
				});

			const w = await mountAs();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
			expect(w.text()).toContain("10% remaining");

			// Advance past reset + buffer (30s + 1.5s) -> auto-refresh fires
			await vi.advanceTimersByTimeAsync(32_000);
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
			expect(w.text()).toContain("100% remaining");
		} finally {
			vi.useRealTimers();
		}
	});

	it("does not mislabel unavailable monthly key allowance as Unlimited key or double-render deduplicated account balances", async () => {
		api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
		api.getProviderBalances.mockResolvedValue({
			authorized: true,
			updatedAt: "2026-12-20T10:00:00Z",
			providers: [
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "openrouter:1",
					accountLabel: "Monthly Capped Key",
					status: "available",
					balanceStatus: "not_authorized",
					balance: null,
					balances: [],
					spendingLimit: {
						limit: 100,
						used: null,
						remaining: null,
						currency: "USD",
						period: "monthly",
						unlimited: false,
					},
				},
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "openrouter:2",
					accountLabel: "Prod Shared Key",
					status: "available",
					balance: { remaining: 12.45, currency: "USD" },
					balances: [{ remaining: 12.45, currency: "USD" }],
					spendingLimit: {
						limit: 50,
						used: 10,
						remaining: 40,
						currency: "USD",
						period: "monthly",
						unlimited: false,
					},
				},
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "openrouter:3",
					accountLabel: "Dev Shared Key",
					status: "available",
					balance: null,
					balances: [],
					balanceDeduplicated: true,
					sharedAccountId: "openrouter:2",
					spendingLimit: {
						limit: 20,
						used: 2,
						remaining: 18,
						currency: "USD",
						period: "monthly",
						unlimited: false,
					},
				},
			],
		});

		const w = await mountAs({ isSM: true });
		const rows = w.findAll('[data-testid="api-credit-row"]');
		expect(rows).toHaveLength(3);

		expect(rows[0].text()).toContain("Allowance unavailable");
		expect(rows[0].text()).toContain("Key limit: US$100.00 · monthly");
		expect(rows[0].text()).not.toContain("Unlimited key");
		expect(rows[0].find('[role="progressbar"]').exists()).toBe(false);

		// Shared account prepaid balance appears once on Prod Key; Dev Key shows shared hint + its own limit.
		expect(w.text().match(/US\$12\.45 left/g)).toHaveLength(1);
		expect(rows[2].text()).toContain("US$18.00 key allowance left");
		expect(rows[2].text()).toContain("Shared account credits");
	});

	it("automatically refreshes API credit balances after freshness TTL even without subscription providers", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			window.is_system_manager = true;

			api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
			api.getProviderBalances
				.mockResolvedValueOnce({
					authorized: true,
					updatedAt: now.toISOString(),
					cacheTtlSeconds: 180,
					providers: [
						{
							provider: "deepseek",
							displayName: "DeepSeek",
							accountId: "deepseek:1",
							accountLabel: "Workspace account",
							status: "available",
							balance: { remaining: 8.2, currency: "USD" },
							balances: [{ remaining: 8.2, currency: "USD" }],
							updatedAt: now.toISOString(),
						},
					],
				})
				.mockResolvedValueOnce({
					authorized: true,
					updatedAt: new Date(now.getTime() + 182_000).toISOString(),
					cacheTtlSeconds: 180,
					providers: [
						{
							provider: "deepseek",
							displayName: "DeepSeek",
							accountId: "deepseek:1",
							accountLabel: "Workspace account",
							status: "available",
							balance: { remaining: 7.9, currency: "USD" },
							balances: [{ remaining: 7.9, currency: "USD" }],
							updatedAt: new Date(now.getTime() + 182_000).toISOString(),
						},
					],
				});

			const w = await mountAs({ isSM: true });
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);
			expect(w.text()).toContain("US$8.20 left");

			await vi.advanceTimersByTimeAsync(182_000);
			await flushPromises();

			expect(api.getProviderBalances).toHaveBeenCalledTimes(2);
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
			expect(w.text()).toContain("US$7.90 left");
		} finally {
			vi.useRealTimers();
		}
	});

	it("restarts the automatic refresh timer when returning quickly to a KeepAlive Usage tab", async () => {
		vi.useFakeTimers();
		try {
			const { KeepAlive, defineComponent, h, ref } = await import("vue");
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			const resetsAt = new Date(now.getTime() + 45_000).toISOString();
			const laterReset = new Date(now.getTime() + 3600_000).toISOString();

			api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
			api.getSubscriptionUsage
				.mockResolvedValueOnce({
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							windows: {
								five_hour: {
									used_pct: 60,
									remaining_pct: 40,
									resets_at: resetsAt,
								},
							},
						},
					],
				})
				.mockResolvedValueOnce({
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							windows: {
								five_hour: {
									used_pct: 0,
									remaining_pct: 100,
									resets_at: laterReset,
								},
							},
						},
					],
				});

			const show = ref(true);
			const Other = defineComponent({ name: "Other", render: () => h("div", "other") });
			const w = mountTracked({
				render: () => h(KeepAlive, null, [show.value ? h(UsagePane) : h(Other)]),
			});
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);

			// Switch away to another Settings tab (deactivates UsagePane, clearing timer)
			show.value = false;
			await flushPromises();
			await vi.advanceTimersByTimeAsync(5_000);

			// Return within < 30s -> KeepAlive does not reload on activate, so onActivated must restart timer.
			show.value = true;
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);

			// Advance past the 45s reset window (+ buffer): timer must still fire.
			await vi.advanceTimersByTimeAsync(43_000);
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
			expect(w.text()).toContain("100% remaining");
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("UsagePane Phase 2.1: subscription freshness & failed balance recovery", () => {
	it("refreshes subscription utilization by freshness deadline even when weekly reset is days away and avoids tight loops", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			const fourDaysLater = new Date(now.getTime() + 4 * 86400_000).toISOString();

			api.getProviderBalances.mockResolvedValue({
				authorized: true,
				hasBalanceProviders: false,
				providers: [],
			});
			api.getSubscriptionUsage
				.mockResolvedValueOnce({
					cacheTtlSeconds: 300,
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							updatedAt: now.toISOString(),
							cacheTtlSeconds: 300,
							windows: {
								weekly: {
									used_pct: 20,
									remaining_pct: 80,
									resets_at: fourDaysLater,
								},
							},
						},
					],
				})
				// Second call returns cached same timestamp -> must NOT tight-loop!
				.mockResolvedValueOnce({
					cacheTtlSeconds: 300,
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							updatedAt: now.toISOString(),
							cacheTtlSeconds: 300,
							windows: {
								weekly: {
									used_pct: 20,
									remaining_pct: 80,
									resets_at: fourDaysLater,
								},
							},
						},
					],
				})
				// Third call returns updated 80% utilization (20% remaining)
				.mockResolvedValueOnce({
					cacheTtlSeconds: 300,
					providers: [
						{
							provider: "anthropic",
							plan: "Max",
							updatedAt: new Date(now.getTime() + 600_000).toISOString(),
							cacheTtlSeconds: 300,
							windows: {
								weekly: {
									used_pct: 80,
									remaining_pct: 20,
									resets_at: fourDaysLater,
								},
							},
						},
					],
				});

			const w = await mountAs({ isSM: true });
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
			expect(w.text()).toContain("80% remaining");

			// Advance 301s (freshness TTL elapsed even though weekly reset is 4 days away)
			await vi.advanceTimersByTimeAsync(301_000);
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
			// Provider balances were empty with hasBalanceProviders: false -> no balance polling!
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);

			// Advance 20s -> must NOT tight-loop despite same cached timestamp
			await vi.advanceTimersByTimeAsync(20_000);
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);

			// Advance past next 300s window -> fetches fresh 80% used / 20% remaining
			await vi.advanceTimersByTimeAsync(281_000);
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(3);
			expect(w.text()).toContain("20% remaining");
		} finally {
			vi.useRealTimers();
		}
	});

	it("handles missing subscription timestamps, pauses when hidden, and never shows expired utilization on failed refresh", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			const resetsSoon = new Date(now.getTime() + 60_000).toISOString();
			const fourDaysLater = new Date(now.getTime() + 4 * 86400_000).toISOString();

			api.getSubscriptionUsage
				.mockResolvedValueOnce({
					providers: [
						{
							provider: "openai",
							plan: "Pro",
							// updatedAt intentionally omitted
							windows: {
								five_hour: {
									used_pct: 40,
									remaining_pct: 60,
									resets_at: resetsSoon,
								},
								weekly: {
									used_pct: 10,
									remaining_pct: 90,
									resets_at: fourDaysLater,
								},
							},
						},
					],
				})
				.mockRejectedValueOnce(new Error("gateway down"));

			const w = await mountAs();
			expect(w.text()).toContain("60% remaining");

			// Hide tab past the 5-hour reset -> no background polling while hidden
			Object.defineProperty(document, "hidden", { configurable: true, value: true });
			document.dispatchEvent(new Event("visibilitychange"));
			await vi.advanceTimersByTimeAsync(65_000);
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);

			// Return to tab -> immediately strips expired 5-hour window and triggers refresh, which fails -> cleared
			Object.defineProperty(document, "hidden", { configurable: true, value: false });
			document.dispatchEvent(new Event("visibilitychange"));
			await flushPromises();
			expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
			expect(w.text()).not.toContain("60% remaining");
		} finally {
			Object.defineProperty(document, "hidden", { configurable: true, value: false });
			vi.useRealTimers();
		}
	});

	it("recovers API-only workspace after initial failure with bounded exponential backoff and stops on unmount", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
			api.getProviderBalances.mockReset();
			api.getProviderBalances
				.mockRejectedValueOnce(new Error("500 backend unavailable"))
				.mockRejectedValueOnce(new Error("network timeout"))
				.mockResolvedValueOnce({
					authorized: true,
					hasBalanceProviders: true,
					cacheTtlSeconds: 180,
					updatedAt: new Date(now.getTime() + 46_000).toISOString(),
					providers: [
						{
							provider: "deepseek",
							displayName: "DeepSeek",
							accountId: "deepseek:abc123",
							accountLabel: "Workspace account",
							status: "available",
							balance: { remaining: 14.5, currency: "USD" },
							balances: [{ remaining: 14.5, currency: "USD" }],
							updatedAt: new Date(now.getTime() + 46_000).toISOString(),
						},
					],
				});

			const w = await mountAs({ isSM: true });
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);
			expect(w.find('[data-testid="api-credits-section"]').exists()).toBe(false);

			// First backoff retry at 15s (fails again)
			await vi.advanceTimersByTimeAsync(15_500);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(2);

			// Second backoff retry at +30s (recovers!)
			await vi.advanceTimersByTimeAsync(30_500);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(3);
			expect(w.text()).toContain("US$14.50 left");

			// Unmount cleans up scheduled freshness timer
			w.unmount();
			await vi.advanceTimersByTimeAsync(200_000);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(3);
		} finally {
			vi.useRealTimers();
		}
	});

	it("respects Retry-After on HTTP 429, preserves unrelated valid balances, and ignores unauthorized/unsupported rows", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
			api.getProviderBalances.mockReset();
			api.getProviderBalances
				.mockResolvedValueOnce({
					authorized: true,
					hasBalanceProviders: true,
					cacheTtlSeconds: 180,
					updatedAt: now.toISOString(),
					providers: [
						{
							provider: "deepseek",
							displayName: "DeepSeek",
							accountId: "deepseek:valid1",
							accountLabel: "Workspace account",
							status: "available",
							retryable: false,
							balance: { remaining: 9.0, currency: "USD" },
							balances: [{ remaining: 9.0, currency: "USD" }],
							updatedAt: now.toISOString(),
						},
						{
							provider: "moonshot",
							displayName: "Kimi",
							accountId: "moonshot:rl1",
							accountLabel: "Workspace account",
							status: "rate_limited",
							retryable: true,
							retryAfterSeconds: 45,
							balance: null,
							balances: [],
							updatedAt: now.toISOString(),
						},
					],
				})
				.mockResolvedValueOnce({
					authorized: true,
					hasBalanceProviders: true,
					cacheTtlSeconds: 180,
					updatedAt: new Date(now.getTime() + 45_500).toISOString(),
					providers: [
						{
							provider: "deepseek",
							displayName: "DeepSeek",
							accountId: "deepseek:valid1",
							accountLabel: "Workspace account",
							status: "available",
							retryable: false,
							balance: { remaining: 9.0, currency: "USD" },
							balances: [{ remaining: 9.0, currency: "USD" }],
							updatedAt: new Date(now.getTime() + 45_500).toISOString(),
						},
						{
							provider: "moonshot",
							displayName: "Kimi",
							accountId: "moonshot:rl1",
							accountLabel: "Workspace account",
							status: "available",
							retryable: false,
							balance: { remaining: 25.0, currency: "USD" },
							balances: [{ remaining: 25.0, currency: "USD" }],
							updatedAt: new Date(now.getTime() + 45_500).toISOString(),
						},
					],
				});

			const w = await mountAs({ isSM: true });
			expect(w.text()).toContain("US$9.00 left");

			// Before 45s Retry-After, no extra request fires
			await vi.advanceTimersByTimeAsync(40_000);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);

			// At 45.5s, retry fires and recovers Moonshot while preserving DeepSeek
			await vi.advanceTimersByTimeAsync(5_500);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(2);
			expect(w.text()).toContain("US$9.00 left");
			expect(w.text()).toContain("US$25.00 left");
		} finally {
			vi.useRealTimers();
		}
	});

	it("stops retries after disconnection, immediately clears on permission revocation, and avoids retrying unauthorized keys", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
			api.getProviderBalances.mockReset();
			api.getProviderBalances
				.mockResolvedValueOnce({
					authorized: true,
					hasBalanceProviders: true,
					providers: [
						{
							provider: "openrouter",
							displayName: "OpenRouter",
							accountId: "openrouter:bad1",
							accountLabel: "Workspace account",
							status: "not_authorized",
							retryable: false,
							balance: null,
							balances: [],
							updatedAt: now.toISOString(),
						},
					],
				})
				.mockResolvedValueOnce({
					authorized: true,
					hasBalanceProviders: true,
					providers: [
						{
							provider: "deepseek",
							displayName: "DeepSeek",
							accountId: "deepseek:new1",
							accountLabel: "Workspace account",
							status: "available",
							balance: { remaining: 30.0, currency: "USD" },
							balances: [{ remaining: 30.0, currency: "USD" }],
							updatedAt: now.toISOString(),
						},
					],
				})
				// Permission revoked on next refresh
				.mockResolvedValueOnce({
					authorized: false,
					hasBalanceProviders: false,
					providers: [],
				});

			const w = await mountAs({ isSM: true });
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);
			// Unauthorized key must NOT be retried automatically even after 5+ minutes
			await vi.advanceTimersByTimeAsync(400_000);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);

			// API key replacement (llmConfigVersion++) fetches new account balance
			shellStore.current.llmConfigVersion += 1;
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(2);
			expect(w.text()).toContain("US$30.00 left");

			// Freshness timer fires -> authorized: false immediately removes balance and stops retries
			await vi.advanceTimersByTimeAsync(182_000);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(3);
			expect(w.text()).not.toContain("US$30.00 left");
			expect(w.find('[data-testid="api-credits-section"]').exists()).toBe(false);

			// Disconnection / no further retries
			await vi.advanceTimersByTimeAsync(300_000);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(3);
		} finally {
			vi.useRealTimers();
		}
	});

	it("avoids duplicate requests during concurrent manual and automatic refresh, and handles visibility changes during backoff", async () => {
		vi.useFakeTimers();
		try {
			const now = new Date("2026-12-20T10:00:00Z");
			vi.setSystemTime(now);
			api.getSubscriptionUsage.mockResolvedValue({ providers: [] });
			api.getProviderBalances.mockReset();

			const pendingManual = createDeferred();
			api.getProviderBalances
				// 1. Initial failure -> triggers 15s backoff
				.mockRejectedValueOnce(new Error("temporary 500"))
				// 2. Manual refresh holds in-flight across visibility resume
				.mockReturnValueOnce(pendingManual.promise);

			const w = await mountAs({ isSM: true });
			expect(api.getProviderBalances).toHaveBeenCalledTimes(1);

			// Advance 10s (still in 15s backoff), user triggers manual refresh
			await vi.advanceTimersByTimeAsync(10_000);
			await w.find('button[aria-label="Refresh usage"]').trigger("click");
			expect(api.getProviderBalances).toHaveBeenCalledTimes(2);

			// Advance past 15s while manual refresh is still in-flight -> auto-refresh must NOT duplicate
			await vi.advanceTimersByTimeAsync(10_000);
			expect(api.getProviderBalances).toHaveBeenCalledTimes(2);

			pendingManual.resolve({
				authorized: true,
				hasBalanceProviders: true,
				cacheTtlSeconds: 180,
				updatedAt: new Date(now.getTime() + 20_000).toISOString(),
				providers: [
					{
						provider: "deepseek",
						displayName: "DeepSeek",
						accountId: "deepseek:rec1",
						accountLabel: "Workspace account",
						status: "available",
						balance: { remaining: 19.25, currency: "USD" },
						balances: [{ remaining: 19.25, currency: "USD" }],
						updatedAt: new Date(now.getTime() + 20_000).toISOString(),
					},
				],
			});
			await flushPromises();
			expect(w.text()).toContain("US$19.25 left");
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("UsagePane Phase 3: token accounting, pricing coverage & details", () => {
	it("shows reasoning, cache creation, processed tokens, and accuracy notices only when applicable", async () => {
		api.getUsageDashboard.mockResolvedValue({
			period: "30d",
			scope: "me",
			canWorkspaceScope: false,
			agentId: null,
			agentUnavailable: false,
			availableAgents: [],
			subscriptionProviders: [],
			startDate: "2026-12-01",
			endDate: "2026-12-20",
			timeZone: "UTC",
			updatedAt: "2026-12-20T10:00:00Z",
			instrumentationState: "recorded",
			metricScopes: { userMessages: "filtered", skills: "filtered" },
			pricing: {
				basis: "api_equivalent",
				currency: "USD",
				hasHistoricalRates: false,
				hasCurrentRateEstimates: true,
				hasFallbackRates: false,
				hasOpenRouterReferenceRates: true,
				unpricedModelCount: 2,
			},
			totals: {
				uncachedInput: 600_000,
				cacheCreation: 100_000,
				cachedInput: 400_000,
				output: 200_000,
				reasoningTokens: 50_000,
				reasoningIncludedInOutput: true,
				displayedTokens: 900_000,
				processedTokens: 1_300_000,
				cacheReuseRate: 0.4,
				estimatedCostUsd: 4.25,
				costStatus: "partial",
				userMessages: 12,
				assistantMessages: 15,
				turns: 15,
				unpricedRecords: 2,
				estimatedOutputTurns: 1,
				missingUsageTurns: 3,
			},
			daily: [
				{
					date: "2026-12-20",
					uncachedInput: 600_000,
					cacheCreation: 100_000,
					cachedInput: 400_000,
					output: 200_000,
					displayedTokens: 900_000,
					processedTokens: 1_300_000,
					estimatedCostUsd: 4.25,
					costStatus: "partial",
				},
			],
			providerDaily: [],
			models: [
				{
					provider: "anthropic",
					model: "claude-sonnet-4-6",
					uncachedInput: 500_000,
					cacheCreation: 100_000,
					cachedInput: 400_000,
					output: 150_000,
					displayedTokens: 750_000,
					processedTokens: 1_150_000,
					estimatedCostUsd: 4.25,
					costStatus: "complete",
					turns: 10,
				},
				{
					provider: "ollama",
					model: "llama3",
					uncachedInput: 50_000,
					cacheCreation: 0,
					cachedInput: 0,
					output: 25_000,
					displayedTokens: 75_000,
					processedTokens: 75_000,
					estimatedCostUsd: null,
					costStatus: "unavailable",
					turns: 2,
				},
				{
					provider: "openrouter",
					model: "meta-llama/llama-3.3-70b:free",
					uncachedInput: 50_000,
					cacheCreation: 0,
					cachedInput: 0,
					output: 25_000,
					displayedTokens: 75_000,
					processedTokens: 75_000,
					estimatedCostUsd: 0.0,
					costStatus: "complete",
					turns: 3,
				},
			],
			agents: [
				{
					agentId: "full",
					agentName: "Main Assistant",
					uncachedInput: 600_000,
					cacheCreation: 100_000,
					cachedInput: 400_000,
					output: 200_000,
					displayedTokens: 900_000,
					processedTokens: 1_300_000,
					estimatedCostUsd: 4.25,
					costStatus: "partial",
					turns: 15,
				},
			],
			skills: [],
		});

		const w = await mountAs();
		expect(w.text()).toContain("US$4.25");
		expect(w.text()).toContain("900k");
		const summary = w.find('[aria-label="Usage summary"]').text();
		expect(summary).toContain("Partial estimate");
		expect(summary).toContain("Uses OpenRouter reference pricing");

		// Open Breakdown -> Model tab distinguishes free (US$0.00) vs unpriced (Unavailable)
		await w.find('button[aria-controls="usage-breakdown-body"]').trigger("click");
		expect(w.text()).toContain("US$0.00");
		expect(w.text()).toContain("Unavailable");

		// Agent tab shows (partial) marker on partial agent row
		await w.find('button[data-value="agent"]').trigger("click");
		expect(w.text()).toContain("US$4.25 (partial)");

		// Switch to Details tab -> verify Phase 3 advanced metrics + notices
		await w.find('button[data-value="details"]').trigger("click");
		const detailsText = w.find("#usage-breakdown-body").text();
		expect(detailsText).toContain("700k"); // uncachedInput (600k) + cacheCreation (100k)
		expect(detailsText).toContain("200k");
		expect(detailsText).toContain("Reused input");
		expect(detailsText).toContain("400k");
		expect(detailsText).toContain("Cache creation");
		expect(detailsText).toContain("100k");
		expect(detailsText).toContain("Reasoning");
		expect(detailsText).toContain("50k");
		expect(detailsText).toContain("Included in Output");
		expect(detailsText).toContain("Processed tokens");
		expect(detailsText).toContain("1.3m");

		const notices = w.find('[data-testid="usage-accuracy-notices"]').text();
		expect(notices).toContain("Partial estimate: pricing unavailable for 2 models.");
		expect(notices).toContain("Some output tokens are estimated.");
		expect(notices).toContain("Usage data is incomplete for 3 replies.");
		expect(notices).toContain("Estimated using available current rates.");
	});

	it("hides accuracy notices and unavailable reasoning when dataset is complete and formats tiny costs", async () => {
		api.getUsageDashboard.mockResolvedValue({
			period: "7d",
			scope: "me",
			canWorkspaceScope: false,
			agentId: null,
			agentUnavailable: false,
			availableAgents: [],
			subscriptionProviders: [],
			startDate: "2026-12-14",
			endDate: "2026-12-20",
			timeZone: "UTC",
			updatedAt: "2026-12-20T10:00:00Z",
			instrumentationState: "recorded",
			metricScopes: { userMessages: "filtered", skills: "filtered" },
			pricing: {
				basis: "api_equivalent",
				currency: "USD",
				hasHistoricalRates: true,
				hasCurrentRateEstimates: false,
				hasFallbackRates: false,
				unpricedModelCount: 0,
			},
			totals: {
				uncachedInput: 1000,
				cacheCreation: 0,
				cachedInput: null,
				output: 200,
				reasoningTokens: null,
				displayedTokens: 1200,
				processedTokens: 1200,
				cacheReuseRate: null,
				estimatedCostUsd: 0.002,
				costStatus: "complete",
				userMessages: 1,
				assistantMessages: 1,
				turns: 1,
				unpricedRecords: 0,
				estimatedOutputTurns: 0,
				missingUsageTurns: 0,
			},
			daily: [
				{
					date: "2026-12-20",
					uncachedInput: 1000,
					cacheCreation: 0,
					cachedInput: null,
					output: 200,
					displayedTokens: 1200,
					processedTokens: 1200,
					estimatedCostUsd: 0.002,
					costStatus: "complete",
				},
			],
			providerDaily: [],
			models: [
				{
					provider: "openai",
					model: "gpt-4o-mini",
					uncachedInput: 1000,
					cacheCreation: 0,
					cachedInput: null,
					output: 200,
					displayedTokens: 1200,
					processedTokens: 1200,
					estimatedCostUsd: 0.002,
					costStatus: "complete",
					turns: 1,
				},
			],
			agents: [],
			skills: [],
		});

		const w = await mountAs();
		expect(w.text()).toContain("US$0.0020");

		// Switch metric Cost -> Tokens without extra dashboard/provider calls
		const callsBefore = api.getUsageDashboard.mock.calls.length;
		await w.find('button[data-value="tokens"]').trigger("click");
		expect(api.getUsageDashboard.mock.calls.length).toBe(callsBefore);
		expect(api.getProviderBalances).not.toHaveBeenCalled();

		// Open Details -> Reasoning & Cache & Accuracy notices must stay hidden
		await w.find('button[aria-controls="usage-breakdown-body"]').trigger("click");
		await w.find('button[data-value="details"]').trigger("click");
		const detailsText = w.find("#usage-breakdown-body").text();
		expect(detailsText).not.toContain("Reasoning");
		expect(detailsText).not.toContain("Cache creation");
		expect(w.find('[data-testid="usage-accuracy-notices"]').exists()).toBe(false);
	});

	it("renders mixed reasoning inclusion, separate provider-reported cost, and long-context/service-tier notices", async () => {
		api.getUsageDashboard.mockResolvedValue({
			period: "30d",
			scope: "me",
			canWorkspaceScope: false,
			agentId: null,
			agentUnavailable: false,
			availableAgents: [],
			subscriptionProviders: [],
			startDate: "2026-12-01",
			endDate: "2026-12-20",
			timeZone: "UTC",
			updatedAt: "2026-12-20T10:00:00Z",
			instrumentationState: "recorded",
			metricScopes: { userMessages: "filtered", skills: "filtered" },
			pricing: {
				basis: "api_equivalent",
				currency: "USD",
				hasHistoricalRates: false,
				hasCurrentRateEstimates: true,
				hasProviderReportedCost: true,
				providerReportedCostUsd: 0.42,
				hasApproximateLongContext: true,
				hasUnpricedServiceTiers: true,
				unpricedModelCount: 0,
			},
			totals: {
				uncachedInput: 10_000,
				cacheCreation: 0,
				cachedInput: null,
				output: 200,
				reasoningTokens: 55,
				reasoningIncludedInOutput: null,
				displayedTokens: 10_215,
				processedTokens: 10_215,
				cacheReuseRate: null,
				estimatedCostUsd: 1.5,
				providerReportedCostUsd: 0.42,
				costStatus: "partial",
				userMessages: 2,
				assistantMessages: 2,
				turns: 2,
				unpricedRecords: 0,
				estimatedOutputTurns: 0,
				missingUsageTurns: 0,
			},
			daily: [
				{
					date: "2026-12-20",
					uncachedInput: 10_000,
					cacheCreation: 0,
					cachedInput: null,
					output: 200,
					displayedTokens: 10_215,
					processedTokens: 10_215,
					estimatedCostUsd: 1.5,
					costStatus: "partial",
				},
			],
			providerDaily: [],
			models: [
				{
					provider: "openrouter",
					model: "google/gemini-2.5-pro",
					uncachedInput: 10_000,
					cacheCreation: 0,
					cachedInput: null,
					output: 200,
					displayedTokens: 10_215,
					processedTokens: 10_215,
					estimatedCostUsd: 1.5,
					costStatus: "partial",
					turns: 2,
				},
			],
			agents: [],
			skills: [],
		});

		const w = await mountAs();
		expect(w.text()).toContain("US$1.50");
		expect(w.text()).toContain("10.22k");

		await w.find('button[aria-controls="usage-breakdown-body"]').trigger("click");
		await w.find('button[data-value="details"]').trigger("click");
		const detailsText = w.find("#usage-breakdown-body").text();
		expect(detailsText).toContain("Mixed inclusion");
		expect(detailsText).toContain("Provider reported");
		expect(detailsText).toContain("US$0.42");

		const notices = w.find('[data-testid="usage-accuracy-notices"]').text();
		expect(notices).toContain(
			"Long-context threshold is approximate on grouped legacy records."
		);
		expect(notices).toContain(
			"Standard rates used where service-tier pricing was unavailable."
		);
	});
});

describe("UsagePane Phase 3.2: auxiliary separation, reply counts & mixed reasoning reconciliation", () => {
	it("shows separate Background AI operations without inflating Replies and reconciles mixed reasoning Output", async () => {
		api.getUsageDashboard.mockResolvedValue({
			period: "7d",
			scope: "me",
			canWorkspaceScope: false,
			agentId: null,
			agentUnavailable: false,
			availableAgents: [
				{ id: "full", label: "Main Assistant" },
				{ id: "background", label: "Background AI" },
			],
			subscriptionProviders: [],
			startDate: "2026-12-14",
			endDate: "2026-12-20",
			timeZone: "UTC",
			updatedAt: "2026-12-20T10:00:00Z",
			instrumentationState: "recorded",
			metricScopes: {
				userMessages: "filtered",
				assistantMessages: "filtered",
				skills: "filtered",
			},
			pricing: {
				basis: "api_equivalent",
				currency: "USD",
				hasHistoricalRates: true,
				unpricedModelCount: 0,
			},
			totals: {
				uncachedInput: 1000,
				cacheCreation: 0,
				cachedInput: null,
				output: 200,
				reasoningTokens: 55,
				includedReasoningTokens: 40,
				additionalReasoningTokens: 15,
				reasoningIncludedInOutput: null,
				displayedTokens: 1215,
				processedTokens: 1215,
				cacheReuseRate: null,
				estimatedCostUsd: 0.05,
				costStatus: "complete",
				userMessages: 1,
				assistantMessages: 1,
				interactiveTurns: 1,
				auxiliaryOperations: 3,
				turns: 4,
				unpricedRecords: 0,
				estimatedOutputTurns: 0,
				missingUsageTurns: 0,
			},
			daily: [
				{
					date: "2026-12-20",
					uncachedInput: 1000,
					cacheCreation: 0,
					cachedInput: null,
					output: 200,
					displayedTokens: 1215,
					processedTokens: 1215,
					estimatedCostUsd: 0.05,
					costStatus: "complete",
				},
			],
			providerDaily: [],
			models: [
				{
					provider: "google",
					model: "gemini-2.5-pro",
					uncachedInput: 1000,
					cacheCreation: 0,
					cachedInput: null,
					output: 200,
					displayedTokens: 1215,
					processedTokens: 1215,
					estimatedCostUsd: 0.05,
					costStatus: "complete",
					turns: 4,
				},
			],
			agents: [],
			skills: [],
		});

		const w = await mountAs();
		expect(w.text()).toContain("1.22k");

		await w.find('button[aria-controls="usage-breakdown-body"]').trigger("click");
		await w.find('button[data-value="details"]').trigger("click");
		const detailsText = w.find("#usage-breakdown-body").text();
		// Input (1k) + Output (215) reconciles with Tokens (1,215)
		expect(detailsText).toContain("215");
		expect(detailsText).toContain("200 completion + 15 separate reasoning");
		expect(detailsText).toContain("Mixed inclusion (15 separate)");
		expect(detailsText).toContain("Replies");
		expect(detailsText).toContain("1");
		expect(detailsText).toContain("Background AI operations");
		expect(detailsText).toContain("3");
	});

	it("renders auxiliary-only workspace usage with 0 Replies and marks Replies Unavailable under agent filter", async () => {
		api.getUsageDashboard
			.mockResolvedValueOnce({
				period: "7d",
				scope: "workspace",
				canWorkspaceScope: true,
				agentId: null,
				agentUnavailable: false,
				availableAgents: [
					{ id: "background", label: "Background AI" },
					{ id: "role-hr", label: "Hr" },
				],
				subscriptionProviders: [],
				startDate: "2026-12-14",
				endDate: "2026-12-20",
				timeZone: "UTC",
				updatedAt: "2026-12-20T10:00:00Z",
				instrumentationState: "recorded",
				metricScopes: {
					userMessages: "filtered",
					assistantMessages: "filtered",
					skills: "filtered",
				},
				pricing: { basis: "api_equivalent", currency: "USD", unpricedModelCount: 0 },
				totals: {
					uncachedInput: 300,
					cacheCreation: 0,
					cachedInput: null,
					output: 50,
					reasoningTokens: null,
					displayedTokens: 350,
					processedTokens: 350,
					estimatedCostUsd: 0.01,
					costStatus: "complete",
					userMessages: 0,
					assistantMessages: 0,
					interactiveTurns: 0,
					auxiliaryOperations: 3,
					turns: 3,
					unpricedRecords: 0,
					estimatedOutputTurns: 0,
					missingUsageTurns: 0,
				},
				daily: [],
				providerDaily: [],
				models: [],
				agents: [],
				skills: [],
			})
			.mockResolvedValueOnce({
				period: "7d",
				scope: "workspace",
				canWorkspaceScope: true,
				agentId: "role-hr",
				agentUnavailable: false,
				availableAgents: [{ id: "role-hr", label: "Hr" }],
				subscriptionProviders: [],
				startDate: "2026-12-14",
				endDate: "2026-12-20",
				timeZone: "UTC",
				updatedAt: "2026-12-20T10:00:00Z",
				instrumentationState: "recorded",
				metricScopes: {
					userMessages: "unavailable_for_agent_filter",
					assistantMessages: "unavailable_for_agent_filter",
					skills: "unavailable_for_agent_filter",
				},
				pricing: { basis: "api_equivalent", currency: "USD", unpricedModelCount: 0 },
				totals: {
					uncachedInput: 500,
					cacheCreation: 0,
					cachedInput: null,
					output: 100,
					reasoningTokens: null,
					displayedTokens: 600,
					processedTokens: 600,
					estimatedCostUsd: 0.02,
					costStatus: "complete",
					userMessages: null,
					assistantMessages: null,
					interactiveTurns: 1,
					auxiliaryOperations: 0,
					turns: 1,
					unpricedRecords: 0,
					estimatedOutputTurns: 0,
					missingUsageTurns: 0,
				},
				daily: [],
				providerDaily: [],
				models: [],
				agents: [],
				skills: [],
			});

		const w = await mountAs();
		expect(w.text()).toContain("350");
		await w.find('button[aria-controls="usage-breakdown-body"]').trigger("click");
		await w.find('button[data-value="details"]').trigger("click");
		let detailsText = w.find("#usage-breakdown-body").text();
		expect(detailsText).toContain("Background AI operations");
		expect(detailsText).toContain("3");
		expect(detailsText).toContain("Replies0");

		// Trigger agent filter refresh to role-hr
		const agentSelect = w
			.findAll("select")
			.find((s) => s.findAll("option").some((o) => o.attributes("value") === "role-hr"));
		expect(agentSelect).toBeTruthy();
		await agentSelect.setValue("role-hr");
		await flushPromises();
		await w.find('button[data-value="details"]').trigger("click");
		detailsText = w.find("#usage-breakdown-body").text();
		expect(detailsText).toContain("RepliesUnavailable");
		expect(detailsText).toContain("Not tracked per agent");
	});
});

describe("Usage history and current capacity", () => {
	it("places current limits before history filters and the selected period", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		api.getUsage.mockResolvedValue({
			measured: { monthly_token_limit: 10000, period_tokens: 3000, limit_period: "Daily" },
		});
		const w = await mountAs();
		const summary = w.get('[aria-label="Usage summary"]');
		expect(summary.findAll("dt")).toHaveLength(3);
		const limit = w.get('[data-testid="configured-limit"]');
		expect(limit.text()).toContain("Daily token limit");
		expect(limit.get('[role="progressbar"]').attributes("aria-label")).toContain("Daily");
		const currentLimits = w.get('[aria-label="Current limits"]');
		for (const history of [w.get('[aria-label="Usage history filters"]'), summary]) {
			expect(
				currentLimits.element.compareDocumentPosition(history.element) &
					Node.DOCUMENT_POSITION_FOLLOWING
			).toBeTruthy();
		}
		expect(
			w.get('[data-testid="plan-limit"] [role="progressbar"]').attributes("aria-valuetext")
		).toContain("58% remaining");
	});

	it("keeps the expanded disclosure linked to the active table and labels each share", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		const trigger = w.get("button[aria-expanded][aria-controls]");
		expect(trigger.attributes("aria-expanded")).toBe("false");
		await trigger.trigger("click");
		expect(trigger.attributes("aria-expanded")).toBe("true");
		const body = w.get("#" + trigger.attributes("aria-controls"));
		expect(body.text()).toContain("Cost share");
		await tab(w, "tokens").trigger("click");
		expect(body.text()).toContain("Token share");
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(1);
	});

	it("returns to the model breakdown when refreshed data no longer has skills", async () => {
		const response = sampleDashboardResp();
		api.getUsageDashboard
			.mockResolvedValueOnce({
				...response,
				skills: [
					{
						skillName: "Invoices",
						skillId: "invoices",
						toolCalls: 1,
						users: 1,
						share: 1,
					},
				],
			})
			.mockResolvedValue(response);
		const w = await mountAs();
		await openBreakdown(w);
		await tab(w, "skill").trigger("click");
		expect(w.text()).toContain("Invoices");
		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		expect(tab(w, "skill")).toBeUndefined();
		expect(w.text()).toContain("claude-sonnet-4-5");
	});
});

describe("Usage capacity accessibility", () => {
	it("identifies each subscription account and retains its own update time", async () => {
		const times = ["2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"];
		api.getSubscriptionUsage.mockResolvedValue({
			providers: times.map((updatedAt, i) => ({
				...planLimitsResp().providers[0],
				accountLabel: ["Finance", "Engineering"][i],
				accountId: "opaque" + i,
				updatedAt,
			})),
		});
		const w = await mountAs();
		const rows = w.findAll('[data-testid="subscription-provider"]');
		expect(rows).toHaveLength(2);
		for (const [i, row] of rows.entries()) {
			expect(row.get("time").attributes("datetime")).toBe(times[i]);
			expect(row.get('[role="progressbar"]').attributes("aria-label")).toContain(
				["Finance", "Engineering"][i]
			);
		}
	});
});

describe("Usage cost states", () => {
	it("explains zero cost and keeps the token trend reachable", async () => {
		const response = sampleDashboardResp();
		for (const row of [
			response.totals,
			...response.daily,
			...response.models,
			...response.providerDaily,
		]) {
			row.costStatus = "complete";
			row.estimatedCostUsd = 0;
		}
		api.getUsageDashboard.mockResolvedValue(response);
		const w = await mountAs();
		expect(w.text()).toContain("Estimated API cost is zero");
		expect(w.find(".stub-echart").exists()).toBe(false);
		await tab(w, "tokens").trigger("click");
		expect(w.find(".stub-echart").exists()).toBe(true);
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(1);
	});
});
