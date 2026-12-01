import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The "From pattern" block on a create card: lists auto-filled values with a
 * summary line, offers Save as default (inline confirm) only when allowed, and
 * turns a suggest-only value into a request for Jarvis.
 */

const api = vi.hoisted(() => ({ savePatternDefault: vi.fn() }));
vi.mock("@/api/draftFills", () => api);

import PatternFillsNote from "./PatternFillsNote.vue";

const FILL = {
	field: "payment_terms_template",
	label: "Payment Terms",
	value: "LRN Net 45",
	evidence: "30 of 30 invoices",
	pattern: "JLP-1",
	strong: false,
	can_save_default: true,
	master: { doctype: "Customer", name: "ABC", field: "payment_terms" },
};
const SUGGEST = {
	field: "selling_price_list",
	label: "Price List",
	value: "Wholesale",
	evidence: "30 of 30 invoices",
	pattern: "JLP-2",
	strong: false,
	can_save_default: true,
	master: { doctype: "Customer", name: "ABC", field: "default_price_list" },
};

function btn(w, text) {
	return w.findAll("button").find((b) => b.text() === text);
}

describe("PatternFillsNote", () => {
	beforeEach(() => vi.clearAllMocks());

	it("renders nothing without fills", () => {
		const w = mount(PatternFillsNote, { props: { card: { kind: "create" } } });
		expect(w.find(".pfn").exists()).toBe(false);
	});

	it("shows the filled value, its evidence and the summary line", () => {
		const w = mount(PatternFillsNote, { props: { card: { pattern_fills: [FILL] } } });
		expect(w.text()).toContain("1 value was auto-filled from past documents");
		expect(w.text()).toContain("Payment Terms: LRN Net 45");
		expect(w.text()).toContain("30 of 30 invoices");
	});

	it("Save as default asks first, then saves", async () => {
		api.savePatternDefault.mockResolvedValue({ ok: true });
		const w = mount(PatternFillsNote, { props: { card: { pattern_fills: [FILL] } } });
		await btn(w, "Save as default").trigger("click");
		expect(w.text()).toContain("Set as default on Customer ABC?");
		expect(api.savePatternDefault).not.toHaveBeenCalled();
		await btn(w, "Confirm").trigger("click");
		await flushPromises();
		expect(api.savePatternDefault).toHaveBeenCalledWith("JLP-1");
		expect(w.text()).toContain("Saved as default");
	});

	it("Cancel backs out without saving", async () => {
		const w = mount(PatternFillsNote, { props: { card: { pattern_fills: [FILL] } } });
		await btn(w, "Save as default").trigger("click");
		await btn(w, "Cancel").trigger("click");
		expect(btn(w, "Save as default")).toBeTruthy();
		expect(api.savePatternDefault).not.toHaveBeenCalled();
	});

	it("shows the server's refusal", async () => {
		api.savePatternDefault.mockRejectedValue({
			messages: ["Customer ABC already has a default."],
		});
		const w = mount(PatternFillsNote, { props: { card: { pattern_fills: [FILL] } } });
		await btn(w, "Save as default").trigger("click");
		await btn(w, "Confirm").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("already has a default");
	});

	it("hides Save as default when the user cannot edit the record", () => {
		const w = mount(PatternFillsNote, {
			props: { card: { pattern_fills: [{ ...FILL, can_save_default: false }] } },
		});
		expect(btn(w, "Save as default")).toBeFalsy();
	});

	it("a suggestion is not filled; Use it asks Jarvis", async () => {
		const w = mount(PatternFillsNote, {
			props: { card: { doctype: "Sales Invoice", pattern_suggestions: [SUGGEST] } },
		});
		expect(w.text()).not.toContain("auto-filled");
		expect(w.text()).toContain("Usually Price List: Wholesale");
		await btn(w, "Use it").trigger("click");
		expect(w.emitted("say")[0]).toEqual([
			'Use Price List "Wholesale" for this Sales Invoice.',
		]);
	});

	it("Use it goes through the host's provided sender when there is one", async () => {
		const sent = vi.fn();
		const w = mount(PatternFillsNote, {
			props: { card: { doctype: "Sales Order", pattern_suggestions: [SUGGEST] } },
			global: { provide: { jvSendToJarvis: sent } },
		});
		await btn(w, "Use it").trigger("click");
		expect(sent).toHaveBeenCalledWith('Use Price List "Wholesale" for this Sales Order.');
		expect(w.emitted("say")).toBeFalsy();
	});
	it("the sealed confirm card has no Don't fill toggle", () => {
		const w = mount(PatternFillsNote, { props: { card: { pattern_fills: [FILL] } } });
		expect(btn(w, "Don't fill")).toBeUndefined();
	});

	it("the in-chat draft can turn a fill off and back on", async () => {
		const w = mount(PatternFillsNote, {
			props: { card: { pattern_fills: [FILL] }, skipped: [] },
		});
		await btn(w, "Don't fill").trigger("click");
		expect(w.emitted("skip")[0]).toEqual(["payment_terms_template", true]);

		await w.setProps({ skipped: ["payment_terms_template"] });
		expect(w.text()).toContain("Will stay blank");
		expect(w.find(".pfn-skipped").exists()).toBe(true);
		expect(btn(w, "Save as default")).toBeUndefined();
		await btn(w, "Fill it").trigger("click");
		expect(w.emitted("skip")[1]).toEqual(["payment_terms_template", false]);
	});
});
