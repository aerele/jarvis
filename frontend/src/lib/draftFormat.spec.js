import { describe, expect, it } from "vitest";
import { currencyOf, money } from "./draftFormat.js";
import { isFieldMissing } from "./draftApply.js";
import { fieldReview, missingCount } from "./draftReview.js";
import { draftCardView } from "./draftCardView.js";

const payment = (extra = {}) => ({
	draft: {
		verb: "create",
		doctype: "Payment Entry",
		name: "",
		title: "New Payment Entry",
		currency: "INR",
		values: {
			payment_type: "Receive",
			party: "Maruti Hardware",
			party_type: "Customer",
			paid_amount: 76000,
			paid_to: "Cash - ATD",
			references: [
				{ reference_doctype: "Sales Invoice", reference_name: "ACC-SINV-2026-00014" },
			],
		},
		...extra,
	},
	rows: [
		{ label: "Payment Type", value: "Receive" },
		{
			label: "Posting Date",
			value: "2026-12-16",
			fieldname: "posting_date",
			fieldtype: "Date",
		},
		{
			label: "Party",
			value: "Maruti Hardware",
			fieldname: "party",
			fieldtype: "Dynamic Link",
			options: "party_type",
		},
		{
			label: "Paid Amount",
			value: "76000",
			fieldname: "paid_amount",
			fieldtype: "Currency",
			options: "paid_from_account_currency",
		},
		{
			label: "Reference",
			value: "ACC-SINV-2026-00014",
			fieldname: "reference_no",
			fieldtype: "Data",
		},
	],
	tables: [
		{
			label: "Items",
			columns: ["Item", "Qty", "Rate"],
			fieldtypes: ["Link", "Float", "Currency"],
			count: 1,
			rows: [{ cells: ["Bolt", "2", "1500"] }],
		},
	],
});

describe("money and dates", () => {
	it("writes INR with Indian grouping and a space after the symbol", () => {
		expect(money("76000", "INR")).toBe("₹ 76,000.00");
		expect(money(472780, "INR")).toBe("₹ 4,72,780.00");
	});
	it("leaves text that is not a number alone", () => {
		expect(money("n/a", "INR")).toBe("n/a");
	});
	it("takes the currency from the record's own currency field before the fallback", () => {
		const f = { fieldtype: "Currency", currency_field: "currency" };
		expect(currencyOf(f, { currency: "USD" }, "INR")).toBe("USD");
		expect(currencyOf(f, { currency: "" }, "INR")).toBe("INR");
	});
});

describe("a required field ERPNext fills on save", () => {
	const series = { fieldname: "naming_series", reqd: 1, fills_on_save: true, value: "" };
	it("is not missing, and not counted against Create", () => {
		expect(isFieldMissing(series)).toBe(false);
		expect(missingCount({ fields: [series], tables: [] })).toBe(0);
		expect(fieldReview(series).setOnSave).toBe(true);
	});
	it("is missing again once a failed create named it", () => {
		expect(isFieldMissing({ ...series, serverMissing: true })).toBe(true);
	});
	it("stays missing when it has no default at all", () => {
		expect(isFieldMissing({ fieldname: "paid_from", reqd: 1, value: "" })).toBe(true);
	});
});

describe("Review values", () => {
	it("shows money in the record currency and a date in words", () => {
		const m = fieldReview(
			{ fieldname: "a", fieldtype: "Currency", value: "76000", control: "number" },
			false,
			{ currency: "INR" }
		);
		expect(m.value).toBe("₹ 76,000.00");
		const d = fieldReview({
			fieldname: "d",
			fieldtype: "Date",
			control: "date",
			value: "2026-12-16",
		});
		expect(d.value).toBe("16 Dec 2026");
	});
	it("makes a Dynamic Link value a record link to the DocType its controlling field holds", () => {
		const r = fieldReview(
			{
				fieldname: "party",
				fieldtype: "Dynamic Link",
				options: "party_type",
				value: "Maruti Hardware",
			},
			false,
			{ values: { party_type: "Customer" } }
		);
		expect(r.href).toBe("/app/customer/Maruti%20Hardware");
	});
});

describe("the draft card", () => {
	const view = draftCardView(payment(), { surface: "desktop" });
	it("says what Create does, not that nothing is saved", () => {
		expect(view.summary).toBe("Receive ₹ 76,000.00 from Maruti Hardware into Cash - ATD");
	});
	it("names other DocTypes by party and total", () => {
		const v = draftCardView(
			{
				draft: {
					verb: "create",
					doctype: "Sales Invoice",
					values: { customer: "Maruti Hardware", grand_total: 472780 },
					currency: "INR",
				},
				rows: [],
			},
			{}
		);
		expect(v.summary).toBe("Create Sales Invoice for Maruti Hardware · ₹ 4,72,780.00");
	});
	it("shows date, money, party and reference as the field is", () => {
		const by = Object.fromEntries(view.rows.map((r) => [r.label, r]));
		expect(by["Posting Date"].value).toBe("16 Dec 2026");
		expect(by["Paid Amount"].value).toBe("₹ 76,000.00");
		expect(by.Party.href).toBe("/app/customer/Maruti%20Hardware");
		expect(by.Reference.href).toBe("/app/sales-invoice/ACC-SINV-2026-00014");
	});
	it("right-aligns number columns and writes rate as money", () => {
		const t = view.tables[0];
		expect(t.numeric).toEqual([false, true, true]);
		expect(t.rows[0]).toEqual(["Bolt", "2", "₹ 1,500.00"]);
	});
});

describe("card summary currency", () => {
	// Break: a card with no default currency writes "Receive 76,000.00 ..." with no rupee sign.
	it("keeps the currency symbol when draft.currency is empty but the record holds one", () => {
		const c = payment({ currency: "" });
		c.draft.values.paid_to_account_currency = "INR";
		const view = draftCardView(c, { surface: "desktop" });
		expect(view.summary).toBe("Receive ₹ 76,000.00 from Maruti Hardware into Cash - ATD");
		// Break: the key field reads "76,000.00" while the summary above it has the symbol.
		expect(view.rows.find((r) => r.label === "Paid Amount").value).toBe("₹ 76,000.00");
	});
});
