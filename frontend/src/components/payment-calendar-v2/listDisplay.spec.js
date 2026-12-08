import { describe, expect, it } from "vitest";
import { paymentFormatter } from "@/pages/payment-calendar-v2/format";
import { amountLabel, amountState, amountText, isDateHidden, sortOptions } from "./listDisplay.js";
import { expandFixture as fixture } from "@/api/paymentCalendarV2Stub";

describe("list display rules", () => {
	it("uses the mask's doctypes and gives inapplicable adjustment net and tax precedence", () => {
		const list = fixture("F43").data;
		list.access.receivable.hidden = {
			party_currency: ["Payment Entry"],
			net: ["Payment Entry"],
		};
		const adjustment = list.rows[0];
		expect(amountText(amountState(list, null, "net", { row: adjustment, party: true }))).toBe(
			"—"
		);
		expect(
			amountText(amountState(list, null, "total", { row: adjustment, party: true }))
		).toBe("Hidden");
		const sale = list.rows[1];
		expect(amountState(list, sale.party_currency, "total", { row: sale, party: true })).toBe(
			"amount"
		);
	});

	it("shows a real zero and uses masks before preparing and updating", () => {
		const list = fixture("F46").data;
		expect(
			amountText(
				amountState(list, list.rows[0].company, "outstanding", { row: list.rows[0] })
			)
		).toBe("preparing…");
		list.access.payable.hidden = { outstanding: ["Purchase Invoice"] };
		expect(
			amountText(
				amountState(list, list.rows[0].company, "outstanding", { row: list.rows[0] })
			)
		).toBe("Hidden");
		const ready = fixture("F40").data;
		expect(
			amountState(ready, ready.rows[1].company, "outstanding", { row: ready.rows[1] })
		).toBe("amount");
		expect(
			amountText(
				amountState(ready, ready.rows[2].company, "outstanding", { row: ready.rows[2] })
			)
		).toBe("updating");
	});

	it("recognizes a masked date for a due row that uses the posting date", () => {
		const access = { hidden: { posting_basis: ["Journal Entry"] } };
		const due = { row_kind: "due", voucher_type: "Journal Entry", due_date: null };
		expect(isDateHidden(access, "due_date", due)).toBe(true);
		expect(isDateHidden(access, "due_date", { ...due, due_date: "2026-12-05" })).toBe(false);
		expect(isDateHidden(access, "due_date", { ...due, voucher_type: "Expense Claim" })).toBe(
			false
		);
	});

	it("keeps an unrelated DocType mask from disabling an invoice sort", () => {
		const list = fixture("F41").data;
		const access = { hidden: { posting_basis: ["Journal Entry"] } };
		expect(
			sortOptions(list, access, "posting_date").find(({ value }) => value === "date")
				.disabled
		).toBe(false);
	});
});

const PI = "Purchase Invoice";
const format = paymentFormatter(fixture("F02").data.formats, "INR");

function listWith({ hidden = {}, status = "ok", open_state = "ready", kind = "day" } = {}) {
	return { kind, side: "payable", open_state, access: { payable: { status, hidden } } };
}

describe("amountState, one row per rule (contract 4.2)", () => {
	// field, hidden mask, amounts, options, state
	it.each([
		["net", { net: [PI] }, { net: null }, {}, "hidden"],
		["net", { net: [PI] }, { net: "1.00" }, {}, "amount"],
		["net", { net: ["Journal Entry"] }, { net: "1.00" }, {}, "amount"],
		["net", {}, { net: null }, {}, "hidden"],
		["tax", { net: [PI] }, { tax: null }, {}, "hidden"],
		["tax", { tax: [PI] }, { tax: null }, {}, "hidden"],
		["tax", { grand: [PI] }, { tax: null }, {}, "hidden"],
		["tax", { grand: [PI] }, { tax: "2.00" }, {}, "amount"],
		["total", { grand: [PI] }, { total: null }, {}, "hidden"],
		["total", { net: [PI] }, { total: "5.00" }, {}, "amount"],
		["total", {}, { total: null }, {}, "hidden"],
		["total", {}, { total: "0.00" }, {}, "amount"],
		["outstanding", { outstanding: [PI] }, { outstanding: null }, {}, "hidden"],
		["outstanding", {}, { outstanding: null }, {}, "hidden"],
		["outstanding", {}, { outstanding: "9.00" }, {}, "amount"],
		["outstanding", {}, { outstanding: "9.00" }, { updating: true }, "updating"],
		[
			"outstanding",
			{ outstanding: [PI] },
			{ outstanding: null },
			{ updating: true },
			"hidden",
		],
		["outstanding", {}, { outstanding: null }, { open: "preparing" }, "preparing"],
		[
			"outstanding",
			{ outstanding: [PI] },
			{ outstanding: null },
			{ open: "preparing" },
			"hidden",
		],
		[
			"total",
			{},
			{ total: "5.00" },
			{ party: true, partyHidden: { party_currency: [PI] } },
			"hidden",
		],
		["total", { party_grand: [PI] }, { total: null }, { party: true }, "hidden"],
		["net", { party_net: [PI] }, { net: "1.00" }, { party: true }, "amount"],
		["net", {}, { net: "1.00" }, { forbidden: true }, "hidden"],
		["outstanding", {}, { outstanding: "9.00" }, { forbidden: true }, "hidden"],
	])("%s with mask %j and %j and %j gives %s", (field, hidden, amounts, options, state) => {
		const list = listWith({
			hidden: { ...hidden, ...options.partyHidden },
			status: options.forbidden ? "forbidden" : "ok",
			open_state: options.open ?? "ready",
		});
		const row = { voucher_type: PI, row_kind: "due", updating: options.updating };
		expect(amountState(list, amounts, field, { row, party: !!options.party })).toBe(state);
	});

	it.each([
		["net", "adjustment"],
		["tax", "adjustment"],
	])("says %s is inapplicable on an %s row, before any mask", (field, kind) => {
		const list = listWith({ status: "forbidden" });
		expect(amountState(list, { [field]: null }, field, { row: { row_kind: kind } })).toBe(
			"inapplicable"
		);
		expect(amountState(listWith({ kind: "adjustments" }), {}, field)).toBe("inapplicable");
	});

	it("keeps total and outstanding applicable on an adjustment row", () => {
		const list = listWith();
		expect(
			amountState(list, { total: "-1.00" }, "total", { row: { row_kind: "adjustment" } })
		).toBe("amount");
	});
});

describe("amountText", () => {
	it.each([
		["inapplicable", "—"],
		["hidden", "Hidden"],
		["preparing", "preparing…"],
		["updating", "updating"],
	])("writes the %s state as %s", (state, text) => {
		expect(amountText(state, null, format)).toBe(text);
	});

	it("writes an amount with the one page formatter (U+2212 for a minus, Indian groups)", () => {
		expect(amountText("amount", "-1234567.50", format)).toBe("\u2212₹12,34,567.50");
		expect(amountText("amount", "0.001", format)).toBe("₹0.00");
	});

	it("labels the amount columns with the contract names", () => {
		expect(["net", "tax", "total", "outstanding"].map(amountLabel)).toEqual([
			"Net Total",
			"Taxes and Charges",
			"Total Amount",
			"Outstanding Amount",
		]);
	});
});
