import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createWordGate } from "@/lib/wordGate";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function gate() {
	const shown = [];
	const g = createWordGate((w) => shown.push(w), { minMs: 2000 });
	return { g, shown };
}

describe("word gate", () => {
	// Break: the first word is delayed, so the loader row opens empty.
	it("paints the first word at once", () => {
		const { g, shown } = gate();
		g.push("Thinking");
		expect(shown).toEqual(["Thinking"]);
	});

	// Break: a step word flashes away before it can be read.
	it("holds a new word until the current one has stayed 2s", () => {
		const { g, shown } = gate();
		g.push("Thinking");
		vi.advanceTimersByTime(500);
		g.push("Reading the invoice");
		expect(shown).toEqual(["Thinking"]);
		vi.advanceTimersByTime(1499);
		expect(shown).toEqual(["Thinking"]);
		vi.advanceTimersByTime(1);
		expect(shown).toEqual(["Thinking", "Reading the invoice"]);
	});

	// Break: a burst of steps plays every word in turn instead of jumping to the newest.
	it("keeps only the newest pending word and drops those between", () => {
		const { g, shown } = gate();
		g.push("A");
		vi.advanceTimersByTime(100);
		g.push("B");
		g.push("C");
		g.push("D");
		vi.advanceTimersByTime(2000);
		expect(shown).toEqual(["A", "D"]);
	});

	// Break: after 2s of quiet a new word still waits for a timer.
	it("paints a word at once when the current one is old enough", () => {
		const { g, shown } = gate();
		g.push("A");
		vi.advanceTimersByTime(2500);
		g.push("B");
		expect(shown).toEqual(["A", "B"]);
	});

	// Break: the pending word that equals the word on screen swaps in a no-op flash.
	it("does not repaint the same word", () => {
		const { g, shown } = gate();
		g.push("A");
		vi.advanceTimersByTime(100);
		g.push("B");
		g.push("A");
		vi.advanceTimersByTime(3000);
		expect(shown).toEqual(["A"]);
	});

	// Break: the next turn starts with the last turn's word held back.
	it("reset starts the next turn clean", () => {
		const { g, shown } = gate();
		g.push("A");
		g.reset();
		g.push("B");
		expect(shown).toEqual(["A", "B"]);
	});
});
