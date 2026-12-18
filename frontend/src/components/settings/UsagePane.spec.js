import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * UsagePane now also carries the tenant-wide pool status/cost sections merged
 * in from the retired standalone "Billing and metering" pane. The one thing
 * that must not regress: an ordinary member keeps seeing exactly the old
 * Usage pane, and only a System Manager or Jarvis Admin sees the merged-in
 * sections (same gate the rail's "Account and billing" group used to enforce
 * by hiding the whole pane).
 */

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
		template: `<${tag} class="stub-${name.toLowerCase()}" :data-label="label">{{ label }}<slot /></${tag}>`,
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

vi.mock("@/stores/shell", () => ({
	useShellStore: () => ({ chatContext: null }),
}));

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
	getLlmConfig: vi.fn(),
	getLlmUsage: vi.fn(),
	getLlmSyncStatus: vi.fn(),
}));
vi.mock("@/api", () => api);

import UsagePane from "./UsagePane.vue";

function meteringConfigResp() {
	return {
		models: [{ provider: "openai", model: "gpt-5.5", enabled: true }],
		preset: "",
		routing_mode: "failover",
		proxy_active: 0,
	};
}
function meteringUsageResp() {
	return {
		applicable: true,
		period: "August 2026",
		tokens_in: 1000,
		tokens_out: 500,
		cost_usd: 0.42,
		per_model: [],
		used_vs_limit: { used_usd: 0.42, limit_usd: null },
	};
}
function meteringSyncResp() {
	return { last_sync_status: "ok (restart via admin)", last_sync_at: "" };
}

/** Every h3/h4 section heading actually rendered, trimmed. */
function headings(w) {
	return w.findAll("h3, h4").map((n) => n.text().trim());
}

async function mountAs({ isSM = false, isAdmin = false } = {}) {
	window.is_system_manager = isSM;
	window.is_jarvis_admin = isAdmin;
	const w = mount(UsagePane);
	await flushPromises();
	return w;
}

beforeEach(() => {
	vi.clearAllMocks();
	localStorage.clear();
	api.getUsage.mockResolvedValue(null);
	api.getUsageDashboard.mockResolvedValue(null);
	api.getLlmConfig.mockResolvedValue(meteringConfigResp());
	api.getLlmUsage.mockResolvedValue(meteringUsageResp());
	api.getLlmSyncStatus.mockResolvedValue(meteringSyncResp());
});

afterEach(() => {
	delete window.is_system_manager;
	delete window.is_jarvis_admin;
});

describe("UsagePane, ordinary member", () => {
	it("renders exactly today's Usage pane, with none of the pool sections", async () => {
		const w = await mountAs({ isSM: false, isAdmin: false });
		expect(w.text()).not.toContain("Workspace pool");
		expect(w.text()).not.toContain("Active pool");
		expect(w.text()).not.toContain("Metered cost");
		expect(headings(w)).not.toContain("Status");
		expect(headings(w)).not.toContain("Active pool");
	});

	it("never calls the admin-gated metering endpoints", async () => {
		await mountAs({ isSM: false, isAdmin: false });
		expect(api.getLlmConfig).not.toHaveBeenCalled();
		expect(api.getLlmUsage).not.toHaveBeenCalled();
		expect(api.getLlmSyncStatus).not.toHaveBeenCalled();
	});

	it("still loads the member's own usage", async () => {
		await mountAs({ isSM: false, isAdmin: false });
		expect(api.getUsage).toHaveBeenCalled();
	});
});

describe("UsagePane, System Manager", () => {
	it("renders the merged-in pool status, active pool and metered-cost sections", async () => {
		const w = await mountAs({ isSM: true });
		expect(w.text()).toContain("Workspace pool");
		const heads = headings(w);
		expect(heads).toContain("Status");
		expect(heads).toContain("Active pool");
		// Retitled away from "Usage" (would collide with the pane's own h2 title)
		// per the merge - the old BillingMeteringPane called this section "Usage".
		expect(heads.some((h) => h.startsWith("Metered cost"))).toBe(true);
		expect(heads).not.toContain("Usage");
	});

	it("calls all three metering endpoints on mount", async () => {
		await mountAs({ isSM: true });
		expect(api.getLlmConfig).toHaveBeenCalled();
		expect(api.getLlmUsage).toHaveBeenCalled();
		expect(api.getLlmSyncStatus).toHaveBeenCalled();
	});

	it("shows the pool mode and preset rows", async () => {
		const w = await mountAs({ isSM: true });
		expect(w.text()).toContain("openai · gpt-5.5");
	});
});

describe("UsagePane, Jarvis Admin (not System Manager)", () => {
	it("also sees the merged-in pool sections", async () => {
		const w = await mountAs({ isSM: false, isAdmin: true });
		expect(w.text()).toContain("Workspace pool");
		expect(api.getLlmConfig).toHaveBeenCalled();
	});
});

describe("UsagePane metering error/retry", () => {
	it("shows the pane-level error and a Retry button when the metering fetch fails", async () => {
		api.getLlmUsage.mockRejectedValue(new Error("boom"));
		const w = await mountAs({ isSM: true });
		expect(w.find(".stub-errormessage").exists()).toBe(true);
		const retry = w.findAll(".stub-button").find((b) => b.text() === "Retry");
		expect(retry).toBeDefined();
	});

	it("a failed config fetch alone also surfaces the error, not a wrong pool state", async () => {
		api.getLlmConfig.mockRejectedValue(new Error("boom"));
		const w = await mountAs({ isSM: true });
		expect(w.find(".stub-errormessage").exists()).toBe(true);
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

describe("UsagePane, usage analytics dashboard", () => {
	it("renders savings band, hero cost, totals grid, and breakdown tabs", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();

		expect(w.text()).toContain("Saved with your plans · 3 days");
		expect(w.text()).toContain("US$25.71");
		expect(w.text()).toContain("13.9×");
		expect(w.text()).toContain("US$27.71");
		expect(w.text()).toContain("45 sessions · API estimate · USD");
		expect(w.text()).toContain("94.7% cache hit rate");
		expect(w.text()).toContain("Tokens without cache reads");
		expect(w.text()).toContain("5.19m");
		expect(w.text()).toContain("Processed tokens with cache reads");
		expect(w.text()).toContain("86.15m");
		expect(w.text()).toContain("claude-sonnet-4-5");
		expect(w.text()).toContain("About these estimates");
	});

	it("switches metric between Cost and Tokens and switches breakdown tabs", async () => {
		api.getUsageDashboard.mockResolvedValue(sampleDashboardResp());
		const w = await mountAs();

		// Switch metric to Tokens
		const tokensTab = w
			.findAll(".stub-tabbuttons button")
			.find((b) => b.attributes("data-value") === "tokens");
		await tokensTab.trigger("click");
		expect(w.text()).toContain("45 sessions · known tokens");
		expect(w.text()).toContain("Daily tokens");

		// Click "View daily data" to switch breakdown to Day
		const viewDaily = w.findAll(".stub-button").find((b) => b.text() === "View daily data");
		await viewDaily.trigger("click");
		expect(w.text()).toContain("2026-12-17");
		expect(w.text()).toContain("Cost (USD)");

		// Switch breakdown to Agent
		const agentTab = w
			.findAll(".stub-tabbuttons button")
			.find((b) => b.attributes("data-value") === "agent");
		await agentTab.trigger("click");
		expect(w.text()).toContain("Accounts");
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
