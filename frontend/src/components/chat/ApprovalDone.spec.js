import fs from "fs";
import path from "path";
import { describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import ApprovalDone from "./ApprovalDone.vue";
import ApprovalCard from "./ApprovalCard.vue";
import { approvalViewOf, phasesOf, agoLabel } from "../../lib/approvalCardView.js";

const NOW = 1_700_000_000_000;
const done = (props) => mount(ApprovalDone, { props: { now: NOW, at: NOW, ...props } });

describe("approval card after the click", () => {
	// Break: Working keeps the verb-less label, or a button stays live while the call runs.
	it("working: the main button reads the verb and every button is locked", () => {
		const view = approvalViewOf({ kind: "email" });
		const w = mount(ApprovalCard, { props: { view, busy: true, busyKind: "confirm" } });
		const buttons = w.findAll(".ap-foot button");
		expect(buttons[0].text()).toBe("Sending…");
		expect(buttons.every((b) => b.attributes("disabled") !== undefined)).toBe(true);
		expect(w.text()).toContain("Buttons lock until it finishes");
		expect(w.text()).toContain("Waiting for you");
	});

	it.each([
		[{ kind: "share", doctype: "Sales Invoice" }, "Sharing…", "Sales Invoice shared"],
		[{ kind: "verb", verb: "delete", doctype: "Sales Invoice" }, "Deleting…", "Sales Invoice deleted"],
		[{ kind: "pay_approval" }, "Paying…", "Payment made"],
		[{ kind: "login_consent" }, "Signing in…", "Signed in"],
		[{ kind: "email" }, "Sending…", "Email sent"],
	])("phases %j", (card, working, doneTitle) => {
		const p = phasesOf(card);
		expect(p.working).toBe(working);
		expect(p.done).toBe(doneTitle);
	});

	// Break: the done card loses its tick, result link or relative time, or grows a Badge.
	it("done: past-tense title, green tick, result link, just now, no badge", () => {
		const w = done({
			state: "done",
			title: "Email sent",
			result: { label: "SINV-0001", href: "/app/sales-invoice/SINV-0001" },
		});
		expect(w.find("h3").text()).toBe("Email sent");
		expect(w.find(".ad-ok").exists()).toBe(true);
		expect(w.find("a").attributes("href")).toBe("/app/sales-invoice/SINV-0001");
		expect(w.text()).toContain("just now");
		expect(w.text()).not.toContain("Waiting for you");
	});

	// Break: Try again / Cancel missing or not wired after a failure.
	it("failed: reason, Try again and Cancel emit", async () => {
		const w = done({ state: "failed", title: "Couldn't send the email", sub: "SMTP refused." });
		expect(w.find("[data-approval-sub]").text()).toBe("SMTP refused.");
		await w.find("[data-approval-retry]").trigger("click");
		await w.find("[data-approval-cancel]").trigger("click");
		expect(w.emitted("retry")).toHaveLength(1);
		expect(w.emitted("cancel")).toHaveLength(1);
	});

	it("failed on a spent card offers no Try again", () => {
		const w = done({ state: "failed", title: "Couldn't x", canRetry: false, footer: "Ask Jarvis to try again." });
		expect(w.find("[data-approval-retry]").exists()).toBe(false);
		expect(w.text()).toContain("Ask Jarvis to try again.");
	});

	it("cancelled, expired and running say their fixed words", () => {
		expect(done({ state: "cancelled", title: "Email cancelled", footer: phasesOf({ kind: "email" }).nothing }).text()).toContain("Nothing was sent.");
		expect(phasesOf({ kind: "verb", verb: "delete", doctype: "Task" }).nothing).toBe("Nothing was changed.");
		expect(phasesOf({ kind: "pay_approval" }).nothing).toBe("Nothing was paid.");
		expect(done({ state: "expired", title: "This request expired", footer: "Ask Jarvis again to redo it." }).text()).toContain("Ask Jarvis again to redo it.");
		const run = done({ state: "running", title: "Approved all 3 steps", footer: "Delete and cancel will still ask" });
		expect(run.find("button").text()).toBe("Running…");
		expect(run.find("button").attributes("disabled")).toBeDefined();
	});

	it("approve all done title counts the other steps", () => {
		const v = approvalViewOf({ kind: "create", doctype: "Task", approve_run: true, plan: { steps: [{}, {}, {}, {}] } });
		expect(v.phases.done).toBe("Approved all 3 steps");
	});

	it("agoLabel", () => {
		expect(agoLabel(NOW - 5_000, NOW)).toBe("just now");
		expect(agoLabel(NOW - 180_000, NOW)).toBe("3 min ago");
	});

	// Break: the chat stops keeping the answered cards, or amber / blue return.
	it("ChatView keeps settled records and the shell has no amber or blue", () => {
		const chat = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
		expect(chat).toContain("v-for=\"rec in shownSettledApprovals\"");
		expect(chat).toContain('recordSettled(pa, "cancelled")');
		const src = fs.readFileSync(path.resolve(__dirname, "ApprovalDone.vue"), "utf8");
		expect(src).not.toMatch(/amber|blue|<Badge/i);
	});
});
