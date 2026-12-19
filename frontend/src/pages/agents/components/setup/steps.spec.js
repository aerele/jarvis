import { describe, it, expect, vi } from "vitest";
// the real helper reads the site timezone from frappe-ui; here a naive stamp is browser time
vi.mock("@/utils/datetime", () => ({
	toLocalMs: (d) => (d ? new Date(String(d).replace(" ", "T")).getTime() : null),
}));
import { durationWords, hasSavedAnswer, savedAgoMs, scanIsStale } from "./steps";

describe("durationWords", () => {
	it("says minutes and hours short", () => {
		expect(durationWords(45)).toBe("45 min");
		expect(durationWords(90)).toBe("1 h 30 min");
		expect(durationWords(120)).toBe("2 h");
		expect(durationWords(undefined)).toBe("0 min");
	});
});

describe("scanIsStale", () => {
	const now = new Date("2026-12-14T12:00:00").getTime();
	it("reads again when the scan is over an hour old or missing", () => {
		expect(scanIsStale("", now)).toBe(true);
		expect(scanIsStale("2026-12-12 09:00:00", now)).toBe(true);
		expect(scanIsStale("2026-12-14 10:30:00", now)).toBe(true);
	});
	it("keeps a scan from the last hour", () => {
		expect(scanIsStale("2026-12-14 11:30:00", now)).toBe(false);
	});
});

describe("resumed setup helpers", () => {
	const now = new Date("2026-12-14T12:00:00").getTime();
	it("counts any saved answer, not only a later step", () => {
		expect(hasSavedAnswer({ step: 1, parts: [], day_text: "" })).toBe(false);
		expect(hasSavedAnswer({ step: 1, day_text: "I pay bills" })).toBe(true);
		expect(hasSavedAnswer({ step: 1, identity: { agent_name: "Bill helper" } })).toBe(true);
		expect(hasSavedAnswer({ step: 1, answers: { never: ["x"] } })).toBe(true);
		expect(hasSavedAnswer({ step: 3 })).toBe(true);
	});
	it("says how long ago it was saved, and treats a missing stamp as old", () => {
		expect(savedAgoMs("2026-12-14 11:59:30", now)).toBe(30000);
		expect(savedAgoMs("", now)).toBe(Infinity);
	});
});

import { missingApproverHint } from "./steps";
describe("missingApproverHint", () => {
	const part = (t, included = true) => ({
		included,
		doctype: "Sales Invoice",
		transitions: [{ mine: true, ...t }],
	});
	it("blocks Next only for a step she owns that the agent prepares without an approver", () => {
		expect(missingApproverHint([part({ agent_may: "prepare", approver: "" })])).toBe(
			"Pick who approves Sales invoice drafts to go on."
		);
		expect(missingApproverHint([part({ agent_may: "prepare", approver: "me@x.com" })])).toBe(
			""
		);
		expect(missingApproverHint([part({ agent_may: "ask", approver: "" })])).toBe("");
		expect(
			missingApproverHint([part({ agent_may: "prepare", approver: "", mine: false })])
		).toBe("");
		expect(missingApproverHint([part({ agent_may: "prepare", approver: "" }, false)])).toBe(
			""
		);
	});
});
