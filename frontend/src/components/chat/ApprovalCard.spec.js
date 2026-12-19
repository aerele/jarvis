import fs from "fs";
import path from "path";
import { describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import ApprovalCard from "./ApprovalCard.vue";
import { approvalViewOf } from "../../lib/approvalCardView.js";

const mountCard = (card, props = {}) =>
	mount(ApprovalCard, { props: { view: approvalViewOf(card), ...props } });

describe("ApprovalCard", () => {
	// Break: the shell loses its title, the gray Waiting badge, or its solid main button.
	it("title, gray Waiting for you badge, solid action button, ghost Cancel", async () => {
		const w = mountCard({ kind: "email" });
		expect(w.find(".ap-title").text()).toBe("Send email");
		expect(w.text()).toContain("Waiting for you");
		const [main, cancel] = w.findAll(".ap-foot button");
		expect(main.text()).toBe("Send email");
		expect(main.attributes("data-variant")).toBe("solid");
		expect(cancel.text()).toBe("Cancel");
		expect(cancel.attributes("data-variant")).toBe("ghost");
		await main.trigger("click");
		await cancel.trigger("click");
		expect(w.emitted("confirm")).toHaveLength(1);
		expect(w.emitted("cancel")).toHaveLength(1);
	});

	it("a cancel_doc card is red with Keep it", () => {
		const w = mountCard({ kind: "verb", verb: "cancel", doctype: "Payment Entry", count: 1 });
		const [main, keep] = w.findAll(".ap-foot button");
		expect(main.attributes("data-theme")).toBe("red");
		expect(keep.text()).toBe("Keep it");
		expect(w.find("[data-approval-note]").text()).toBe("ERPNext reverses its ledger entries.");
	});

	it("approve_run shows Approve, Approve all N, Cancel and the line; approve-all emits", async () => {
		const w = mountCard({
			kind: "create",
			doctype: "Task",
			approve_run: true,
			plan: { steps: [{}, {}, {}, {}] },
		});
		expect(w.findAll(".ap-foot button").map((b) => b.text())).toEqual([
			"Approve",
			"Approve all 3",
			"Cancel",
		]);
		expect(w.find("[data-approval-runnote]").text()).toContain("the other 3 steps");
		await w.find("[data-approval-all]").trigger("click");
		expect(w.emitted("approve-all")).toHaveLength(1);
	});

	it("body-only (pay, sign in) draws no footer", () => {
		const w = mountCard({ kind: "pay_approval", host: "x.in" }, { bodyOnly: true });
		expect(w.find(".ap-foot").exists()).toBe(false);
	});

	// Break: amber comes back to the approval surfaces.
	it("no amber anywhere in the shell or the chat's legacy card markup", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "ApprovalCard.vue"), "utf8");
		expect(src).not.toMatch(/amber/i);
		const chat = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
		expect(chat).not.toContain("jv-action jv-pending");
		expect(chat).not.toContain("Step-by-step");
	});

	it("Board badges: Chat and Pending are gray, Approved green, Rejected red", () => {
		const board = fs.readFileSync(
			path.resolve(__dirname, "../../pages/approvals/ApprovalsBoard.vue"),
			"utf8"
		);
		expect(board).toMatch(/Pending: "gray"/);
		expect(board).toMatch(/Approved: "green"/);
		expect(board).toMatch(/Rejected: "red"/);
		expect(board).toMatch(/chat: "gray"/);
		expect(board).not.toMatch(/Pending: "orange"/);
	});
});
