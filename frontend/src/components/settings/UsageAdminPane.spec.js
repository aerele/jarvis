import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The per-user token cap is edited in a dialog (Limit + Window), never inline:
 * the row reads as text with a pencil, and the per-model rows get the same
 * pencil for their monthly cap.
 */

vi.mock("frappe-ui", () => ({
	Badge: {
		name: "Badge",
		props: ["label", "theme", "variant", "size"],
		template: `<span class="stub-badge">{{ label }}</span>`,
	},
	Button: {
		name: "Button",
		props: ["label", "variant", "iconLeft", "icon", "loading", "disabled", "size", "tooltip"],
		emits: ["click"],
		template: `<button class="stub-button" :data-icon="icon" :disabled="disabled" @click="$emit('click')">{{ label }}</button>`,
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

	it("clicking a user row opens the full day-and-model usage report popup where model caps can also be edited", async () => {
		const w = await mountWith([weeklyUser()]);
		await w.get('button[aria-label="Open usage report for A"]').trigger("click");
		await flushPromises();
		expect(api.adminGetUserUsageReport).toHaveBeenCalledWith("a@example.test", "30d");
		const popup = w.get('[data-testid="user-usage-report-dialog"]');
		expect(popup.text()).toContain("2026-12-20");
		expect(popup.text()).toContain("gpt-5.5");
		expect(popup.text()).toContain("302.5k");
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

	it("reset tokens button confirms, resets quota counters to 0, and refreshes the row", async () => {
		const w = await mountWith([weeklyUser()]);
		await w.get('button[aria-label="Reset tokens for A"]').trigger("click");
		await flushPromises();
		expect(mockConfirm.confirm).toHaveBeenCalled();
		expect(api.adminResetUserTokens).toHaveBeenCalledWith("a@example.test");
		expect(w.text()).toContain("0 of 1M this week · 0%");
	});
});
