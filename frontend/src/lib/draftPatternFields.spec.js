import { describe, it, expect } from "vitest";
import {
	keptPatternFields,
	patternFieldValues,
	patternFieldsPayload,
	splitRowKey,
	withPatternFields,
} from "./draftPatternFields";

const TERMS = { field: "payment_terms_template", value: "LRN Net 45" };
const PRICE = { field: "selling_price_list", value: "Wholesale" };
const fills = (over = {}) => ({
	doctype: "Sales Invoice",
	pattern_fills: [TERMS],
	pattern_suggestions: [PRICE],
	skipped: [],
	used: [],
	...over,
});
const action = (over = {}) => ({
	kind: "doc",
	verb: "create",
	doctype: "Sales Invoice",
	fields: [{ label: "Customer", value: "ABC" }],
	...over,
});
const added = (a) => a.fields.slice(1).map((f) => [f.fieldname, f.value]);

describe("draft pattern fields", () => {
	it("adds a kept auto fill as a field", () => {
		expect(added(withPatternFields(action(), fills()))).toEqual([
			["payment_terms_template", "LRN Net 45"],
		]);
	});

	it("labels an added field with the fill's label, else its fieldname", () => {
		const labelled = fills({ pattern_fills: [{ ...TERMS, label: "Payment Terms" }] });
		expect(withPatternFields(action(), labelled).fields[1].label).toBe("Payment Terms");
		expect(withPatternFields(action(), fills()).fields[1].label).toBe(
			"payment_terms_template"
		);
	});

	it("leaves a suggestion out until Use it, then adds it", () => {
		expect(
			added(withPatternFields(action(), fills({ used: ["selling_price_list"] })))
		).toEqual([
			["payment_terms_template", "LRN Net 45"],
			["selling_price_list", "Wholesale"],
		]);
	});

	it("drops a fill turned off with Don't fill", () => {
		const a = action();
		expect(withPatternFields(a, fills({ skipped: ["payment_terms_template"] }))).toBe(a);
	});

	it("never replaces a field the agent proposed (by label or fieldname)", () => {
		for (const f of [
			{ label: "Payment Terms Template", value: "Net 30" },
			{ label: "Terms", fieldname: "payment_terms_template", value: "Net 30" },
		]) {
			const a = action({ fields: [{ label: "Customer", value: "ABC" }, f] });
			expect(withPatternFields(a, fills())).toBe(a);
		}
	});

	it("never touches an update, another doctype or a draft with no fills", () => {
		const upd = action({ verb: "update" });
		expect(withPatternFields(upd, fills())).toBe(upd);
		const so = action({ doctype: "Sales Order" });
		expect(withPatternFields(so, fills())).toBe(so);
		const a = action();
		expect(withPatternFields(a, null)).toBe(a);
	});

	it("sends what the draft shows as pattern_fields", () => {
		expect(keptPatternFields(fills({ used: ["selling_price_list"] }))).toEqual([
			"payment_terms_template",
			"selling_price_list",
		]);
		expect(keptPatternFields(fills({ skipped: ["payment_terms_template"] }))).toEqual([]);
		expect(keptPatternFields(null)).toEqual([]);
		expect(patternFieldValues(fills(), null)).toEqual([]);
	});

	it("does not change the agent's action object", () => {
		const a = action();
		withPatternFields(a, fills());
		expect(a.fields.length).toBe(1);
	});

	it("replaces a value the agent copied when the fill says so, by fieldname or label", () => {
		const copied = { ...TERMS, label: "Payment Terms", replaces: "Net 30" };
		for (const f of [
			{ fieldname: "payment_terms_template", value: "Net 30" },
			{ label: "Payment Terms", value: "Net 30" },
		]) {
			const out = withPatternFields(
				action({ fields: [{ label: "Customer", value: "ABC" }, f] }),
				fills({ pattern_fills: [copied] })
			);
			expect(out.fields[1].value).toBe("LRN Net 45");
		}
	});

	it("replacing the terms drops the agent's due date and schedule", () => {
		const out = withPatternFields(
			action({
				fields: [
					{ label: "Customer", value: "ABC" },
					{ fieldname: "payment_terms_template", value: "Net 30" },
					{ label: "Due Date", value: "2027-01-17" },
				],
				values: { due_date: "2027-01-17", payment_schedule: [] },
			}),
			fills({ pattern_fills: [{ ...TERMS, replaces: "Net 30", drop_due_date: true }] })
		);
		expect(out.fields.map((f) => f.label || f.fieldname)).toEqual([
			"Customer",
			"payment_terms_template",
		]);
		expect(out.values).toEqual({});
	});

	it("keeps a due date someone chose: the server sets no drop_due_date", () => {
		const out = withPatternFields(
			action({
				fields: [
					{ fieldname: "payment_terms_template", value: "Net 30" },
					{ label: "Due Date", value: "2027-01-17" },
				],
				values: { due_date: "2027-01-17" },
			}),
			fills({ pattern_fills: [{ ...TERMS, replaces: "Net 30" }] })
		);
		expect(out.fields.map((f) => f.label || f.fieldname)).toEqual([
			"payment_terms_template",
			"Due Date",
		]);
		expect(out.values.due_date).toBe("2027-01-17");
	});

	it("a value in `values` is replaced there too", () => {
		const out = withPatternFields(
			action({ values: { payment_terms_template: "Net 30" } }),
			fills({ pattern_fills: [{ ...TERMS, replaces: "Net 30" }] })
		);
		expect(out.values.payment_terms_template).toBe("LRN Net 45");
		expect(out.fields).toHaveLength(1);
	});

	it("writes an item-row fill into its row, without touching the agent's rows", () => {
		const rows = [
			{ item_code: "A", qty: 1 },
			{ item_code: "B", qty: 2 },
		];
		const a = action({ tables: [{ fieldname: "items", rows }] });
		const out = withPatternFields(
			a,
			fills({
				pattern_fills: [{ field: "items.1.warehouse", value: "Stores - JT" }],
				pattern_suggestions: [],
			})
		);
		expect(out.tables[0].rows[1].warehouse).toBe("Stores - JT");
		expect(out.tables[0].rows[0].warehouse).toBeUndefined();
		expect(rows[1].warehouse).toBeUndefined();
	});

	it("a row fill for a row that is not there changes nothing", () => {
		const a = action({ tables: [{ fieldname: "items", rows: [{ item_code: "A" }] }] });
		const f = fills({
			pattern_fills: [{ field: "items.4.warehouse", value: "W" }],
			pattern_suggestions: [],
		});
		expect(withPatternFields(a, f)).toBe(a);
	});

	it("splits row keys", () => {
		expect(splitRowKey("items.0.warehouse")).toEqual({
			table: "items",
			idx: 0,
			field: "warehouse",
		});
		expect(splitRowKey("payment_terms_template")).toBeNull();
		expect(splitRowKey("items.x.warehouse")).toBeNull();
	});
});

describe("values already in the draft", () => {
	const fills = {
		doctype: "Sales Invoice",
		pattern_fills: [],
		pattern_matches: [
			{ field: "payment_terms_template", value: "Net 30", drop_due_date: true },
		],
		skipped: [],
		used: [],
	};
	const action = {
		verb: "create",
		doctype: "Sales Invoice",
		fields: [{ label: "Due Date", fieldname: "due_date", value: "2020-01-31" }],
	};

	it("sends matched fields on Create so a change is counted", () => {
		expect(keptPatternFields(fills)).toEqual(["payment_terms_template"]);
	});

	it("drops a copied due date when the matched terms say so", () => {
		expect(withPatternFields(action, fills).fields).toEqual([]);
	});
});

describe("patternFieldsPayload", () => {
	const fills = {
		doctype: "Sales Invoice",
		pattern_fills: [
			{ field: "payment_terms_template", value: "Net 30", pattern: "JLP-1" },
			{ field: "items.0.warehouse", value: "Stores", pattern: "JLP-2" },
		],
		pattern_suggestions: [{ field: "selling_price_list", value: "Retail", pattern: "JLP-3" }],
		pattern_matches: [{ field: "letter_head", value: "Main", pattern: "JLP-4" }],
		skipped: ["items.0.warehouse"],
		used: ["selling_price_list"],
	};
	const action = { verb: "create", doctype: "Sales Invoice" };

	it("sends field, pattern and value for every kept, used and matched fill", () => {
		expect(patternFieldsPayload(fills, action)).toEqual([
			{ field: "payment_terms_template", value: "Net 30", pattern: "JLP-1" },
			{ field: "selling_price_list", value: "Retail", pattern: "JLP-3" },
			{ field: "letter_head", value: "Main", pattern: "JLP-4" },
		]);
	});

	it("sends nothing when the fills have not arrived, or for another doctype or an update", () => {
		expect(patternFieldsPayload(null, action)).toEqual([]);
		expect(patternFieldsPayload(fills, { ...action, doctype: "Sales Order" })).toEqual([]);
		expect(patternFieldsPayload(fills, { ...action, verb: "update" })).toEqual([]);
	});
});
