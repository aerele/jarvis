import { describe, expect, it } from "vitest";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import { paymentFormatter } from "@/pages/payment-calendar-v2/format";
import {
	exportErrorText,
	exportReasonText,
	listErrorText,
	listNotice,
	listTabs,
	termLabel,
} from "./listCopy.js";

const format = paymentFormatter(expandFixture("F02").data.formats, "INR");

describe("list copy", () => {
	it.each([
		["payable", "Purchase Invoice"],
		["receivable", "Sales Invoice"],
	])("names the required Export permission for %s", (side, invoice) => {
		expect(exportReasonText(side)).toBe(
			`Export needs the Export permission on ${invoice}. Ask your administrator.`
		);
		expect(exportErrorText("export_not_permitted", side, "invoice_export")).toBe(
			exportReasonText(side)
		);
		expect(exportErrorText("export_not_permitted", side)).toBe(
			listErrorText("export_not_permitted")
		);
	});

	it("explains why ledger permissions prevent export", () => {
		expect(exportErrorText("ledger_scope")).toBe(
			"Your User Permissions limit access to the ledger entries for this export. Ask your administrator."
		);
	});

	it.each([
		["advance", "payable", "Advance"],
		["unallocated_payment", "receivable", "Unallocated Payment"],
		["return", "receivable", "Credit Note"],
		["return", "payable", "Debit Note"],
		["surplus", "payable", "Overpayment"],
		["exchange_adjustment", "payable", "Exchange Gain/Loss"],
		["journal_entry", "receivable", "Journal Entry"],
	])("labels the adjustment kind %s on the %s side (O28-3, O31-1)", (kind, side, label) => {
		expect(termLabel({ adjustment_kind: kind, voucher_type: "Payment Entry" }, side)).toBe(
			label
		);
	});

	it("labels the kind other with the voucher type, and a masked kind with nothing", () => {
		expect(
			termLabel({ adjustment_kind: "other", voucher_type: "Expense Claim" }, "payable")
		).toBe("Expense Claim");
		expect(
			termLabel(
				{ row_kind: "adjustment", adjustment_kind: null, voucher_type: "Sales Invoice" },
				"receivable"
			)
		).toBe("");
	});

	it("labels split terms and posting rows from the payload only", () => {
		expect(termLabel({ term: { idx: 2, count: 3 } }, "payable")).toBe("Term 2 of 3");
		expect(termLabel({ term_count: 4 }, "payable")).toBe("4 terms");
		expect(termLabel({ term: null, term_count: null }, "payable")).toBe("");
	});

	it.each([
		["side_forbidden", "You do not have access to this side."],
		["hidden_by_mask", "You do not have permission to view this list."],
		[
			"export_not_permitted",
			"You do not have permission to export this Payment Calendar list. Ask your administrator.",
		],
		["rate_limited", "Try again in a few minutes."],
		["page_updated", "Page updated. Reload."],
		[
			"invalid_request",
			"The payment data request was invalid. Reload the page. If this continues, contact support.",
		],
		["not_found_or_expired", "The export has expired or is unavailable."],
	])("has a message for %s", (code, text) => {
		expect(listErrorText(code)).toBe(text);
	});

	it("keeps a tab for a side with a null count and names the count Hidden", () => {
		const data = { counts: { payable: 3, receivable: null } };
		const access = { payable: { status: "ok" }, receivable: { status: "ok" } };
		const tabs = listTabs({ kind: "day", view: "due" }, data, access, format);
		expect(tabs.map(({ label, disabled }) => [label, disabled])).toEqual([
			["Payable (3)", false],
			["Receivable (Hidden)", true],
		]);
	});

	it("leaves a forbidden side out of the tabs", () => {
		const data = { counts: { payable: 3, receivable: null } };
		const access = { payable: { status: "ok" }, receivable: { status: "forbidden" } };
		expect(
			listTabs({ kind: "day", view: "due" }, data, access, format).map(({ side }) => side)
		).toEqual(["payable"]);
	});

	it("AC3: shows 'Calculating…' alone for a queued job, with no 'waiting'", () => {
		const notice = listNotice({ state: "calculating", job: { queued: true } });
		expect(notice).toBe("Calculating…");
		expect(notice).not.toMatch(/waiting/i);
	});

	it("AC3: shows the progress percent for a running job", () => {
		expect(listNotice({ state: "calculating", job: { queued: false, progress: 42 } })).toBe(
			"Calculating… 42%"
		);
	});
});
