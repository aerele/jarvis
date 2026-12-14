import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The "filled from a pattern" block on a create card: lists auto-filled values with a
 * summary line, offers Save as default (inline confirm) only when allowed, and
 * turns a suggest-only value into a request for Jarvis.
 */

vi.mock("frappe-ui", () => ({
	FeatherIcon: { props: ["name"], template: '<i class="feather" :data-icon="name" />' },
	Button: {
		inheritAttrs: false,
		props: ["label", "disabled", "loading", "variant", "size", "icon", "route"],
		emits: ["click"],
		template:
			'<button v-bind="$attrs" :aria-label="label" :disabled="disabled || loading" @click="$emit(\'click\')">{{ label }}</button>',
	},
}));
const api = vi.hoisted(() => ({ savePatternDefault: vi.fn() }));
vi.mock("@/api/draftFills", () => api);

import PatternFillsNote from "./PatternFillsNote.vue";

const FILL = {
	field: "payment_terms_template",
	label: "Payment Terms",
	value: "LRN Net 45",
	evidence: "Used on 30 of the last 30 invoices for ABC",
	pattern: "JLP-1",
	strong: false,
	can_save_default: true,
	master: { doctype: "Customer", name: "ABC", field: "payment_terms" },
};
const SUGGEST = {
	field: "selling_price_list",
	label: "Price List",
	value: "Wholesale",
	evidence: "Used on 30 of the last 30 invoices for ABC",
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

	it("shows a matched value with its evidence and Save as default, but no summary or toggle", async () => {
		const w = mount(PatternFillsNote, {
			props: { card: { pattern_matches: [FILL] }, skipped: [] },
		});
		expect(w.text()).toContain("Payment Terms: LRN Net 45");
		expect(w.text()).toContain("Used on 30 of the last 30 invoices for ABC");
		expect(w.text()).not.toContain("auto-filled");
		expect(w.find('[data-icon="zap"]').exists()).toBe(true);
		expect(w.text()).toContain("From pattern");
		expect(btn(w, "Don't fill")).toBeUndefined();
		await btn(w, "Save as default").trigger("click");
		await btn(w, "Confirm").trigger("click");
		await flushPromises();
		expect(api.savePatternDefault).toHaveBeenCalledWith("JLP-1");
	});

	it("on the in-chat draft, Use it chooses the suggestion here and can be undone", async () => {
		const sender = vi.fn();
		const w = mount(PatternFillsNote, {
			props: { card: { pattern_suggestions: [SUGGEST] }, skipped: [], used: [] },
			global: { provide: { jvSendToJarvis: sender } },
		});
		await btn(w, "Use it").trigger("click");
		expect(w.emitted("use")[0]).toEqual(["selling_price_list", true]);
		expect(sender).not.toHaveBeenCalled();
		await w.setProps({ used: ["selling_price_list"] });
		expect(w.text()).toContain("Will be used");
		await btn(w, "Undo").trigger("click");
		expect(w.emitted("use")[1]).toEqual(["selling_price_list", false]);
	});

	it("shows the filled value, its evidence and the summary line", () => {
		const w = mount(PatternFillsNote, { props: { card: { pattern_fills: [FILL] } } });
		expect(w.text()).toContain("1 value was auto-filled from past documents");
		expect(w.text()).toContain("Payment Terms: LRN Net 45");
		expect(w.text()).toContain("Used on 30 of the last 30 invoices for ABC");
		expect(w.text()).not.toContain("from pattern");
		expect(w.text()).not.toMatch(/[⚡💡]/u);
		expect(w.find('[data-icon="zap"]').exists()).toBe(true);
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
		expect(w.text()).toContain("Suggested Price List: Wholesale");
		expect(w.find('[data-icon="info"]').exists()).toBe(true);
		expect(w.text()).not.toMatch(/[⚡💡]/u);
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
		expect(sent).toHaveBeenCalledWith(
			'Use Price List "Wholesale" for this Sales Order.',
			null,
		);
		expect(w.emitted("say")).toBeFalsy();
	});

	it("Use it passes this note's own token, not some other card's", async () => {
		const sent = vi.fn();
		const w = mount(PatternFillsNote, {
			props: {
				card: { doctype: "Sales Order", pattern_suggestions: [SUGGEST] },
				token: "this-cards-token",
			},
			global: { provide: { jvSendToJarvis: sent } },
		});
		await btn(w, "Use it").trigger("click");
		expect(sent).toHaveBeenCalledWith(
			'Use Price List "Wholesale" for this Sales Order.',
			"this-cards-token",
		);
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

	it("says which copied value a fill replaced, and which one a suggestion would replace", () => {
		const w = mount(PatternFillsNote, {
			props: {
				card: {
					pattern_fills: [{ ...FILL, replaces: "Net 30" }],
					pattern_suggestions: [{ ...SUGGEST, replaces: "Standard Selling" }],
				},
			},
		});
		expect(w.text()).toContain("(replaces Net 30)");
		expect(w.text()).toContain("(instead of Standard Selling)");
	});

	it("shows one row per item row, even when one pattern fills them all", () => {
		const row = (i) => ({
			...FILL,
			field: `items.${i}.warehouse`,
			label: `Warehouse (row ${i + 1})`,
			value: "Stores",
			master: null,
			can_save_default: false,
		});
		const w = mount(PatternFillsNote, {
			props: { card: { pattern_fills: [row(0), row(1)] } },
		});
		expect(w.text()).toContain("Warehouse (row 1)");
		expect(w.text()).toContain("Warehouse (row 2)");
	});

	it("labels copied values apart from pattern values", () => {
		const copied = { source: "SINV-0042", doctype: "Sales Invoice", fields: ["Rate (row 1)"] };
		const w = mount(PatternFillsNote, { props: { card: { copied_from: copied } } });
		expect(w.text()).toContain("Copied from last Sales Invoice SINV-0042");
		expect(w.text()).toContain("Rate (row 1)");
		expect(w.text()).not.toContain("From pattern");
	});

	it("says what Don't fill keeps for a replaced value", () => {
		const fill = { ...FILL, replaces: "Net 15", copied_from: "SINV-0042" };
		const w = mount(PatternFillsNote, {
			props: { card: { pattern_fills: [fill] }, skipped: [fill.field] },
		});
		expect(w.text()).toContain("(replaces Net 15 from SINV-0042)");
		expect(w.text()).toContain("Will keep Net 15");
	});

	it("shows Save as default on a suggested row when allowed", async () => {
		api.savePatternDefault.mockResolvedValue({ ok: true });
		const sug = {
			field: "selling_price_list",
			label: "Price List",
			value: "Wholesale",
			evidence: "Used on 30 of the last 30 invoices for ABC",
			pattern: "JLP-2",
			can_save_default: true,
			master: { doctype: "Customer", name: "ABC", field: "default_price_list" },
		};
		const w = mount(PatternFillsNote, {
			props: { card: { doctype: "Sales Invoice", pattern_suggestions: [sug] } },
		});
		await btn(w, "Save as default").trigger("click");
		expect(w.text()).toContain("Set as default on Customer ABC?");
		await btn(w, "Confirm").trigger("click");
		await flushPromises();
		expect(api.savePatternDefault).toHaveBeenCalledWith(sug.pattern);
		expect(w.text()).toContain("Saved as default");
	});
});
