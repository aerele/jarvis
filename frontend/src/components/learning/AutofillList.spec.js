import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/** Review tab > Auto-filling: lists patterns with counts and state; Turn off / Turn on. */

vi.mock("frappe-ui", () => ({
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: "<i />" },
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
		props: ["label", "variant", "loading"],
		emits: ["click"],
		template: `<button class="stub-button" @click="$emit('click', $event)">{{ label }}</button>`,
	},
	Badge: {
		name: "Badge",
		props: ["label", "theme"],
		template: `<span class="badge">{{ label }}</span>`,
	},
	toast: { error: vi.fn() },
}));
vi.mock("@/branding", () => ({ brand: { agentName: "Jarvis" } }));
vi.mock("@/lib/errors", () => ({ errHtml: (e) => String(e) }));
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<span />" } }));

const api = vi.hoisted(() => ({ listAutofillPatterns: vi.fn(), setPatternAutofill: vi.fn() }));
vi.mock("@/api/learning", () => api);

import AutofillList from "./AutofillList.vue";

const ROW = {
	name: "JLP-9",
	for: "LRN Wholesale Traders",
	for_kind: "Customer",
	field: "Payment Terms",
	value: "LRN Net 45",
	mode: "auto",
	evidence: "30 of 30",
	strong: false,
	state: "on",
	filled: 12,
	kept: 11,
	changed: 1,
	applies_to:
		"When anyone creates a Sales Invoice or Sales Order for customer LRN Wholesale Traders, Payment Terms is filled with LRN Net 45.",
	how: "Filled in automatically, with a note that says how often it was used. People can change it before saving.",
	learned_from: "Learned from 30 of 30 past Sales Invoices in the last 18 months.",
};

function btn(w, text) {
	return w.findAll(".stub-button").find((b) => b.text() === text);
}

describe("AutofillList", () => {
	beforeEach(() => vi.clearAllMocks());

	it("shows an empty state", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [] });
		const w = mount(AutofillList);
		await flushPromises();
		expect(w.text()).toContain("Nothing is auto-filling yet");
	});

	it("lists a pattern with its counts and state", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [ROW] });
		const w = mount(AutofillList);
		await flushPromises();
		expect(w.text()).toContain("LRN Wholesale Traders");
		expect(w.text()).toContain("Payment Terms → LRN Net 45");
		expect(w.text()).toContain("When anyone creates a Sales Invoice or Sales Order");
		expect(w.text()).toContain("30 of 30");
		expect(w.text()).toContain("12 used · 11 kept · 1 changed");
		expect(w.text()).toContain("Filling");
	});

	it("Turn off, then Turn on", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [{ ...ROW }] });
		api.setPatternAutofill.mockResolvedValue({ ok: true });
		const w = mount(AutofillList);
		await flushPromises();
		await btn(w, "Turn off").trigger("click");
		await flushPromises();
		expect(api.setPatternAutofill).toHaveBeenLastCalledWith("JLP-9", false);
		expect(w.text()).toContain("Turned off");
		await btn(w, "Turn on").trigger("click");
		await flushPromises();
		expect(api.setPatternAutofill).toHaveBeenLastCalledWith("JLP-9", true);
		expect(w.text()).toContain("Filling");
	});

	it("a failed toggle leaves the row's state alone and reports the error", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [{ ...ROW }] });
		api.setPatternAutofill.mockRejectedValue(new Error("network down"));
		const { toast } = await import("frappe-ui");
		const w = mount(AutofillList);
		await flushPromises();
		await btn(w, "Turn off").trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith("Error: network down");
		expect(w.text()).toContain("Filling"); // unchanged: the toggle never took effect
		expect(w.text()).not.toContain("Turned off");
	});

	it("a forgotten pattern offers Turn on", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [{ ...ROW, state: "forgotten" }] });
		const w = mount(AutofillList);
		await flushPromises();
		expect(w.text()).toContain("Dropped: people changed it");
		expect(btn(w, "Turn on")).toBeTruthy();
	});

	it("a stale pattern has no Turn on (it would skip review), only Turn off", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [{ ...ROW, state: "stale" }] });
		api.setPatternAutofill.mockResolvedValue({ ok: true, on: false, state: "off" });
		const w = mount(AutofillList);
		await flushPromises();
		expect(w.text()).toContain("Paused: waiting for review");
		expect(btn(w, "Turn on")).toBeFalsy();
		await btn(w, "Turn off").trigger("click");
		await flushPromises();
		expect(api.setPatternAutofill).toHaveBeenLastCalledWith("JLP-9", false);
		expect(w.text()).toContain("Turned off");
	});

	it("Turn on of a turned-off stale pattern shows the server's stale state", async () => {
		api.listAutofillPatterns.mockResolvedValue({ rows: [{ ...ROW, state: "off" }] });
		api.setPatternAutofill.mockResolvedValue({ ok: true, on: true, state: "stale" });
		const w = mount(AutofillList);
		await flushPromises();
		await btn(w, "Turn on").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("Paused: waiting for review");
	});
});
