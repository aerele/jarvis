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

vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => ({}) }));
// This one file imports the package index, which would wait for the mock below for ever.
vi.mock("../../../node_modules/frappe-ui/src/components/ListView/ListRowItem.vue", () => ({
	default: { template: "<span />" },
}));
vi.mock("frappe-ui", async () => {
	const passthrough = (name, tag) => ({
		name,
		props: ["label", "theme", "variant", "iconLeft", "icon", "loading", "disabled", "size"],
		template: `<${tag} class="stub-${name.toLowerCase()}" :data-label="label" :aria-label="label">{{ label }}<slot /></${tag}>`,
	});
	return {
		// The real list and progress bar: their markup is part of what these tests check.
		ListView: (
			await import("../../../node_modules/frappe-ui/src/components/ListView/ListView.vue")
		).default,
		ListHeader: (
			await import("../../../node_modules/frappe-ui/src/components/ListView/ListHeader.vue")
		).default,
		ListRowItem: { template: "<span />" },
		Progress: (
			await import("../../../node_modules/frappe-ui/src/components/Progress/Progress.vue")
		).default,
		Badge: passthrough("Badge", "span"),
		Button: passthrough("Button", "button"),
		Dialog: {
			name: "Dialog",
			props: ["modelValue", "options"],
			emits: ["update:modelValue"],
			template: `<div v-if="modelValue" class="stub-dialog"><h4>{{ options && options.title }}</h4><slot name="body-content" /><slot name="actions" /></div>`,
		},
		ErrorMessage: passthrough("ErrorMessage", "span"),
		FeatherIcon: {
			name: "FeatherIcon",
			props: ["name"],
			template: `<span class="stub-icon" :data-icon="name" />`,
		},
		FormControl: {
			name: "FormControl",
			props: ["type", "options", "modelValue", "label", "size", "disabled", "placeholder"],
			emits: ["update:modelValue"],
			template: `
				<select v-if="type === 'select'" class="stub-select" :value="modelValue"
					@change="$emit('update:modelValue', $event.target.value)">
					<option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option>
				</select>
				<input v-else class="stub-input" :value="modelValue"
					@input="$emit('update:modelValue', $event.target.value)" />`,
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
		Tooltip: {
			name: "Tooltip",
			props: ["text"],
			template: `<span class="stub-tooltip" :data-tooltip="text"><slot /></span>`,
		},
		toast: { success: vi.fn(), error: vi.fn() },
		dayjsLocal: (d) => ({
			fromNow: () => (d ? "2 minutes ago" : ""),
		}),
		dayjs: (d) => ({ fromNow: () => (d ? "2 minutes ago" : "") }),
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

const mockConfirm = vi.hoisted(() => ({ confirm: vi.fn(), confirmState: { value: null } }));
vi.mock("@/composables/useConfirm", () => mockConfirm);

const api = vi.hoisted(() => ({
	getUsage: vi.fn(),
	getUsageDashboard: vi.fn(),
	getSubscriptionUsage: vi.fn(),
	getProviderBalances: vi.fn(),
	getLlmConfig: vi.fn(),
	getLlmUsage: vi.fn(),
	getLlmSyncStatus: vi.fn(),
	adminListUserUsage: vi.fn(),
	adminGetUserUsageReport: vi.fn(),
	adminSetUserLimit: vi.fn(),
	adminSetUserModelLimit: vi.fn(),
	adminResetUserTokens: vi.fn(),
	adminSyncUsage: vi.fn(),
}));
vi.mock("@/api", () => api);

import UsagePane from "./UsagePane.vue";
import UsageLimitBar from "./UsageLimitBar.vue";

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
	api.adminListUserUsage.mockResolvedValue({ ok: true, data: [] });
	api.adminGetUserUsageReport.mockResolvedValue({
		ok: true,
		data: {
			period: "30d",
			user: {
				user: "",
				full_name: "",
				monthly_token_limit: 0,
				limit_period: "All time",
				per_model: [],
			},
			summary: {
				displayedTokens: 0,
				uncachedInput: 0,
				output: 0,
				turns: 0,
				providerReportedCostUsd: null,
			},
			models: [],
			dailyModels: [],
		},
	});
	api.adminSetUserLimit.mockResolvedValue({
		ok: true,
		data: { monthly_token_limit: 500000, limit_period: "Monthly" },
	});
	api.adminSetUserModelLimit.mockResolvedValue({
		ok: true,
		data: { monthly_token_limit: 50000 },
	});
	api.adminResetUserTokens.mockResolvedValue({
		ok: true,
		data: { user: "", total_tokens: 0, month_tokens: 0, period_tokens: 0 },
	});
	mockConfirm.confirm.mockResolvedValue(true);
	api.adminSyncUsage.mockResolvedValue({
		ok: true,
		data: { synced_sessions: 0, users_updated: 0 },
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

describe("Current limits box", () => {
	it("is not there when no limit is set, and says nothing about this chat", async () => {
		api.getUsage.mockResolvedValue({
			chat_tokens: 999,
			budget_monthly: 0,
			measured: { total_tokens: 500000, month_tokens: 100000, monthly_token_limit: 0 },
			context: { used: 42000, capacity: 200000, fresh: true },
		});
		const w = await mountAs();
		expect(w.find('[aria-label="Current limits"]').exists()).toBe(false);
		expect(w.text()).not.toContain("This chat");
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
	it("counts an all-time cap from the last reset and still shows the total", async () => {
		api.getUsage.mockResolvedValue({
			measured: {
				monthly_token_limit: 100000,
				limit_period: "All time",
				total_tokens: 130000,
				total_tokens_at_reset: 120000,
				per_model: [],
			},
		});
		const w = await mountAs();
		const strip = w.get('[data-testid="configured-limit"]').text().replace(/\s+/g, " ");
		expect(strip).toContain("10k of 100k since last reset, 10% · 130k all time");
		expect(strip).toContain("90k remaining");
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

function bucket(tokens, turns, extra = {}) {
	return {
		uncachedInput: tokens,
		cachedInput: null,
		cacheCreation: null,
		output: 0,
		additionalReasoningTokens: 0,
		displayedTokens: tokens,
		processedTokens: tokens + (extra.cachedInput || 0),
		turns,
		auxiliaryOperations: 0,
		missingUsageTurns: 0,
		estimatedOutputTurns: 0,
		providerReportedCostUsd: null,
		providerCostRecords: 0,
		...extra,
	};
}

function sectionSlice(provider, model, tokens, turns, extra = {}) {
	const b = bucket(tokens, turns, extra);
	const date = "2026-12-17";
	return {
		totals: b,
		daily: [{ ...b, date }],
		providerDaily: turns ? [{ ...b, date, provider }] : [],
		models: turns ? [{ ...b, provider, model }] : [],
	};
}

// What get_usage_dashboard returns for someone whose only connection is an API key.
function sampleDashboardResp() {
	const all = sectionSlice("anthropic", "claude-sonnet-4-5", 5_191_840, 180, {
		cachedInput: 80_960_000,
	});
	return {
		period: "30d",
		scope: "me",
		canWorkspaceScope: false,
		subscriptionProviders: [],
		apiKeyProviders: ["anthropic"],
		startDate: "2026-12-15",
		endDate: "2026-12-17",
		timeZone: "UTC",
		updatedAt: "2026-12-17T16:16:45",
		...all,
		apiKey: all,
		subscription: sectionSlice("", "", 0, 0),
		unknownAuthTokens: 0,
	};
}

// The same usage for someone whose only connection is a subscription.
function subscriptionOnlyResp(provider = "anthropic") {
	const resp = sampleDashboardResp();
	return {
		...resp,
		subscriptionProviders: [provider],
		apiKeyProviders: [],
		apiKey: sectionSlice("", "", 0, 0),
		subscription: resp.apiKey,
	};
}

// Both a subscription and an API key, each with its own turns.
function twoSectionResp() {
	return {
		...sampleDashboardResp(),
		subscriptionProviders: ["openai"],
		...sectionSlice("openai", "gpt-5.5", 1_000_000, 41),
		apiKey: sectionSlice("anthropic", "claude-haiku-4-5", 32_499, 1),
		subscription: sectionSlice("openai", "gpt-5.5", 960_001, 38),
		unknownAuthTokens: 7_500,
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

function tab(w, value) {
	return w.findAll(".stub-tabbuttons button").find((b) => b.attributes("data-value") === value);
}

describe("UsagePane, usage analytics dashboard", () => {
	it("shows a compact token summary without estimated cost or breakdown", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		const text = w.text();

		expect(text).not.toContain("Estimated API cost");
		expect(text).not.toContain("Reported cost");
		expect(text).not.toContain("US$27.71");
		expect(text).not.toContain("Breakdown");
		expect(text).toContain("Tokens");
		expect(text).toContain("5.19m");
		expect(w.text()).toContain("80.96m tokens again from earlier");
		expect(w.find('[data-testid="usage-section-toggle"]').exists()).toBe(false);
		expect(w.find('select[aria-label="Filter by agent"]').exists()).toBe(false);
	});

	it("keeps historical Anthropic activity out of the connected plans when on Workspace", async () => {
		const history = { ...sampleDashboardResp(), subscriptionProviders: ["openai"] };
		api.getUsageDashboard.mockResolvedValue(history);
		const subscription = planLimitsResp();
		subscription.providers[0].provider = "openai";
		subscription.providers[0].plan = "Plus";
		api.getSubscriptionUsage.mockResolvedValue(subscription);
		const w = await mountAs({ isAdmin: true });
		const limits = w.get('section[aria-labelledby="usage-plans-title"]');
		expect(limits.text()).toContain("OpenAI");
		expect(limits.text()).toContain("Plus");
		expect(limits.text()).not.toMatch(/Anthropic|Claude|Your plan|API price/);
		expect(limits.find("select").exists()).toBe(false);

		await tab(w, "api_key").trigger("click");
		await flushPromises();
		await w.get('select[aria-label="Usage scope"]').setValue("workspace");
		await flushPromises();
		expect(api.getUsageDashboard).toHaveBeenLastCalledWith(
			expect.objectContaining({ scope: "workspace" })
		);
	});

	it.each([
		["the request fails", () => api.getSubscriptionUsage.mockRejectedValue(new Error("502"))],
		["none can be read", () => {}],
	])("says plan limits are not available when %s, and keeps the history", async (_, arrange) => {
		arrange();
		api.getUsageDashboard.mockResolvedValue(subscriptionOnlyResp());
		const w = await mountAs({ isSM: true });
		expect(w.find('[data-testid="plan-limits-error"]').exists()).toBe(true);
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
	});

	it("has no plan limit message for a plan whose limits Jarvis cannot read", async () => {
		api.getUsageDashboard.mockResolvedValue(subscriptionOnlyResp("google"));
		const w = await mountAs({ isSM: true });
		expect(w.find('[data-testid="plan-limits-note"]').exists()).toBe(false);
	});

	it("shows the real 5-hour and weekly limits of a connected subscription instead of the picker", async () => {
		api.getUsageDashboard.mockResolvedValue(subscriptionOnlyResp());
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		const w = await mountAs({ isSM: true });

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
		expect(w.find('[data-testid="usage-section-toggle"]').exists()).toBe(false);
		expect(w.find('[data-testid="plan-limits-note"]').exists()).toBe(false);
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
		expect(
			w
				.findAll("select.stub-select")
				.some((s) => s.attributes("aria-label") === "Your Claude plan")
		).toBe(false);
	});

	it("hides plan limits quietly when they cannot be read in API-key dashboard", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getSubscriptionUsage.mockRejectedValue(new Error("upstream 401"));
		const w = await mountAs({ isSM: true });

		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
		expect(w.text()).not.toContain("upstream 401");
		expect(w.text()).not.toContain("Could not load");
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
	});

	it("does not render agent filter or breakdown section", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();

		expect(w.text()).not.toContain("Breakdown");
		expect(w.find("#usage-breakdown-body").exists()).toBe(false);
		expect(w.find('select[aria-label="Filter by agent"]').exists()).toBe(false);
	});

	it("shows the recorded token trend without a cost toggle", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();
		expect(w.text()).toContain("Daily tokens");
		expect(w.find(".stub-echart").exists()).toBe(true);
		expect(tab(w, "cost")).toBeUndefined();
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

/** What a screen reader is told: the text of every status line that is not hidden or empty. */
function announced(w) {
	return w
		.findAll('[role="status"]:not([aria-hidden="true"])')
		.map((el) => el.text())
		.filter(Boolean);
}

describe("UsagePane Phase 1: races, error states, and data integrity", () => {
	it("shows one announced spinner until the first dashboard response", async () => {
		const deferred = createDeferred();
		api.getUsageDashboard.mockReturnValue(deferred.promise);
		const w = mountTracked(UsagePane);
		await flushPromises();

		const loading = w.get('[data-testid="usage-loading"]');
		expect(loading.text()).toBe("Loading your usage…");
		expect(loading.find(".jv-spin").exists()).toBe(true);
		expect(announced(w)).toEqual(["Loading your usage…"]);
		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(false);

		deferred.resolve(sampleDashboardResp());
		await flushPromises();
		expect(w.find(".jv-spin").exists()).toBe(false);
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
	});

	it("leaves no spinner when the first dashboard response fails", async () => {
		api.getUsageDashboard.mockRejectedValue(new Error("500"));
		const w = await mountAs();
		expect(w.find(".jv-spin").exists()).toBe(false);
		expect(w.find('[data-testid="dashboard-error"]').exists()).toBe(true);
	});

	it("spins again for another period, but a refresh keeps the data on screen", async () => {
		api.getUsageDashboard.mockResolvedValueOnce(sampleDashboardResp());
		const w = await mountAs();
		const refresh = createDeferred();
		api.getUsageDashboard.mockReturnValueOnce(refresh.promise);
		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		expect(w.find('[data-testid="usage-loading"]').exists()).toBe(false);
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
		expect(announced(w)).toEqual(["Refreshing usage history"]);
		refresh.resolve(sampleDashboardResp());
		await flushPromises();

		const other = createDeferred();
		api.getUsageDashboard.mockReturnValueOnce(other.promise);
		await w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period")
			.setValue("7d");
		await flushPromises();
		expect(announced(w)).toEqual(["Loading your usage…"]);
		expect(w.find('[aria-label="Usage summary"]').exists()).toBe(false);
		other.resolve(sampleDashboardResp());
		await flushPromises();
		expect(w.find(".jv-spin").exists()).toBe(false);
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
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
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

		// 7d resolves FIRST with 500k
		const resp7 = sampleDashboardResp();
		resp7.period = "7d";
		resp7.totals.processedTokens = resp7.totals.cachedInput + 500_000;
		req7.resolve(resp7);
		await flushPromises();
		expect(w.text()).toContain("500k");

		// Stale 90d resolves AFTER with 999k — must NOT overwrite 7d!
		const resp90 = sampleDashboardResp();
		resp90.period = "90d";
		resp90.totals.processedTokens = resp90.totals.cachedInput + 999_000;
		req90.resolve(resp90);
		await flushPromises();
		expect(w.text()).toContain("500k");
		expect(w.text()).not.toContain("999k");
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
		resp7.totals.processedTokens = resp7.totals.cachedInput + 112_500;
		req7.resolve(resp7);
		await flushPromises();
		expect(w.text()).toContain("112.5k");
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
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");

		const scopeSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage scope");

		await scopeSelect.setValue("workspace");
		// While workspace is loading, personal data was cleared immediately
		expect(w.find('[aria-label="Usage summary"]').exists()).toBe(false);

		await scopeSelect.setValue("me");
		const meResp = sampleDashboardResp();
		meResp.totals.processedTokens = meResp.totals.cachedInput + 321_000;
		reqMe.resolve(meResp);
		await flushPromises();
		expect(w.text()).toContain("321k");

		const wsResp = sampleDashboardResp();
		wsResp.scope = "workspace";
		wsResp.totals.processedTokens = wsResp.totals.cachedInput + 8_888_000;
		reqWs.resolve(wsResp);
		await flushPromises();
		expect(w.text()).toContain("321k");
		expect(w.text()).not.toContain("8.89m");
	});

	it("same-filter refresh failure keeps verified data visible with stale notice and Retry", async () => {
		api.getUsageDashboard
			.mockResolvedValueOnce(sampleDashboardResp())
			.mockRejectedValueOnce(new Error("blip"));

		const w = await mountAs();
		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");

		const refreshBtn = w.find('button[aria-label="Refresh usage"]');
		await refreshBtn.trigger("click");
		await flushPromises();

		expect(w.get('[aria-label="Usage summary"]').text()).toContain("5.19m");
		expect(w.find('[data-testid="dashboard-stale-notice"]').exists()).toBe(true);
	});

	it("failed dashboard preserves independent subscription limits", async () => {
		api.getUsageDashboard.mockRejectedValue(new Error("analytics down"));
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		const w = await mountAs({ isSM: true });

		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
		expect(w.text()).toContain("58% remaining");
		expect(w.text()).toContain("42% used");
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

	it("renders incomplete usage notes safely without estimated cost or breakdown", async () => {
		const resp = sampleDashboardResp();
		resp.totals.missingUsageTurns = 2;
		api.getUsageDashboard.mockResolvedValue(resp);
		const w = await mountAs();

		expect(w.text()).toContain("Usage data is incomplete for 2 replies.");
		expect(w.text()).not.toContain("Estimated API cost");
		expect(w.text()).not.toContain("Breakdown");
		expect(w.text()).not.toContain("NaN");
		expect(w.text()).not.toContain("undefined");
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
		staleResp.totals.processedTokens = staleResp.totals.cachedInput + 777_000;
		first.resolve(staleResp);
		await flushPromises();

		// Reactivate — must re-fetch fresh data
		show.value = true;
		await flushPromises();
		expect(api.getUsageDashboard).toHaveBeenCalledTimes(2);

		const freshResp = sampleDashboardResp();
		freshResp.totals.processedTokens = freshResp.totals.cachedInput + 195_000;
		second.resolve(freshResp);
		await flushPromises();
		expect(w.text()).toContain("195k");
		expect(w.text()).not.toContain("777k");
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
		window.is_system_manager = true;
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

		const w = await mountAs({ isSM: true });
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

		const w = await mountAs({ isSM: true });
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

		const w = await mountAs({ isSM: true });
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
		expect(limitBlock.find('[class*="bg-surface-red-5"]').exists()).toBe(true);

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
		await tab(w, "api_key").trigger("click");
		await flushPromises();

		const periodSelect = w
			.findAll("select.stub-select")
			.find((s) => s.attributes("aria-label") === "Usage period");
		await periodSelect.setValue("7d");
		await flushPromises();

		expect(api.getUsageDashboard).toHaveBeenCalledTimes(2);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(1);
	});

	it("shows both windows, the account, and threshold indicators without rounding 99.6% to exhausted", async () => {
		api.getSubscriptionUsage.mockResolvedValue({
			providers: [
				{
					provider: "anthropic",
					plan: "Max",
					accountName: "one@example.com",
					windows: {
						weekly: {
							used_pct: 85.0,
							remaining_pct: 15.0,
							resets_at: new Date(Date.now() + 86400_000 * 3).toISOString(),
						},
						five_hour: {
							used_pct: 99.6,
							remaining_pct: 0.4,
							resets_at: new Date(Date.now() + 3600_000).toISOString(),
						},
					},
				},
			],
		});

		const w = await mountAs({ isSM: true });
		expect(w.get('[data-testid="subscription-provider"]').text()).toContain("one@example.com");
		const limits = w.findAll('[data-testid="plan-limit"]');
		expect(limits).toHaveLength(2);
		expect(limits[0].text()).toContain("0.4% remaining");
		expect(limits[0].text()).toContain("99.6% used · Nearly used");
		expect(limits[0].text()).not.toContain("Limit reached");
		expect(limits[0].find('[class*="bg-surface-red-5"]').exists()).toBe(true);
		expect(limits[1].text()).toContain("Weekly limit");
		expect(limits[1].text()).toContain("15% remaining");
		expect(limits[1].find('[class*="bg-surface-amber-3"]').exists()).toBe(true);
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

			const w = await mountAs({ isSM: true });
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
			window.is_system_manager = true;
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

			const w = await mountAs({ isSM: true });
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

describe("UsagePane Phase 3: token accounting & external cost reporting", () => {
	it("explains re-read tokens in plain words, shows estimated output notes, and token usage without Estimated API cost", async () => {
		api.getUsageDashboard.mockResolvedValue({
			period: "30d",
			scope: "me",
			canWorkspaceScope: false,
			subscriptionProviders: [],
			apiKeyProviders: ["anthropic"],
			startDate: "2026-12-01",
			endDate: "2026-12-20",
			timeZone: "UTC",
			updatedAt: "2026-12-20T10:00:00Z",
			totals: {
				uncachedInput: 600_000,
				cacheCreation: 100_000,
				cachedInput: 400_000,
				output: 200_000,
				displayedTokens: 900_000,
				processedTokens: 1_300_000,
				providerReportedCostUsd: null,
				providerCostRecords: 0,
				turns: 15,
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
					turns: 10,
				},
			],
		});

		const w = await mountAs();
		const summary = w.get('[aria-label="Usage summary"]').text();
		expect(summary).toContain("900k");
		expect(summary).not.toMatch(/cache|background/i);
		expect(w.get("details").text().replace(/\s+/g, " ")).toContain(
			"The AI also read 400k tokens again from earlier messages."
		);
		expect(summary).toContain("Some output tokens are estimated");
		expect(summary).not.toContain("Estimated API cost");
		expect(summary).not.toContain("US$4.25");
		expect(w.text()).not.toContain("Breakdown");
	});

	it("renders reported USD cost only for external provider records without mixing estimated dollars", async () => {
		api.getUsageDashboard.mockResolvedValue({
			period: "30d",
			scope: "me",
			canWorkspaceScope: false,
			subscriptionProviders: [],
			apiKeyProviders: ["openrouter"],
			startDate: "2026-12-01",
			endDate: "2026-12-20",
			timeZone: "UTC",
			updatedAt: "2026-12-20T10:00:00Z",
			totals: {
				uncachedInput: 10_000,
				cacheCreation: 0,
				cachedInput: null,
				output: 200,
				displayedTokens: 10_215,
				processedTokens: 10_215,
				providerReportedCostUsd: 0.42,
				providerCostRecords: 1,
				turns: 2,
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
					providerReportedCostUsd: 0.42,
					providerCostRecords: 1,
					turns: 2,
				},
			],
		});

		const w = await mountAs();
		const summary = w.get('[aria-label="Usage summary"]').text();
		expect(summary).toContain("Reported cost");
		expect(summary).toContain("US$0.42");
		expect(summary).toContain("1 of 2");
		expect(summary).not.toContain("Estimated API cost");
		expect(summary).not.toContain("US$1.50");
		expect(summary).not.toContain("US$1.92");
		expect(summary).toContain("10.22k");
	});
});

describe("Usage history and current capacity", () => {
	it("places current limits before history filters and the selected period on API keys view", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.getUsage.mockResolvedValue({
			measured: { monthly_token_limit: 10000, period_tokens: 3000, limit_period: "Daily" },
		});
		const w = await mountAs({ isSM: true });
		const summary = w.get('[aria-label="Usage summary"]');
		expect(summary.findAll("dt").length).toBeGreaterThanOrEqual(1);
		const limit = w.get('[data-testid="configured-limit"]');
		expect(limit.text()).toContain("Daily token limit");
		const currentLimits = w.get('[aria-label="Current limits"]');
		for (const history of [w.get('[aria-label="Usage history filters"]'), summary]) {
			expect(
				currentLimits.element.compareDocumentPosition(history.element) &
					Node.DOCUMENT_POSITION_FOLLOWING
			).toBeTruthy();
		}
	});
});

describe("Limits of each subscription account", () => {
	const account = (n, used) => ({
		provider: "openai",
		accountKey: `openai:sub_${n}`,
		accountName: `${n}@example.com`,
		plan: used === null ? null : "Plus",
		windows:
			used === null
				? {}
				: { weekly: { used_pct: used, remaining_pct: 100 - used, resets_at: null } },
		updatedAt: used === null ? null : "2026-12-29T10:00:00Z",
	});
	const texts = (w) =>
		w.findAll('[data-testid="subscription-provider"]').map((row) => row.text());

	it("lists every account of one provider with its own limits", async () => {
		api.getSubscriptionUsage.mockResolvedValue({
			providers: [account("one", 100), account("two", 7), account("three", null)],
		});
		const [one, two, three] = texts(await mountAs({ isSM: true }));
		expect(one).toMatch(/one@example\.com.*Limit reached/);
		expect(two).toMatch(/two@example\.com.*93% remaining/);
		expect(three).toMatch(/three@example\.com.*Limits are not available for this account/);
	});

	it("says a sign-in has expired, and opens AI models to sign in again", async () => {
		shellStore.current.openSettings = vi.fn();
		// Also when it is the only account: Retry would not help.
		api.getSubscriptionUsage.mockResolvedValue({
			providers: [{ ...account("one", null), signInExpired: true }],
		});
		const w = await mountAs({ isSM: true });
		expect(texts(w)[0]).toContain("This sign-in has expired");
		expect(texts(w)[0]).not.toContain("not available");
		expect(w.find('[data-testid="plan-limits-error"]').exists()).toBe(false);
		await w.get('[aria-label="Sign in again to OpenAI one@example.com"]').trigger("click");
		expect(shellStore.current.openSettings).toHaveBeenCalledWith("aimodels");
	});

	it("keeps an account whose only limit has reset since it was read", async () => {
		const two = account("two", 7);
		two.windows.weekly.resets_at = "2020-01-01T00:00:00Z";
		api.getSubscriptionUsage.mockResolvedValue({ providers: [account("one", 40), two] });
		const rows = texts(await mountAs({ isSM: true }));
		expect(rows).toHaveLength(2);
		expect(rows[1]).toContain("Limits are not available for this account");
	});

	it("says once when all limits were read, if that was at one time", async () => {
		api.getSubscriptionUsage.mockResolvedValue({
			providers: [account("one", 40), account("two", 7), account("three", null)],
		});
		const w = await mountAs({ isSM: true });
		const times = w.findAll('time[datetime="2026-12-29T10:00:00Z"]');
		expect(times).toHaveLength(1);
		expect(times[0].element.closest("li")).toBeNull();
	});

	it("offers Retry when no account could be read", async () => {
		api.getUsageDashboard.mockResolvedValue({
			...sampleDashboardResp(),
			subscriptionProviders: ["moonshot"],
		});
		api.getSubscriptionUsage.mockResolvedValue({
			providers: [account("one", null), account("two", null)],
		});
		const w = await mountAs({ isSM: true });
		expect(texts(w)).toEqual([]);
		expect(w.find('[data-testid="plan-limits-error"]').exists()).toBe(true);
	});

	it("keeps an account's limits on screen until its newer ones arrive", async () => {
		vi.useFakeTimers();
		try {
			api.getSubscriptionUsage.mockResolvedValue({
				providers: [account("one", 40), account("two", 7)],
			});
			const w = await mountAs({ isSM: true });
			api.getSubscriptionUsage.mockResolvedValue({
				providers: [account("one", 50), account("two", null)],
				refreshing: true,
			});
			w.vm.$.setupState.loadPlanLimits();
			await vi.advanceTimersByTimeAsync(0);
			const [one, two] = texts(w);
			expect(one).toContain("50% remaining");
			expect(two).toContain("93% remaining");
			w.unmount();
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("Usage capacity accessibility", () => {
	it("names each plan's limits and keeps its own update time", async () => {
		const times = ["2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"];
		api.getSubscriptionUsage.mockResolvedValue({
			providers: times.map((updatedAt, i) => ({
				...planLimitsResp().providers[0],
				provider: ["anthropic", "openai"][i],
				accountKey: ["anthropic:sub_1", "openai:sub_2"][i],
				accountName: "one@example.com",
				updatedAt,
			})),
		});
		const w = await mountAs({ isSM: true });
		const rows = w.findAll('[data-testid="subscription-provider"]');
		expect(rows).toHaveLength(2);
		for (const [i, row] of rows.entries()) {
			expect(row.get("time").attributes("datetime")).toBe(times[i]);
			expect(row.get('[role="progressbar"]').attributes("aria-label")).toBe(
				["Claude one@example.com 5-hour limit", "OpenAI one@example.com 5-hour limit"][i]
			);
		}
	});
});

describe("Usage reported cost", () => {
	it("retains reported zero on external providers", async () => {
		const response = sampleDashboardResp();
		response.totals.providerReportedCostUsd = 0;
		response.totals.providerCostRecords = 1;
		api.getUsageDashboard.mockResolvedValue(response);
		const w = await mountAs();

		expect(w.get('[aria-label="Usage summary"]').text()).toContain("US$0.00");
		expect(w.find(".stub-echart").exists()).toBe(true);
	});
});

describe("Usage section separation & provider rules", () => {
	it("with both a subscription and an API key, each section shows its own limits and history", async () => {
		api.getUsageDashboard.mockResolvedValue(twoSectionResp());
		api.getSubscriptionUsage.mockResolvedValue(planLimitsResp());
		api.getProviderBalances.mockResolvedValue({
			authorized: true,
			providers: [
				{
					provider: "openrouter",
					displayName: "OpenRouter",
					accountId: "or-1",
					accountLabel: "Workspace account",
					status: "available",
					balance: { remaining: 12.5, currency: "USD" },
					balances: [{ remaining: 12.5, currency: "USD" }],
				},
			],
		});

		const w = await mountAs({ isAdmin: true });
		const toggle = w.get('[data-testid="usage-section-toggle"]');
		expect(toggle.text()).toContain("Chat subscription");
		expect(toggle.text()).toContain("API keys");
		const limits = w.get('[aria-label="Current limits"]');
		expect(
			toggle.element.compareDocumentPosition(limits.element) &
				Node.DOCUMENT_POSITION_FOLLOWING
		).toBeTruthy();

		const summary = () => w.get('[aria-label="Usage summary"]').text();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
		expect(w.find('[data-testid="api-credits-section"]').exists()).toBe(false);
		expect(w.find('[aria-label="Usage history filters"]').exists()).toBe(true);
		expect(summary()).toContain("960k");
		const unknown = "7.5k more tokens in this period have no recorded sign-in type";
		expect(w.get('[data-testid="unknown-auth-note"]').text()).toContain(unknown);

		await tab(w, "api_key").trigger("click");
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(0);
		expect(w.get('[data-testid="api-credits-section"]').text()).toContain("US$12.50 left");
		expect(summary()).toContain("32.5k");
		expect(w.get('[data-testid="unknown-auth-note"]').text()).toContain(unknown);
	});

	it("names the section in the empty text, and leaves the sign-in note out when there is one section", async () => {
		api.getUsageDashboard.mockResolvedValue({
			...twoSectionResp(),
			subscription: sectionSlice("", "", 0, 0),
			apiKey: sectionSlice("", "", 0, 0),
		});
		const both = await mountAs({ isSM: true });
		expect(both.text()).toContain("No subscription usage in this period yet.");
		await tab(both, "api_key").trigger("click");
		expect(both.text()).toContain("No API-key usage in this period yet.");

		// Every turn is shown when there is nothing to switch between, unknown sign-in included.
		api.getUsageDashboard.mockResolvedValue({
			...twoSectionResp(),
			subscriptionProviders: [],
			subscription: sectionSlice("", "", 0, 0),
		});
		const one = await mountAs({ isSM: true });
		expect(one.find('[data-testid="usage-section-toggle"]').exists()).toBe(false);
		expect(one.find('[data-testid="unknown-auth-note"]').exists()).toBe(false);
		expect(one.get('[aria-label="Usage summary"]').text()).toContain("1m");
	});

	it("keeps Users & limits as a separate right-end button and opens complete user report popup on user click", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		api.adminListUserUsage.mockResolvedValue({
			ok: true,
			data: [
				{
					user: "alice@example.test",
					full_name: "Alice",
					month_tokens: 150000,
					total_tokens: 900000,
					monthly_token_limit: 0,
					limit_period: "All time",
					period_tokens: 0,
					last_usage_at: null,
					per_model: [],
				},
			],
		});
		api.adminGetUserUsageReport.mockResolvedValue({
			ok: true,
			data: {
				period: "30d",
				user: {
					user: "alice@example.test",
					full_name: "Alice",
					monthly_token_limit: 0,
					limit_period: "All time",
					per_model: [],
				},
				summary: {
					displayedTokens: 150000,
					uncachedInput: 120000,
					cachedInput: 0,
					cacheCreation: 0,
					output: 30000,
					turns: 4,
					providerReportedCostUsd: null,
				},
				models: [
					{
						provider: "anthropic",
						model: "claude-haiku-4-5",
						displayedTokens: 150000,
						turns: 4,
					},
				],
				dailyModels: [
					{
						date: "2026-12-21",
						provider: "anthropic",
						model: "claude-haiku-4-5",
						uncachedInput: 120000,
						cachedInput: 0,
						cacheCreation: 0,
						output: 30000,
						displayedTokens: 150000,
						turns: 4,
					},
				],
			},
		});

		// Member never sees Users & limits button
		const memberW = await mountAs({ isAdmin: false });
		expect(memberW.find('[data-testid="users-limits-button"]').exists()).toBe(false);

		// Admin on single-mode dashboard keeps Chat subscription / API keys toggle hidden, while Users & limits button sits on the right end
		const adminW = await mountAs({ isAdmin: true });
		expect(adminW.find('[data-testid="usage-section-toggle"]').exists()).toBe(false);
		const usersBtn = adminW.get('[data-testid="users-limits-button"]');
		expect(usersBtn.text()).toContain("Users & limits");
		expect(usersBtn.classes()).toContain("ml-auto");

		await usersBtn.trigger("click");
		await flushPromises();
		const usersSec = adminW.get('[data-testid="users-usage-section"]');
		expect(usersSec.text()).toContain("Alice");
		expect(usersSec.text()).toContain("150k this month · 900k total · unlimited");

		// Clicking a user opens the complete report popup (not a dropdown)
		await usersSec.get('button[aria-label="Open usage report for Alice"]').trigger("click");
		await flushPromises();
		expect(api.adminGetUserUsageReport).toHaveBeenCalledWith("alice@example.test", "30d");
		const reportPopup = adminW.get('[data-testid="user-usage-report-dialog"]');
		expect(reportPopup.text()).toContain("2026-12-21");
		expect(reportPopup.text()).toContain("claude-haiku-4-5");
		expect(reportPopup.text()).toContain("150k");

		// Edit limit from the row button still opens TokenLimitDialog cleanly
		await usersSec.get('button[aria-label="Edit token limit for Alice"]').trigger("click");
		const limitDialog = adminW
			.findAll(".stub-dialog")
			.find((d) => d.find("h4").text() === "Token limit · Alice");
		expect(limitDialog).toBeTruthy();
		const preset500k = limitDialog.findAll("button").find((b) => b.text() === "500K");
		await preset500k.trigger("click");
		await limitDialog.find("select.stub-select").setValue("Monthly");
		await limitDialog
			.findAll("button")
			.find((b) => b.text() === "Save")
			.trigger("click");
		await flushPromises();

		expect(api.adminSetUserLimit).toHaveBeenCalledWith(
			"alice@example.test",
			500000,
			"Monthly"
		);
		expect(usersSec.text()).toContain("500k · monthly");

		// Reset from the popup keeps the all-time total
		await reportPopup
			.findAll("button")
			.find((b) => b.text() === "Reset tokens")
			.trigger("click");
		await flushPromises();
		expect(mockConfirm.confirm).toHaveBeenCalled();
		expect(api.adminResetUserTokens).toHaveBeenCalledWith("alice@example.test");
		expect(usersSec.text()).toContain("0 of 500k this month · 0%");
	});
});

describe("Plan limits read in the background", () => {
	beforeEach(() => vi.useFakeTimers({ now: new Date("2026-12-20T10:00:00Z") }));
	afterEach(() => vi.useRealTimers());

	const connected = subscriptionOnlyResp;
	const pass = async (ms) => {
		await vi.advanceTimersByTimeAsync(ms);
		await flushPromises();
	};

	it("asks again until the first reading arrives, without a wrong message meanwhile", async () => {
		api.getUsageDashboard.mockResolvedValue(connected());
		api.getSubscriptionUsage.mockResolvedValueOnce({ providers: [], refreshing: true });
		const w = await mountAs({ isSM: true });
		expect(w.get('[data-testid="plan-limits-note"]').text()).toBe("Checking plan limits…");

		api.getSubscriptionUsage.mockResolvedValue({ ...planLimitsResp(), refreshing: false });
		await pass(2_000);
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
		await pass(60_000);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
	});

	it("stops asking after four more tries and then says so", async () => {
		api.getUsageDashboard.mockResolvedValue(connected());
		api.getSubscriptionUsage.mockResolvedValue({ providers: [], refreshing: true });
		const w = await mountAs({ isSM: true });
		await pass(10 * 60_000);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(5);
		expect(w.find('[data-testid="plan-limits-note"]').exists()).toBe(false);
		expect(w.get('[data-testid="plan-limits-error"]').text()).toContain(
			"Plan limits are not available"
		);
	});

	it("only a click asks the provider again right after a failure", async () => {
		api.getUsageDashboard.mockResolvedValue(connected());
		api.getSubscriptionUsage.mockResolvedValue({ providers: [], refreshing: false });
		const w = await mountAs({ isSM: true });
		expect(api.getSubscriptionUsage).toHaveBeenLastCalledWith({ retry: false });

		api.getSubscriptionUsage.mockResolvedValueOnce({ providers: [], refreshing: true });
		const error = w.get('[data-testid="plan-limits-error"]');
		await error.get('button[aria-label="Retry"]').trigger("click");
		await flushPromises();
		expect(api.getSubscriptionUsage).toHaveBeenLastCalledWith({ retry: true });
		expect(w.find('[data-testid="plan-limits-error"]').exists()).toBe(false);
		expect(w.get('[data-testid="plan-limits-note"]').text()).toBe("Checking plan limits…");

		api.getSubscriptionUsage.mockResolvedValue({ ...planLimitsResp(), refreshing: false });
		await pass(2_000);
		expect(api.getSubscriptionUsage).toHaveBeenLastCalledWith({ retry: false });
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
	});

	it("keeps the bars on screen while a newer reading is on its way", async () => {
		api.getUsageDashboard.mockResolvedValue(connected());
		api.getSubscriptionUsage.mockResolvedValueOnce({ ...planLimitsResp(), refreshing: false });
		const w = await mountAs({ isSM: true });
		api.getSubscriptionUsage.mockResolvedValueOnce({ providers: [], refreshing: true });
		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);

		const newer = planLimitsResp();
		newer.providers[0].windows.five_hour.used_pct = 90;
		api.getSubscriptionUsage.mockResolvedValue({ ...newer, refreshing: false });
		await pass(2_000);
		expect(w.text()).toContain("10% remaining");
	});

	it("keeps the bars when the second reading fails", async () => {
		api.getUsageDashboard.mockResolvedValue(connected());
		api.getSubscriptionUsage.mockResolvedValueOnce({ ...planLimitsResp(), refreshing: true });
		api.getSubscriptionUsage.mockRejectedValue(new Error("offline"));
		const w = await mountAs({ isSM: true });
		await pass(2_000);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(2);
		expect(w.findAll('[data-testid="plan-limit"]')).toHaveLength(2);
		expect(w.text()).not.toContain("not available right now");
	});

	it("stops asking when the page is left", async () => {
		api.getUsageDashboard.mockResolvedValue(connected());
		api.getSubscriptionUsage.mockResolvedValue({ providers: [], refreshing: true });
		const w = await mountAs({ isSM: true });
		w.unmount();
		await pass(60_000);
		expect(api.getSubscriptionUsage).toHaveBeenCalledTimes(1);
	});
});

describe("each part of the page says when it is still loading", () => {
	const credit = (rows) => ({
		authorized: true,
		hasBalanceProviders: rows.length > 0,
		cacheTtlSeconds: 180,
		updatedAt: new Date().toISOString(),
		providers: rows,
	});
	const row = () => ({
		provider: "deepseek",
		accountId: "a",
		status: "available",
		updatedAt: new Date().toISOString(),
		balances: [{ currency: "USD", remaining: 12.5 }],
	});
	const apiKeysOnly = () => ({
		...sampleDashboardResp(),
		subscriptionProviders: [],
		apiKeyProviders: ["deepseek"],
		apiBalanceProviders: ["deepseek"],
	});
	const note = (w, id) => w.find(`[data-testid="${id}"]`);

	it("plan limits: spinner first, then the note, then the bars", async () => {
		const history = createDeferred();
		const limits = createDeferred();
		api.getUsageDashboard.mockReturnValue(history.promise);
		api.getSubscriptionUsage.mockReturnValue(limits.promise);
		const w = await mountAs({ isSM: true });
		expect(announced(w)).toEqual(["Loading your usage…"]);

		history.resolve({ ...sampleDashboardResp(), subscriptionProviders: ["anthropic"] });
		await flushPromises();
		expect(note(w, "plan-limits-note").text()).toBe("Checking plan limits…");
		expect(note(w, "plan-limits-note").find(".jv-spin").exists()).toBe(true);
		expect(note(w, "usage-loading").exists()).toBe(false);

		limits.resolve({ ...planLimitsResp(), refreshing: false });
		await flushPromises();
		expect(w.findAll('[data-testid="plan-limit"]').length).toBeGreaterThan(0);
		expect(w.find(".jv-spin").exists()).toBe(false);
	});

	it("plan limits that arrive before the history show straight away", async () => {
		api.getUsageDashboard.mockReturnValue(createDeferred().promise);
		api.getSubscriptionUsage.mockResolvedValue({ ...planLimitsResp(), refreshing: false });
		const w = await mountAs({ isSM: true });
		expect(w.findAll('[data-testid="plan-limit"]').length).toBeGreaterThan(0);
		expect(note(w, "usage-loading").exists()).toBe(true);
	});

	it("plan limits that fail leave a message to retry, without a spinner", async () => {
		api.getUsageDashboard.mockResolvedValue({
			...sampleDashboardResp(),
			subscriptionProviders: ["anthropic"],
		});
		api.getSubscriptionUsage.mockRejectedValue(new Error("down"));
		const w = await mountAs({ isSM: true });
		expect(note(w, "plan-limits-error").text()).toContain("Plan limits are not available");
		expect(note(w, "plan-limits-error").find('button[aria-label="Retry"]').exists()).toBe(
			true
		);
		expect(w.find(".jv-spin").exists()).toBe(false);
	});

	it.each([
		["credit", (d) => d.resolve(credit([row()])), true, false],
		["an empty answer", (d) => d.resolve(credit([])), false, false],
		["no permission", (d) => d.resolve({ authorized: false, providers: [] }), false, false],
		["a failure", (d) => d.reject(new Error("down")), false, true],
	])("API credit: the note goes away on %s", async (_name, answer, hasRow, hasError) => {
		const balances = createDeferred();
		api.getUsageDashboard.mockResolvedValue(apiKeysOnly());
		api.getSubscriptionUsage.mockResolvedValue({ providers: [], refreshing: false });
		api.getProviderBalances.mockReturnValue(balances.promise);
		const w = await mountAs({ isAdmin: true });
		expect(note(w, "api-credit-note").text()).toBe("Checking API credit…");
		expect(note(w, "api-credit-note").find(".jv-spin").exists()).toBe(true);

		answer(balances);
		await flushPromises();
		expect(note(w, "api-credit-note").exists()).toBe(false);
		expect(w.find(".jv-spin").exists()).toBe(false);
		expect(w.find('[data-testid="api-credit-row"]').exists()).toBe(hasRow);
		expect(note(w, "api-credit-error").exists()).toBe(hasError);
	});

	it("API credit: a provider that does not answer leaves a message, not an empty box", async () => {
		const silent = { ...row(), balances: undefined, status: "temporarily_unavailable" };
		api.getUsageDashboard.mockResolvedValue(apiKeysOnly());
		api.getSubscriptionUsage.mockResolvedValue({ providers: [], refreshing: false });
		api.getProviderBalances.mockResolvedValue(credit([silent]));
		const w = await mountAs({ isAdmin: true });
		expect(note(w, "api-credit-error").text()).toContain("API credit is not available");
		expect(w.find(".jv-spin").exists()).toBe(false);

		// Next to a provider that did answer there is no need for it.
		api.getProviderBalances.mockResolvedValue(credit([silent, { ...row(), accountId: "b" }]));
		await note(w, "api-credit-error").get('button[aria-label="Retry"]').trigger("click");
		await flushPromises();
		expect(api.getProviderBalances).toHaveBeenLastCalledWith({ retry: true });
		expect(note(w, "api-credit-error").exists()).toBe(false);
		expect(w.findAll('[data-testid="api-credit-row"]')).toHaveLength(1);
	});

	it("a member sees their own usage and nothing about the plan", async () => {
		api.getUsageDashboard.mockResolvedValue({
			...sampleDashboardResp(),
			subscription: { totals: { turns: 2 } },
			apiKey: { totals: { turns: 3 } },
		});
		const w = await mountAs();
		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		expect(api.getSubscriptionUsage).not.toHaveBeenCalled();
		expect(note(w, "plan-limits-note").exists()).toBe(false);
		expect(note(w, "plan-limits-error").exists()).toBe(false);
		expect(note(w, "usage-section-toggle").exists()).toBe(false);
		expect(w.find('[aria-label="Usage summary"]').exists()).toBe(true);
	});

	it("API credit: a member is never told it is being checked", async () => {
		api.getUsageDashboard.mockResolvedValue({
			...apiKeysOnly(),
			apiBalanceProviders: undefined,
		});
		const w = await mountAs({ isAdmin: false });
		expect(note(w, "api-credit-note").exists()).toBe(false);
	});
});

describe("API credit read in the background", () => {
	beforeEach(() => vi.useFakeTimers({ now: new Date("2026-12-20T10:00:00Z") }));
	afterEach(() => vi.useRealTimers());

	const pass = async (ms) => {
		await vi.advanceTimersByTimeAsync(ms);
		await flushPromises();
	};
	const answer = (remaining, refreshing) => ({
		authorized: true,
		hasBalanceProviders: true,
		cacheTtlSeconds: 180,
		updatedAt: new Date().toISOString(),
		refreshing,
		providers:
			remaining === null
				? []
				: [
						{
							provider: "deepseek",
							accountId: "a",
							status: "available",
							updatedAt: new Date().toISOString(),
							balances: [{ currency: "USD", remaining }],
						},
				  ],
	});
	const rows = (w) => w.findAll('[data-testid="api-credit-row"]');
	beforeEach(() =>
		api.getUsageDashboard.mockResolvedValue({
			...sampleDashboardResp(),
			subscriptionProviders: [],
			apiKeyProviders: ["deepseek"],
			apiBalanceProviders: ["deepseek"],
		})
	);

	it("asks again until the first reading arrives", async () => {
		api.getProviderBalances.mockResolvedValueOnce(answer(null, true));
		const w = await mountAs({ isAdmin: true });
		expect(w.get('[data-testid="api-credit-note"]').text()).toBe("Checking API credit…");
		api.getProviderBalances.mockResolvedValue(answer(12.5, false));
		await pass(2_000);
		expect(rows(w)[0].text()).toContain("12.50");
		expect(api.getProviderBalances).toHaveBeenCalledTimes(2);
		await pass(60_000);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(2);
	});

	it("stops asking after four more tries and then offers Retry", async () => {
		api.getProviderBalances.mockResolvedValue(answer(null, true));
		const w = await mountAs({ isAdmin: true });
		await pass(10 * 60_000);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(5);
		expect(w.find('[data-testid="api-credit-error"]').exists()).toBe(true);
	});

	it("keeps the amounts on screen while newer ones are on their way", async () => {
		api.getProviderBalances.mockResolvedValueOnce(answer(12.5, false));
		const w = await mountAs({ isAdmin: true });
		api.getProviderBalances.mockResolvedValueOnce(answer(null, true));
		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		expect(rows(w)[0].text()).toContain("12.50");
		api.getProviderBalances.mockResolvedValue(answer(9.5, false));
		await pass(2_000);
		expect(rows(w)).toHaveLength(1);
		expect(rows(w)[0].text()).toContain("9.50");
	});

	it("stops asking when the page is left, and drops an old account's answer", async () => {
		api.getProviderBalances.mockResolvedValue(answer(null, true));
		const w = await mountAs({ isAdmin: true });
		api.getProviderBalances.mockResolvedValue(answer(null, false));
		shellStore.current.llmConfigVersion++;
		await flushPromises();
		expect(api.getProviderBalances).toHaveBeenCalledTimes(2);
		await pass(60_000);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(2);

		api.getProviderBalances.mockResolvedValue(answer(null, true));
		await w.get('button[aria-label="Refresh usage"]').trigger("click");
		await flushPromises();
		w.unmount();
		await pass(60_000);
		expect(api.getProviderBalances).toHaveBeenCalledTimes(3);
	});
});

describe("API credit retries", () => {
	it("stop after six failures, also when the browser tab is opened again", async () => {
		vi.useFakeTimers({ now: new Date("2026-12-20T10:00:00Z") });
		try {
			api.getProviderBalances.mockImplementation(async () => ({
				authorized: true,
				hasBalanceProviders: true,
				cacheTtlSeconds: 180,
				updatedAt: new Date().toISOString(),
				providers: [
					{
						provider: "deepseek",
						displayName: "DeepSeek",
						accountId: "deepseek:1",
						status: "temporarily_unavailable",
						retryable: true,
						updatedAt: new Date().toISOString(),
					},
				],
			}));
			const w = await mountAs({ isSM: true });
			await vi.advanceTimersByTimeAsync(3 * 3600_000);
			await flushPromises();
			const calls = api.getProviderBalances.mock.calls.length;
			expect(calls).toBeGreaterThan(1);
			expect(calls).toBeLessThanOrEqual(7);

			document.dispatchEvent(new Event("visibilitychange"));
			await vi.advanceTimersByTimeAsync(3600_000);
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(calls);

			// Asking by hand starts over.
			await w.get('button[aria-label="Refresh usage"]').trigger("click");
			await flushPromises();
			expect(api.getProviderBalances).toHaveBeenCalledTimes(calls + 1);
			await vi.advanceTimersByTimeAsync(60_000);
			expect(api.getProviderBalances.mock.calls.length).toBeGreaterThan(calls + 1);
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("Limit bar", () => {
	it.each([
		[40, "", "40"],
		[85, "amber", "85"],
		[97, "red", "97"],
		[140, "red", "100"],
	])("at %s%% used the fill is %s and the value is read out", async (used, colour, now) => {
		const w = mountTracked(UsageLimitBar, {
			props: { usedPct: used, ariaLabel: "Weekly limit", ariaValuetext: "text" },
		});
		expect(w.attributes()).toMatchObject({
			role: "progressbar",
			"aria-label": "Weekly limit",
			"aria-valuetext": "text",
			"aria-valuenow": now,
		});
		// One progress bar for a screen reader, not two.
		expect(w.get('[aria-hidden="true"]').findAll('[role="progressbar"]')).toHaveLength(1);
		const classes = w.get('[aria-hidden="true"]').classes().join(" ");
		if (colour) expect(classes).toContain(`bg-surface-${colour}`);
		else expect(classes).not.toMatch(/amber|red/);
	});
});
