import { describe, expect, it } from "vitest";
import { approvalViewOf, payLabel } from "./approvalCardView.js";

const v = (card, extra) => approvalViewOf(card, extra);

describe("approvalViewOf", () => {
	// Break: a kind falls back to Confirm, or a title/verb no longer names the action.
	it.each([
		[{ kind: "email" }, "Send email", "Send email"],
		[{ kind: "share", doctype: "Sales Invoice" }, "Share Sales Invoice", "Share"],
		[{ kind: "assign", doctype: "Task" }, "Assign Task", "Assign"],
		[{ kind: "schedule" }, "Run once", "Run"],
		[{ kind: "create", doctype: "Customer" }, "Create Customer", "Create"],
		[{ kind: "update", doctype: "Customer" }, "Update Customer", "Update"],
		[
			{ kind: "login_request", host: "erp.example.com" },
			"Sign in to erp.example.com",
			"Sign in",
		],
		[
			{ kind: "verb", verb: "submit", doctype: "Sales Invoice" },
			"Submit Sales Invoice",
			"Submit",
		],
	])("%j", (card, title, primary) => {
		const out = v(card);
		expect(out.title).toBe(title);
		expect(out.primary).toBe(primary);
		expect(out.danger).toBe(false);
	});

	// Break: a destructive card looks like an everyday one, or cancel_doc has Cancel / Cancel.
	it("delete is red with a grey line", () => {
		const out = v({ kind: "verb", verb: "delete", doctype: "Sales Invoice", count: 1 });
		expect(out).toMatchObject({
			title: "Delete Sales Invoice",
			primary: "Delete invoice",
			danger: true,
			note: "This can't be undone.",
			cancel: "Cancel",
		});
	});

	it("cancel_doc is red and its ghost button reads Keep it", () => {
		const out = v({ kind: "verb", verb: "cancel", doctype: "Payment Entry", count: 1 });
		expect(out).toMatchObject({
			title: "Cancel Payment Entry",
			primary: "Cancel Payment Entry",
			ghost: "Keep it",
			danger: true,
			note: "ERPNext reverses its ledger entries.",
		});
	});

	// Break: Step-by-step / Approve & run come back, or the line loses its N.
	it("approve_run: Approve + Approve all N, never amber words", () => {
		const out = v({
			kind: "create",
			doctype: "Sales Invoice",
			approve_run: true,
			plan: { steps: [{}, {}, {}] },
		});
		expect(out.primary).toBe("Approve");
		expect(out.approveAll).toBe("Approve all 2");
		expect(out.runNote).toBe(
			"Approve all runs the other 2 steps without asking. Delete and cancel still ask."
		);
		expect(out.danger).toBe(false);
		expect(JSON.stringify(out)).not.toMatch(/Step-by-step|Approve & run/);
	});

	// Break: an amount the agent typed (unchecked model text) shows on the pay button.
	it("pay is plain Pay even when the agent names an amount; Not now replaces Cancel", () => {
		expect(payLabel({ agent_says: "Maruti, ₹ 76,000.00" })).toBe("Pay");
		expect(
			v({ kind: "pay_approval", host: "shop.in", agent_says: "₹ 1.00 only" }).primary
		).toBe("Pay");
		expect(v({ kind: "pay_approval", host: "shop.in" }).cancel).toBe("Not now");
	});

	// Break: an unknown kind shows a tick or a raw tool id.
	it("falls back to Confirm with the tool label", () => {
		const out = v(null, { tool: "add_comment" });
		expect(out.primary).toBe("Confirm");
		expect(out.title).toBe("Add a comment");
	});
});
