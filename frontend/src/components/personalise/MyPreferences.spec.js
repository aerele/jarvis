import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * Personalise > My Preferences: lists the user's saved presentation preferences,
 * Remove greys the row out with an inline Undo, Undo makes it active again.
 */

vi.mock("frappe-ui", () => ({
	ListView: {
		name: "ListView",
		props: ["columns", "rows", "rowKey", "options"],
		template: `<div class="stub-list"><div v-for="row in rows" :key="row[rowKey]" class="stub-row"><div v-for="c in columns" :key="c.key"><slot name="cell" :column="c" :row="row" :item="row[c.key]" /></div></div></div>`,
	},
	ListHeader: { name: "ListHeader", template: "<div />" },
	ListHeaderItem: { name: "ListHeaderItem", props: ["item"], template: "<div />" },
	ListRows: { name: "ListRows", template: "<div />" },
	Button: {
		name: "Button",
		props: ["label", "variant", "iconLeft", "loading", "theme"],
		emits: ["click"],
		template: `<button class="stub-button" @click="$emit('click', $event)">{{ label }}</button>`,
	},
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: `<i class="stub-icon" />` },
	Switch: {
		name: "Switch",
		props: ["modelValue", "disabled", "size"],
		emits: ["update:modelValue"],
		template: `<input type="checkbox" class="stub-switch" :checked="modelValue" @change="$emit('update:modelValue', $event.target.checked)" />`,
	},
	toast: { error: vi.fn() },
}));

vi.mock("@/utils/datetime", () => ({
	timeAgo: (d) => (d ? "a while ago" : ""),
	exactDate: (d) => String(d || ""),
}));
vi.mock("@/branding", () => ({ brand: { agentName: "Jarvis" } }));
vi.mock("@/lib/errors", () => ({ errHtml: (e) => String(e) }));
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<span />" } }));

const api = vi.hoisted(() => ({
	listMyPreferences: vi.fn(),
	removePreference: vi.fn(),
	restorePreference: vi.fn(),
	setSuggestPreferences: vi.fn(),
}));
vi.mock("@/api/preferences", () => api);

import MyPreferences from "./MyPreferences.vue";

const PDF = {
	name: "p1",
	pref_type: "report_format",
	type_label: "Report format",
	value: "pdf",
	value_label: "PDF",
	statement: "Report format: PDF",
	description: "Reports and exports come as PDF files.",
	source_label: "Saved from a chat suggestion",
	saved_at: "2026-11-27 10:00:00",
};

function buttons(w, label) {
	return w.findAll(".stub-button").filter((b) => b.text() === label);
}

describe("MyPreferences", () => {
	beforeEach(() => {
		vi.clearAllMocks();
	});

	it("shows an empty state when there are no preferences", async () => {
		api.listMyPreferences.mockResolvedValue({ preferences: [] });
		const w = mount(MyPreferences);
		await flushPromises();
		expect(w.text()).toContain("No preferences yet");
	});

	it("lists preferences with their type and value", async () => {
		api.listMyPreferences.mockResolvedValue({ preferences: [PDF] });
		const w = mount(MyPreferences);
		await flushPromises();
		expect(w.text()).toContain("Report format: PDF");
		expect(w.text()).toContain("Reports and exports come as PDF files.");
		expect(w.text()).toContain("Saved from a chat suggestion");
		expect(buttons(w, "Remove")).toHaveLength(1);
	});

	it("Remove greys the row out and offers Undo, which restores it", async () => {
		api.listMyPreferences.mockResolvedValue({ preferences: [{ ...PDF }] });
		api.removePreference.mockResolvedValue({ ok: true });
		api.restorePreference.mockResolvedValue({ ok: true, name: "p2" });
		const w = mount(MyPreferences);
		await flushPromises();

		await buttons(w, "Remove")[0].trigger("click");
		await flushPromises();
		expect(api.removePreference).toHaveBeenCalledWith("p1");
		expect(buttons(w, "Remove")).toHaveLength(0);
		expect(buttons(w, "Undo")).toHaveLength(1);

		await buttons(w, "Undo")[0].trigger("click");
		await flushPromises();
		expect(api.restorePreference).toHaveBeenCalledWith("p1");
		expect(buttons(w, "Remove")).toHaveLength(1);

		// A second Remove targets the freshly restored row.
		await buttons(w, "Remove")[0].trigger("click");
		await flushPromises();
		expect(api.removePreference).toHaveBeenLastCalledWith("p2");
	});

	it("the Suggest switch reflects and saves my choice", async () => {
		api.listMyPreferences.mockResolvedValue({ preferences: [], suggest_preferences: false });
		api.setSuggestPreferences.mockResolvedValue({ ok: true, suggest_preferences: true });
		const w = mount(MyPreferences);
		await flushPromises();
		const sw = w.find(".stub-switch");
		expect(sw.element.checked).toBe(false);
		await sw.setValue(true);
		await flushPromises();
		expect(api.setSuggestPreferences).toHaveBeenCalledWith(1);
		expect(sw.element.checked).toBe(true);
	});

	it("is greyed out when the admin turned it off", async () => {
		api.listMyPreferences.mockResolvedValue({
			preferences: [],
			suggest_preferences: true,
			suggestions_site_enabled: false,
		});
		const w = mount(MyPreferences);
		await flushPromises();
		expect(w.text()).toContain("Turned off by your admin");
		expect(w.find(".stub-switch").element.checked).toBe(false);
	});
});
