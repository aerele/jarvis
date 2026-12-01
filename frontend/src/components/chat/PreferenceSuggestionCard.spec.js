import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The floating preference card: no icon, Save as default / Not now / Don't ask
 * again, hides itself after 10 s (paused while hovered), and the "Saved · Undo"
 * receipt hides after 6 s.
 */

vi.mock("frappe-ui", () => ({ toast: { error: vi.fn() } }));
vi.mock("@/lib/errors", () => ({ errHtml: (e) => String(e) }));

const api = vi.hoisted(() => ({
	respondToSuggestion: vi.fn(),
	undoPreference: vi.fn(),
	markSuggestionSeen: vi.fn(() => Promise.resolve({ ok: true })),
}));
vi.mock("@/api/preferences", () => api);

import PreferenceSuggestionCard from "./PreferenceSuggestionCard.vue";

const SUGGESTION = {
	name: "s1",
	type_label: "Report format",
	value_label: "PDF",
	text: "You asked for report format: PDF. Save it as your default?",
	replaces_label: "Excel",
	evidence: [{ day: "2026-11-27", quote: "always send me reports as PDF" }],
};

function mountCard() {
	return mount(PreferenceSuggestionCard, {
		props: { suggestion: SUGGESTION },
		global: { stubs: { "router-link": { template: "<a class='manage'><slot /></a>" } } },
	});
}
function byText(w, text) {
	return w.findAll("button").find((b) => b.text() === text);
}

describe("PreferenceSuggestionCard", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		vi.useFakeTimers();
	});
	afterEach(() => vi.useRealTimers());

	it("shows the question with no icon, and reports seen", async () => {
		const w = mountCard();
		await flushPromises();
		expect(w.text()).toContain("Save it as your default?");
		expect(w.text()).toContain("This replaces: Excel");
		expect(w.text()).not.toContain("💡");
		expect(api.markSuggestionSeen).toHaveBeenCalledWith("s1");
	});

	it("hides itself after 10 seconds", async () => {
		const w = mountCard();
		vi.advanceTimersByTime(9900);
		expect(w.emitted("done")).toBeFalsy();
		vi.advanceTimersByTime(200);
		expect(w.emitted("done")[0]).toEqual(["timeout"]);
	});

	it("does not hide while the pointer is on it", async () => {
		const w = mountCard();
		vi.advanceTimersByTime(5000);
		await w.trigger("mouseenter");
		vi.advanceTimersByTime(20000);
		expect(w.emitted("done")).toBeFalsy();
		await w.trigger("mouseleave");
		vi.advanceTimersByTime(5100);
		expect(w.emitted("done")[0]).toEqual(["timeout"]);
	});

	it("Save as default shows the receipt, Undo works, then it hides", async () => {
		api.respondToSuggestion.mockResolvedValue({
			ok: true,
			status: "Accepted",
			preference: { name: "p1" },
		});
		api.undoPreference.mockResolvedValue({ ok: true });
		const w = mountCard();
		await byText(w, "Save as default").trigger("click");
		await flushPromises();
		expect(api.respondToSuggestion).toHaveBeenCalledWith("s1", "yes");
		expect(w.text()).toContain("Saved: Report format · PDF");
		await byText(w, "Undo").trigger("click");
		await flushPromises();
		expect(api.undoPreference).toHaveBeenCalledWith("p1");
		expect(w.text()).toContain("Not saved");
		vi.advanceTimersByTime(3100);
		expect(w.emitted("done")[0]).toEqual(["finished"]);
	});

	it("the receipt hides after 6 seconds", async () => {
		api.respondToSuggestion.mockResolvedValue({ ok: true, preference: { name: "p1" } });
		const w = mountCard();
		await byText(w, "Save as default").trigger("click");
		await flushPromises();
		vi.advanceTimersByTime(5900);
		expect(w.emitted("done")).toBeFalsy();
		vi.advanceTimersByTime(200);
		expect(w.emitted("done")[0]).toEqual(["finished"]);
	});

	it("Not now / Don't ask again / close", async () => {
		api.respondToSuggestion.mockResolvedValue({ ok: true });
		const a = mountCard();
		await byText(a, "Not now").trigger("click");
		await flushPromises();
		expect(api.respondToSuggestion).toHaveBeenLastCalledWith("s1", "later");
		expect(a.emitted("done")[0]).toEqual(["later"]);

		const b = mountCard();
		await byText(b, "Don't ask again").trigger("click");
		await flushPromises();
		expect(api.respondToSuggestion).toHaveBeenLastCalledWith("s1", "no");
		expect(b.emitted("done")[0]).toEqual(["no"]);

		const c = mountCard();
		await c.find("button[aria-label='Close']").trigger("click");
		expect(c.emitted("done")[0]).toEqual(["closed"]);
	});

	it("Why? shows the user's own words", async () => {
		const w = mountCard();
		expect(w.text()).not.toContain("always send me reports as PDF");
		await byText(w, "Why?").trigger("click");
		expect(w.text()).toContain("always send me reports as PDF");
	});

	it("waits while the tab is hidden", async () => {
		const vis = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
		const w = mountCard();
		vi.advanceTimersByTime(60000);
		expect(w.emitted("done")).toBeFalsy();
		vis.mockReturnValue("visible");
		document.dispatchEvent(new Event("visibilitychange"));
		vi.advanceTimersByTime(9900);
		expect(w.emitted("done")).toBeFalsy();
		vi.advanceTimersByTime(200);
		expect(w.emitted("done")[0]).toEqual(["timeout"]);
		vis.mockRestore();
	});
});
