import { describe, it, expect } from "vitest";
import { sendRejectionCopy, rejectionCopy } from "./sendRejectionCopy";

const FALLBACK =
	"Your message was not sent and the server gave no reason. Try again once. If it fails again, report the problem.";

describe("sendRejectionCopy", () => {
	it("maps usage_limit to the usage-limit copy", () => {
		const r = sendRejectionCopy("usage_limit", "Jarvis");
		expect(r.message).toContain("usage limit");
		expect(r.message).toContain("Jarvis workspace admin");
		expect(r.type).toBe("error");
	});

	it("maps llm_not_configured to a warning that points at Settings", () => {
		const r = sendRejectionCopy("llm_not_configured", "Jarvis");
		expect(r.message).toContain("Settings");
		expect(r.type).toBe("warning");
	});

	it("maps workspace_resetting to a warning naming the agent", () => {
		const r = sendRejectionCopy("workspace_resetting", "Jarvis");
		expect(r.message).toContain("workspace is being rebuilt");
		expect(r.type).toBe("warning");
	});

	it("maps release_update_required", () => {
		expect(sendRejectionCopy("release_update_required", "Jarvis").message).toContain(
			"being updated"
		);
	});

	it("maps subscription_suspended", () => {
		expect(sendRejectionCopy("subscription_suspended", "Jarvis").message).toContain(
			"subscription"
		);
	});

	it("never surfaces an unknown machine code", () => {
		expect(sendRejectionCopy("insufficient_workers", "Jarvis").message).toBe(FALLBACK);
	});

	it("falls back when the reason is empty", () => {
		expect(sendRejectionCopy("", "Jarvis").message).toBe(FALLBACK);
		expect(sendRejectionCopy(undefined, "Jarvis").message).toBe(FALLBACK);
	});

	it("uses maintenance copy even when the caller supplies a fallback", () => {
		expect(sendRejectionCopy("maintenance", "Jarvis", {}, "Couldn't retry that.")).toEqual({
			message:
				"Jarvis is paused for an upgrade. Wait a few minutes, then send your message again.",
			type: "warning",
		});
	});

	it("uses the caller's fallback for an unknown code", () => {
		const retry = "Couldn't retry that.";
		expect(sendRejectionCopy("unknown_future_code", "Jarvis", {}, retry).message).toBe(retry);
	});

	// Plain text: a caller that renders HTML escapes the whole message, so the
	// helper must not (a text caller would show the entities).
	it("keeps a server sentence as plain text", () => {
		const sentence = "Don't send <b>this</b> & that.";
		expect(sendRejectionCopy(sentence, "Jarvis").message).toBe(sentence);
	});
});

describe("sendRejectionCopy, usage limit window", () => {
	it("names the window and its reset when the envelope carries one", () => {
		expect(sendRejectionCopy("usage_limit", "Jarvis", { limit_period: "Daily" }).message).toBe(
			"You reached today's usage limit. It resets at midnight. Wait, or ask your workspace admin to raise it."
		);
		expect(
			sendRejectionCopy("usage_limit", "Jarvis", { limit_period: "Weekly" }).message
		).toBe(
			"You reached this week's usage limit. It resets on Sunday. Wait, or ask your workspace admin to raise it."
		);
		expect(
			sendRejectionCopy("usage_limit", "Jarvis", { limit_period: "Monthly" }).message
		).toBe(
			"You reached this month's usage limit. It resets on the 1st. Wait, or ask your workspace admin to raise it."
		);
	});

	it("keeps the neutral copy without a window (all-time or per-model cap)", () => {
		for (const envelope of [undefined, {}, { limit_period: "All time" }]) {
			expect(sendRejectionCopy("usage_limit", "Jarvis", envelope).message).toBe(
				"You reached your usage limit. Ask your Jarvis workspace admin to raise it."
			);
		}
	});
});

describe("rejectionCopy", () => {
	it("maps a known code and the new busy code", () => {
		expect(rejectionCopy({ reason: "queue_full" }, "Jarvis").message).toBe(
			"Jarvis is busy and too many messages are waiting, so yours was not accepted. Wait one minute, then send it again."
		);
	});
	it("shows the server's sentence, never a bare code", () => {
		expect(
			rejectionCopy({ reason: "macro_armed", message: "Finish the run first." }, "J").message
		).toBe("Finish the run first.");
		expect(rejectionCopy({ reason: "macro_armed" }, "J").message).toBe(FALLBACK);
		expect(rejectionCopy({ reason: "macro_armed" }, "J", "Couldn't retry that.").message).toBe(
			"Couldn't retry that."
		);
		expect(rejectionCopy({ reason: "A reply is already in progress." }, "J").message).toBe(
			"A reply is already in progress."
		);
	});
	it("copes with no envelope", () => {
		expect(rejectionCopy(undefined, "J").message).toBe(FALLBACK);
	});
});
