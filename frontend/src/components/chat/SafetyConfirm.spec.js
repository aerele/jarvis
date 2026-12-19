import fs from "fs";
import path from "path";
import { describe, expect, it, vi } from "vitest";

// frappe-ui does not load under vitest: plain stand-ins (src/test/frappeUiStubs.js).
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import SafetyConfirm from "./SafetyConfirm.vue";
import PendingCard from "../PendingCard.vue";

const updateCard = (extra = {}) => ({
	kind: "update",
	action: "update",
	doctype: "Customer",
	name: "CUST-1",
	risk: "sensitive",
	risk_line: "This changes who gets paid.",
	diff: [
		{ label: "Bank account", from: "1111", to: "2222" },
		{ label: "Notes", from: "a\nb", to: "a\nc", multiline: true, lines: [] },
	],
	...extra,
});

describe("SafetyConfirm", () => {
	// Break: the strip, the red Confirm change or the ghost Cancel is missing, or Confirm / Cancel
	// do not reach the host's own confirm and discard calls.
	it("says why, has a solid red Confirm change and a ghost Cancel, and emits both", async () => {
		const w = mount(SafetyConfirm, { slots: { default: '<p class="in">body</p>' } });
		expect(w.find(".sc-strip").text()).toContain("Check this change before it runs");
		expect(w.find(".sc-strip svg").exists()).toBe(true);
		expect(w.find(".in").exists()).toBe(true);
		const [confirm, cancel] = w.findAll(".sc-foot button");
		expect(confirm.text()).toBe("Confirm change");
		expect(confirm.attributes("data-theme")).toBe("red");
		expect(confirm.attributes("data-variant")).toBe("solid");
		expect(cancel.text()).toBe("Cancel");
		expect(cancel.attributes("data-variant")).toBe("ghost");
		await confirm.trigger("click");
		await cancel.trigger("click");
		expect(w.emitted("confirm")).toHaveLength(1);
		expect(w.emitted("cancel")).toHaveLength(1);
		expect(w.text()).not.toMatch(/✓|Discard/);
	});

	// Break: a turn running or a busy call leaves Confirm live (a second tap runs it twice).
	it("turns Confirm off while busy or disabled", () => {
		const w = mount(SafetyConfirm, { props: { disabled: true } });
		expect(w.find(".sc-confirm").attributes("disabled")).toBeDefined();
	});

	// Break: an amber or uppercase style slips back into the safety card.
	it("has no uppercase and no amber", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "SafetyConfirm.vue"), "utf8");
		expect(src).not.toMatch(/text-transform\s*:\s*uppercase/);
		expect(src).not.toMatch(/amber/);
	});
});

describe("PendingCard on a sensitive update", () => {
	// Break: the change is not a Field | Now | New table with the new value bold, or the long value
	// loses its own block.
	it("shows plain changes as Field | Now | New and keeps long values in their block", () => {
		const w = mount(PendingCard, { props: { card: updateCard() } });
		const heads = w.findAll(".jv-pcard-safetable th").map((h) => h.text());
		expect(heads).toEqual(["Field", "Now", "New"]);
		const row = w.findAll(".jv-pcard-safetable tbody tr");
		expect(row).toHaveLength(1);
		expect(row[0].findAll("td").map((t) => t.text())).toEqual([
			"Bank account",
			"1111",
			"2222",
		]);
		expect(row[0].find(".jv-pcard-new").text()).toBe("2222");
		expect(w.find(".jv-pcard-diffblock").exists()).toBe(true);
	});

	// Break: a sensitive update is titled twice ("Update Jarvis Settings · Jarvis Settings"), or a Check
	// field still reads 0 / 1 in the table.
	it("has one title (verb + DocType, no repeated Single name) and shows a Check as Off / On", () => {
		const card = updateCard({
			doctype: "Jarvis Settings",
			name: "Jarvis Settings",
			title: "Jarvis Settings",
			diff: [{ label: "Allow Auto Approve", from: "0", to: "1", fieldtype: "Check" }],
		});
		const w = mount(PendingCard, { props: { card } });
		const heads = w.findAll(".jv-pcard-head");
		expect(heads).toHaveLength(1);
		expect(heads[0].text()).toBe("Change Jarvis Settings");
		expect(w.findAll(".jv-pcard-safetable tbody td").map((t) => t.text())).toEqual([
			"Allow Auto Approve",
			"Off",
			"On",
		]);
		expect(w.find(".jv-pcard-banner").text()).toBe("This changes who gets paid.");
	});

	// Break: a routine update gets the safety table too.
	it("leaves a routine update as it was", () => {
		const w = mount(PendingCard, { props: { card: updateCard({ risk: undefined }) } });
		expect(w.find(".jv-pcard-safetable").exists()).toBe(false);
		expect(w.find(".jv-pcard-diffrow").exists()).toBe(true);
	});
});

describe("ChatView wires the safety confirm to the same calls", () => {
	const src = fs.readFileSync(path.resolve(__dirname, "../../views/ChatView.vue"), "utf8");
	// Break: the red button stops calling confirmPending / discardPending, or pay and login cards get it.
	it("confirm and cancel call confirmPending and discardPending; pay, login and Approve & run are excluded", () => {
		const at = src.indexOf("<SafetyConfirm");
		const tag = src.slice(at, src.indexOf("</SafetyConfirm>", at));
		expect(tag).toMatch(/@confirm="confirmPending\(pa\)"/);
		expect(tag).toMatch(/@cancel="discardPending\(pa\)"/);
		const fn = src.slice(
			src.indexOf("function isSafetyCard"),
			src.indexOf("function pendingSummaryOf")
		);
		for (const k of ["pay_approval", "login_request", "login_consent", "approve_run"]) {
			expect(fn).toContain(k);
		}
	});
});
