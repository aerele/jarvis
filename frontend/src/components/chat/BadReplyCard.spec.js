import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
vi.mock("@/api", () => ({ submitFeedback: vi.fn(() => Promise.resolve({})) }));
import { mount } from "@vue/test-utils";
import * as api from "@/api";
import BadReplyCard from "./BadReplyCard.vue";
import { badCardAfterTap } from "@/lib/badReplyCard";

const draw = () => mount(BadReplyCard, { props: { messageId: "MSG-1" } });
const chips = (w) => w.findAll("[data-chip]");
const send = (w) => w.find('[data-act="send"]');

describe("badCardAfterTap", () => {
	// Break: Good opens the question, or clearing Bad leaves the card up.
	it("opens on Bad, closes on Good or clear, leaves other replies alone", () => {
		expect(badCardAfterTap("", "A", "bad")).toBe("A");
		expect(badCardAfterTap("A", "A", "good")).toBe("");
		expect(badCardAfterTap("A", "A", "")).toBe("");
		expect(badCardAfterTap("B", "A", "good")).toBe("B");
		expect(badCardAfterTap("", "A", "good")).toBe("");
	});
});

describe("BadReplyCard layout", () => {
	// Break: Skip comes before Send, or the note box loses the subtle frappe-ui variant (heavy outline).
	it("puts Send before Skip and uses a subtle textarea", () => {
		const w = draw();
		expect(
			w.findAll("[data-act='send'], [data-act='skip']").map((b) => b.attributes("data-act"))
		).toEqual(["send", "skip"]);
		expect(w.find("textarea").exists()).toBe(true);
		expect(w.findComponent({ name: "FormControl" }).props("variant")).toBe("subtle");
	});
});

describe("BadReplyCard", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		api.submitFeedback.mockClear();
	});
	afterEach(() => vi.useRealTimers());

	// Break: a chip stays on when another is picked (multi-select), or a chip is missing.
	it("shows the five chips and keeps only one selected", async () => {
		const w = draw();
		expect(chips(w).map((c) => c.text())).toEqual([
			"Wrong answer",
			"Wrong numbers",
			"Didn't do what I asked",
			"Too slow",
			"Other",
		]);
		await chips(w)[0].trigger("click");
		await chips(w)[3].trigger("click");
		expect(chips(w).map((c) => c.attributes("aria-pressed"))).toEqual([
			"false",
			"false",
			"false",
			"true",
			"false",
		]);
	});

	// Break: Send posts the wrong rating or drops the chip or note, or the thanks never leaves.
	it("sends chip and note as one down rating, then thanks, then closes after 3 s", async () => {
		const w = draw();
		await chips(w)[1].trigger("click");
		await w.find("textarea").setValue("Totals off by 10%");
		await send(w).trigger("click");
		expect(api.submitFeedback).toHaveBeenCalledTimes(1);
		expect(api.submitFeedback).toHaveBeenCalledWith(
			"MSG-1",
			"down",
			"Wrong numbers: Totals off by 10%"
		);
		expect(w.find("[data-thanks]").text()).toContain(
			"Thanks. Jarvis will use this to do better."
		);
		vi.advanceTimersByTime(2999);
		expect(w.emitted("close")).toBeUndefined();
		vi.advanceTimersByTime(1);
		expect(w.emitted("close")).toHaveLength(1);
	});

	// Break: chip-only or note-only sends a stray ": " or "undefined".
	it("sends a lone chip or a lone note without a separator", async () => {
		const a = draw();
		await chips(a)[2].trigger("click");
		await send(a).trigger("click");
		expect(api.submitFeedback).toHaveBeenLastCalledWith(
			"MSG-1",
			"down",
			"Didn't do what I asked"
		);
		const b = draw();
		await b.find("textarea").setValue("Slow");
		await send(b).trigger("click");
		expect(api.submitFeedback).toHaveBeenLastCalledWith("MSG-1", "down", "Slow");
	});

	// Break: Send fires with nothing picked or typed (a blank extra row).
	it("keeps Send off until a chip or a note is given", async () => {
		const w = draw();
		expect(send(w).attributes("disabled")).toBeDefined();
		await send(w).trigger("click");
		expect(api.submitFeedback).not.toHaveBeenCalled();
	});

	// Break: Skip or X posts feedback, or fails to close.
	it.each([["skip"], ["close"]])("%s closes without a call", async (act) => {
		const w = draw();
		await chips(w)[0].trigger("click");
		await w.find(`[data-act="${act}"]`).trigger("click");
		expect(w.emitted("close")).toHaveLength(1);
		expect(api.submitFeedback).not.toHaveBeenCalled();
	});
});

describe("BadReplyCard textarea look", () => {
	// Break: the forms-plugin reset wins and the note box shows a heavy outline on focus.
	it("writes its own soft focus ring for the textarea", async () => {
		const fs = await import("node:fs");
		const path = await import("node:path");
		const src = fs.readFileSync(path.resolve(__dirname, "BadReplyCard.vue"), "utf8");
		expect(src).toMatch(
			/\.jv-badcard :deep\(textarea:focus\)[^{]*\{[^}]*outline:\s*none[^}]*box-shadow:\s*0 0 0 3px/
		);
	});
});
