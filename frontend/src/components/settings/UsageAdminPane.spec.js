import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The per-user token cap is edited in a dialog (Limit + Window), never inline:
 * the row reads as text with a pencil, and the per-model rows get the same
 * pencil for their monthly cap.
 */

vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => ({}) }));
// This one file imports the package index, which would wait for the mock below for ever.
vi.mock("../../../node_modules/frappe-ui/src/components/ListView/ListRowItem.vue", () => ({
	default: { template: "<span />" },
}));
vi.mock("frappe-ui", async () => ({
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
	Badge: {
		name: "Badge",
		props: ["label", "theme", "variant", "size"],
		template: `<span class="stub-badge">{{ label }}</span>`,
	},
	Button: {
		name: "Button",
		props: ["label", "variant", "iconLeft", "icon", "loading", "disabled", "size", "tooltip"],
		emits: ["click"],
		template: `<button class="stub-button" :aria-label="label" :data-icon="icon" :disabled="disabled" @click="$emit('click')">{{ label }}</button>`,
	},
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: `<i class="stub-icon" />` },
	ErrorMessage: {
		name: "ErrorMessage",
		props: ["message"],
		template: `<span>{{ message }}</span>`,
	},
	Dialog: {
		name: "Dialog",
		props: ["modelValue", "options"],
		emits: ["update:modelValue"],
		template: `<div v-if="modelValue" class="stub-dialog"><h4>{{ options && options.title }}</h4><slot name="body-content" /><slot name="actions" /></div>`,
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
	Select: {
		name: "Select",
		props: ["options", "modelValue", "size", "variant"],
		emits: ["update:modelValue"],
		template: `<select class="stub-select" :value="modelValue" @change="$emit('update:modelValue', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>`,
	},
	toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/utils/datetime", () => ({ timeAgo: () => "just now" }));
const mockConfirm = vi.hoisted(() => ({ confirm: vi.fn(), confirmState: { value: null } }));
vi.mock("@/composables/useConfirm", () => mockConfirm);

const api = vi.hoisted(() => ({
	adminListUserUsage: vi.fn(),
	adminGetUserUsageReport: vi.fn(),
	adminSetUserLimit: vi.fn(),
	adminSetUserModelLimit: vi.fn(),
	adminResetUserTokens: vi.fn(),
	adminSyncUsage: vi.fn(),
}));
vi.mock("@/api", () => api);

import UsageAdminPane from "./UsageAdminPane.vue";
import TokenLimitDialog from "./TokenLimitDialog.vue";
import { toast } from "frappe-ui";

function weeklyUser() {
	return {
		user: "a@example.test",
		full_name: "A",
		monthly_token_limit: 1000000,
		limit_period: "Weekly",
		period_tokens: 40000,
		total_tokens: 500000,
		last_usage_at: null,
		per_model: [
			{
				model: "gpt-5.5",
				month_tokens: 302500,
				month_input_tokens: 300000,
				month_output_tokens: 2500,
				monthly_token_limit: 0,
			},
		],
	};
}

async function mountWith(rows) {
	api.adminListUserUsage.mockResolvedValue({ ok: true, data: rows });
	const w = mount(UsageAdminPane);
	await flushPromises();
	return w;
}

const saveButton = (w) => w.findAll("button.stub-button").find((b) => b.text() === "Save");
const editButtons = (w) => w.findAll("button.stub-button[data-icon='edit-2']");

beforeEach(() => {
	vi.clearAllMocks();
	api.adminGetUserUsageReport.mockResolvedValue({
		ok: true,
		data: {
			period: "30d",
			user: weeklyUser(),
			summary: {
				displayedTokens: 302500,
				uncachedInput: 300000,
				cachedInput: 0,
				cacheCreation: 0,
				output: 2500,
				turns: 3,
				providerReportedCostUsd: null,
			},
			models: [
				{
					provider: "openai",
					model: "gpt-5.5",
					displayedTokens: 302500,
					turns: 3,
				},
			],
			dailyModels: [
				{
					date: "2026-12-20",
					provider: "openai",
					model: "gpt-5.5",
					uncachedInput: 300000,
					cachedInput: 0,
					cacheCreation: 0,
					output: 2500,
					displayedTokens: 302500,
					turns: 3,
				},
			],
		},
	});
	api.adminSetUserLimit.mockResolvedValue({
		ok: true,
		data: { monthly_token_limit: 1000000, limit_period: "Daily" },
	});
	api.adminSetUserModelLimit.mockResolvedValue({
		ok: true,
		data: { monthly_token_limit: 50000 },
	});
	api.adminResetUserTokens.mockResolvedValue({
		ok: true,
		data: { user: "a@example.test", total_tokens: 0, month_tokens: 0, period_tokens: 0 },
	});
	mockConfirm.confirm.mockResolvedValue(true);
});

describe("UsageAdminPane, token limit dialog", () => {
	it("shows the limit and window as text with no inline inputs", async () => {
		const w = await mountWith([weeklyUser()]);
		expect(w.text()).toContain("1M · weekly");
		expect(w.text()).toContain("40k of 1M this week · 4%");
		expect(w.find("input.stub-input").exists()).toBe(false);
		expect(w.find(".stub-dialog").exists()).toBe(false);
	});

	it("the pencil opens a dialog; saving sends limit and window and updates the row", async () => {
		const w = await mountWith([weeklyUser()]);
		await editButtons(w)[0].trigger("click");
		expect(w.find(".stub-dialog h4").text()).toBe("Token limit · A");
		await w.find(".stub-dialog select.stub-select").setValue("Daily");
		await saveButton(w).trigger("click");
		await flushPromises();
		expect(api.adminSetUserLimit).toHaveBeenCalledWith("a@example.test", 1000000, "Daily");
		expect(w.find(".stub-dialog").exists()).toBe(false);
		expect(w.text()).toContain("1M · daily");
		expect(w.text()).toContain("0 of 1M today · 0%");
	});

	it("the user's name opens the full day-and-model usage report popup where model caps can also be edited", async () => {
		const w = await mountWith([weeklyUser()]);
		await w.get('button[aria-label="Open usage report for A"]').trigger("click");
		await flushPromises();
		expect(api.adminGetUserUsageReport).toHaveBeenCalledWith("a@example.test", "30d");
		const popup = w.get('[data-testid="user-usage-report-dialog"]');
		expect(popup.text()).toContain("2026-12-20");
		expect(popup.text()).toContain("gpt-5.5");
		expect(popup.text()).toContain("302.5k");
		for (const split of ["Input", "Output", "Cached"])
			expect(popup.text()).not.toContain(split);
		await popup.get('button[aria-label="Edit monthly limit for gpt-5.5"]').trigger("click");
		expect(w.findAll(".stub-dialog h4").map((h) => h.text())).toContain(
			"Monthly limit · gpt-5.5"
		);
		const dialogs = w.findAll(".stub-dialog");
		const limitDialog = dialogs[dialogs.length - 1];
		await limitDialog.find("input.stub-input").setValue("50000");
		await limitDialog
			.findAll("button.stub-button")
			.find((b) => b.text() === "Save")
			.trigger("click");
		await flushPromises();
		expect(api.adminSetUserModelLimit).toHaveBeenCalledWith(
			"a@example.test",
			"gpt-5.5",
			50000
		);
		expect(popup.text()).toContain("50k");
	});

	it("on a phone the report's day table has two columns with every value in them", async () => {
		window.matchMedia = () => ({
			matches: true,
			addEventListener() {},
			removeEventListener() {},
		});
		try {
			const w = await mountWith([weeklyUser()]);
			await w.get('button[aria-label="Open usage report for A"]').trigger("click");
			await flushPromises();
			const row = w
				.get('[data-testid="user-usage-report-dialog"]')
				.get('[data-testid="plain-row"]');
			expect(row.element.firstElementChild.children).toHaveLength(2);
			for (const text of ["gpt-5.5", "2026-12-20", "302.5k", "3 replies"])
				expect(row.text()).toContain(text);
		} finally {
			delete window.matchMedia;
		}
	});

	it("reset clears the month and the limit period but keeps the all-time total", async () => {
		const w = await mountWith([weeklyUser()]);
		await w.get('button[aria-label="Reset tokens for A"]').trigger("click");
		await flushPromises();
		const { message } = mockConfirm.confirm.mock.calls[0][0];
		expect(message).toContain("The all-time total and the usage history stay.");
		expect(message).not.toContain("all-time cap");
		expect(api.adminResetUserTokens).toHaveBeenCalledWith("a@example.test");
		expect(w.text()).toContain("0 of 1M this week · 0%");
	});

	it("a reset restarts an all-time cap, and the row still shows the all-time total", async () => {
		api.adminResetUserTokens.mockResolvedValueOnce({
			ok: true,
			data: { total_tokens: 510000, total_tokens_at_reset: 510000 },
		});
		const w = await mountWith([{ ...weeklyUser(), limit_period: "All time" }]);
		await w.get('button[aria-label="Reset tokens for A"]').trigger("click");
		await flushPromises();
		expect(mockConfirm.confirm.mock.calls[0][0].message).toContain(
			"Their all-time cap starts counting again from now."
		);
		expect(w.text()).toContain("0 of 1M since last reset · 0%");
		expect(w.text()).toContain("510k all time");
	});

	it("every control in the list is a control of its own, never inside another", async () => {
		const w = await mountWith([weeklyUser(), { ...weeklyUser(), user: "b@example.test" }]);
		expect(w.findAll('[data-testid="plain-row"]')).toHaveLength(2);
		expect(w.findAll("button button, a button, button a")).toHaveLength(0);
	});
});

describe("UsageAdminPane, Sync from agent", () => {
	it.each([
		[
			"agent_not_set",
			"Usage figures were not updated. This workspace has no assistant connected yet. Finish setup, then try again.",
		],
		[
			"sync_failed",
			"Usage figures were not updated. An error stopped the update. Try again. If it fails again, report the problem to support.",
		],
		[
			"gateway_unreachable",
			"Usage figures were not updated. The assistant could not be reached. Wait a minute, then try again.",
		],
	])("says what %s means instead of the code", async (reason, sentence) => {
		api.adminSyncUsage.mockResolvedValueOnce({ ok: false, reason });
		const w = await mountWith([weeklyUser()]);
		await w
			.findAll("button.stub-button")
			.find((b) => b.text() === "Sync from agent")
			.trigger("click");
		await flushPromises();
		expect(w.text()).toContain(sentence);
		expect(w.text()).not.toContain(reason);
	});
});

describe("TokenLimitDialog refusals", () => {
	it.each([
		["unknown_user", "This user was not found."],
		["invalid_period", "That limit period is not accepted."],
		["invalid_model", "That model is not available for usage limits."],
		["something_else", "The usage limit was not saved."],
	])("says what %s means instead of the code", async (reason, sentence) => {
		toast.error.mockClear();
		api.adminSetUserLimit.mockResolvedValueOnce({ ok: false, reason });
		const w = mount(TokenLimitDialog, {
			props: { modelValue: true, user: "a@example.test" },
		});
		await w.vm.save();
		expect(toast.error.mock.calls[0][0]).toContain(sentence);
		expect(toast.error.mock.calls[0][0]).not.toContain(reason);
	});
});
