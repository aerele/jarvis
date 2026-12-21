import fs from "fs";
import path from "path";
import { describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import ApprovalDone from "./ApprovalDone.vue";
import ApprovalCard from "./ApprovalCard.vue";
import {
	approvalViewOf,
	phasesOf,
	agoLabel,
	foldStepEvent,
	stepViewOf,
	doneResultOf,
	failureReasonOf,
} from "../../lib/approvalCardView.js";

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
		[
			{ kind: "verb", verb: "delete", doctype: "Sales Invoice" },
			"Deleting…",
			"Sales Invoice deleted",
		],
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
		const w = done({
			state: "failed",
			title: "Couldn't send the email",
			sub: "SMTP refused.",
		});
		expect(w.find("[data-approval-sub]").text()).toBe("SMTP refused.");
		await w.find("[data-approval-retry]").trigger("click");
		await w.find("[data-approval-cancel]").trigger("click");
		expect(w.emitted("retry")).toHaveLength(1);
		expect(w.emitted("cancel")).toHaveLength(1);
	});

	it("failed on a spent card offers no Try again", () => {
		const w = done({
			state: "failed",
			title: "Couldn't x",
			canRetry: false,
			footer: "Ask Jarvis to try again.",
		});
		expect(w.find("[data-approval-retry]").exists()).toBe(false);
		expect(w.text()).toContain("Ask Jarvis to try again.");
	});

	it("cancelled, expired and running say their fixed words", () => {
		expect(
			done({
				state: "cancelled",
				title: "Email cancelled",
				footer: phasesOf({ kind: "email" }).nothing,
			}).text()
		).toContain("Nothing was sent.");
		expect(phasesOf({ kind: "verb", verb: "delete", doctype: "Task" }).nothing).toBe(
			"Nothing was changed."
		);
		expect(phasesOf({ kind: "pay_approval" }).nothing).toBe("Nothing was paid.");
		expect(
			done({
				state: "expired",
				title: "This request expired",
				footer: "Ask Jarvis again to redo it.",
			}).text()
		).toContain("Ask Jarvis again to redo it.");
		const run = done({
			state: "running",
			title: "Approved all 3 steps",
			footer: "Delete and cancel will still ask",
		});
		expect(run.find("button").text()).toBe("Running…");
		expect(run.find("button").attributes("disabled")).toBeDefined();
	});

	it("approve all done title counts the other steps", () => {
		const v = approvalViewOf({
			kind: "create",
			doctype: "Task",
			approve_run: true,
			plan: { steps: [{}, {}, {}, {}] },
		});
		expect(v.phases.done).toBe("Approved all 3 steps");
	});

	it("agoLabel", () => {
		expect(agoLabel(NOW - 5_000, NOW)).toBe("just now");
		expect(agoLabel(NOW - 180_000, NOW)).toBe("3 min ago");
	});

	// Break: the chat stops keeping the answered cards, or amber / blue return.
	it("ChatView keeps settled records and the shell has no amber or blue", () => {
		const chat = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
		expect(chat).toContain('v-for="rec in settledBySlot.byRow[m.name]"');
		expect(chat).toContain('v-for="rec in settledBySlot.trailing"');
		expect(chat).toContain('recordSettled(pa, "cancelled")');
		const src = fs.readFileSync(path.resolve(__dirname, "ApprovalDone.vue"), "utf8");
		expect(src).not.toMatch(/amber|blue|<Badge/i);
	});
	// Break: Approve all shows no step line, or "of N" when the card never said N, or the finished
	// steps lose their ticks (the events from approve_run_progress fold into one view).
	it("approve all progress: Step k of N, then a tick per finished step", () => {
		let p = foldStepEvent(null, { k: 1, n: 3, label: "Create Task", state: "running" });
		expect(stepViewOf(p).sub).toBe("Step 1 of 3: Create Task");
		p = foldStepEvent(p, { k: 1, n: 3, label: "Create Task", state: "done" });
		p = foldStepEvent(p, { k: 2, n: 3, label: "Update Task", state: "running" });
		const v = stepViewOf(p);
		expect(v.sub).toBe("Step 2 of 3: Update Task");
		expect(v.ticks).toEqual(["Create Task"]);
		const w = done({
			state: "running",
			title: "Approved all 3 steps",
			sub: v.sub,
			ticks: v.ticks,
			footer: "Delete and cancel will still ask",
		});
		expect(w.find("[data-approval-sub]").text()).toBe("Step 2 of 3: Update Task");
		expect(w.findAll("[data-approval-ticks] li").map((x) => x.text())).toEqual([
			"Create Task",
		]);
		expect(w.find("button").attributes("disabled")).toBeDefined();
		const unknown = stepViewOf(
			foldStepEvent(null, { k: 2, n: 0, label: "Send an email", state: "running" })
		);
		expect(unknown.sub).toBe("Step 2: Send an email");
		expect(
			stepViewOf(
				foldStepEvent(
					foldStepEvent(null, { k: 1, n: 2, label: "Create Task", state: "failed" }),
					{ k: 1, n: 2, label: "Create Task", state: "failed" }
				)
			).failed.label
		).toBe("Create Task");
	});

	// Break: a card answered on the Board vanishes from the chat, or shows the wrong verdict, the
	// wrong colour or no name.
	it("answered on the Board: name, verdict and time", () => {
		const ok = done({
			state: "board",
			title: "Answered on the Approval Board",
			sub: "By Asha Rao",
			verdict: "approved",
			at: NOW - 180_000,
		});
		expect(ok.find("h3").text()).toBe("Answered on the Approval Board");
		expect(ok.find("[data-approval-sub]").text()).toBe("By Asha Rao");
		expect(ok.find("[data-approval-verdict]").text()).toBe("Approved");
		expect(ok.find(".ad-ok").exists()).toBe(true);
		expect(ok.text()).toContain("3 min ago");
		const no = done({
			state: "board",
			title: "Answered on the Approval Board",
			sub: "By Asha Rao",
			verdict: "rejected",
		});
		expect(no.find("[data-approval-verdict]").text()).toBe("Rejected");
		expect(no.find(".ad-bad").exists()).toBe(true);
		expect(no.find(".ad-ok").exists()).toBe(false);
		expect(no.text()).toContain("just now");
	});

	// Break: ChatView stops listening for the run's step events or the Board records.
	it("ChatView folds step events and draws Board records", () => {
		const chat = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
		expect(chat).toContain('p.kind === "approve_all:step"');
		expect(chat).toContain("finishApproveRuns(p.conversation_id)");
		expect(chat).toContain('v-for="rec in shownBoardAnswered"');
	});

	// Break: the done footer says only "Done" though the card knows the recipient, record or grantee.
	it("done result comes from the card's own fields", () => {
		expect(doneResultOf({ kind: "email", to: "a@b.com" }).label).toBe("To a@b.com");
		expect(doneResultOf({ kind: "share", grantee: "Asha Rao" }).label).toBe("With Asha Rao");
		expect(
			doneResultOf({
				kind: "verb",
				verb: "cancel",
				doctype: "Sales Invoice",
				targets: ["SINV-1"],
			})
		).toEqual({ label: "SINV-1", href: "/app/sales-invoice/SINV-1" });
		expect(
			doneResultOf({
				kind: "verb",
				verb: "delete",
				doctype: "Sales Invoice",
				targets: ["SINV-1"],
			})
		).toEqual({ label: "SINV-1", href: "" });
		expect(doneResultOf({ kind: "create" }, { name: "TASK-1", href: "/x" })).toEqual({
			label: "TASK-1",
			href: "/x",
		});
		expect(doneResultOf({ kind: "create" }).label).toBe("");
	});

	// Break: a failed confirm with a bare-string error shows no reason.
	it("failure reason reads a string error and an object error", () => {
		expect(failureReasonOf({ ok: false, error: "The mail server refused the address." })).toBe(
			"The mail server refused the address."
		);
		expect(
			failureReasonOf({
				ok: false,
				error: { message: "Nope", person_message: "Not allowed." },
			})
		).toBe("Not allowed.");
		expect(failureReasonOf({ ok: false })).toBe("");
	});

	// Break: an approved-on-the-Board card still shows its live buttons (a second Send), or the line
	// does not say what was answered.
	it("a card answered on the Board is never live, and its line names the action", () => {
		const chat = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
		expect(chat).toContain("!boardAnsweredTokens.value.has(pa.token)");
		expect(chat).toContain("`${title}, by ${rec.by}`");
		expect(approvalViewOf({ kind: "email" }, { tool: "send_email" }).title).toBe("Send email");
	});

	// Break: the plan list starts each step with a stray glyph.
	it("the plan list draws no number glyph", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "../PlanOutline.vue"), "utf8");
		expect(src).not.toContain("jv-plan-n");
	});
});
