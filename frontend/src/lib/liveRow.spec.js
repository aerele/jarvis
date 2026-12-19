import { describe, expect, it } from "vitest";
import { INFLIGHT_ROW, createHeadingLatch, isSessionTurn, keepLiveRow, rowKey } from "./liveRow";
import { SESSION_PREP, isPreparingSession, liveBox } from "./liveTurn";

const IDLE = "Thinking…";
const head = (view) => view.rows.find((r) => r.state === "current").text;

describe("rowKey", () => {
	it("keeps one key from the placeholder to the real row to the settled row", () => {
		const rowKeys = {};
		const before = rowKey({ name: INFLIGHT_ROW }, rowKeys, "turn-3");
		rowKeys["MSG-1"] = "turn-3"; // run:start
		expect(rowKey({ name: "MSG-1" }, rowKeys, "turn-4")).toBe(before);
		// a reload hands back a new object with the same name: still the same key
		expect(rowKey({ name: "MSG-1", content: "x" }, rowKeys, "turn-9")).toBe(before);
	});
	it("a row that never had a placeholder keys by its name", () => {
		expect(rowKey({ name: "OLD-1" }, {}, "turn-1")).toBe("OLD-1");
	});
});

describe("isSessionTurn: Preparing your session only on a fresh session", () => {
	const user = { role: "user", name: "U1" };
	const reply1 = { role: "assistant", name: "A1" };
	const view = (opts) => {
		const turn = isSessionTurn(opts);
		return isPreparingSession({ sessionTurn: turn }) ? SESSION_PREP.text : IDLE;
	};
	it("shows on the first turn of a chat", () => {
		expect(isSessionTurn({ messages: [user], ownName: null })).toBe(true);
		expect(
			isSessionTurn({ messages: [user, { role: "assistant", name: "A1" }], ownName: "A1" })
		).toBe(true);
	});
	it("never shows on the second turn of the same conversation", () => {
		const second = [user, reply1, { role: "user", name: "U2" }];
		expect(isSessionTurn({ messages: second, ownName: null })).toBe(false);
		expect(
			isSessionTurn({
				messages: [...second, { role: "assistant", name: "A2" }],
				ownName: "A2",
			})
		).toBe(false);
		expect(view({ messages: second, ownName: null })).toBe(IDLE);
	});
	it("shows on a re-minted session when the server says it is waking", () => {
		expect(isSessionTurn({ waking: true, messages: [user, reply1], ownName: null })).toBe(
			true
		);
	});
});

describe("heading latch", () => {
	const mk = (state) => (allowPrep) =>
		liveBox({
			steps: state.steps || [],
			candidate: state.candidate || "",
			activeTools: [],
			idleText: IDLE,
			override: allowPrep && state.prep ? SESSION_PREP : null,
		});
	const run = (latch, state) => latch.apply("t1", mk(state), { idle: IDLE });

	it("Preparing, then Thinking, then a step, and never back", () => {
		const latch = createHeadingLatch();
		const seen = [
			run(latch, { prep: true }),
			run(latch, { prep: true }),
			run(latch, {}), // run:start reset the waking signal
			run(latch, { prep: true }), // a late re-evaluation must not flip back
			run(latch, { steps: [{ text: "Looking up customers", slot: null }] }),
			run(latch, {}), // a reload cleared the steps
			run(latch, { prep: true }),
		].map(head);
		expect(seen).toEqual([
			SESSION_PREP.text,
			SESSION_PREP.text,
			IDLE,
			IDLE,
			"Looking up customers",
			"Looking up customers",
			"Looking up customers",
		]);
	});

	it("a second turn starts fresh under its own key", () => {
		const latch = createHeadingLatch();
		latch.apply("a", mk({ steps: [{ text: "Step", slot: null }] }), { idle: IDLE });
		const v = latch.apply("b", mk({}), { idle: IDLE });
		expect(head(v)).toBe(IDLE);
	});

	it("an override (recovery, compaction) passes through untouched", () => {
		const latch = createHeadingLatch();
		latch.apply("t", mk({ steps: [{ text: "Step", slot: null }] }), { idle: IDLE });
		const over = () =>
			liveBox({ idleText: IDLE, override: { text: "Reorganising this chat" } });
		const v = latch.apply("t", over, { idle: IDLE, overridden: true });
		expect(head(v)).toBe("Reorganising this chat");
	});
});

describe("keepLiveRow: a mid-turn reload does not rewind the row being streamed", () => {
	it("keeps the object and its fresher text, takes the server's other fields", () => {
		const live = { name: "A2", role: "assistant", content: "Hello wor", streaming: true };
		const held = [{ name: "U", role: "user" }, live];
		const fromServer = [
			{ name: "U", role: "user" },
			{ name: "A2", role: "assistant", content: "Hel", streaming: true, run_id: "R1" },
		];
		const out = keepLiveRow(held, fromServer, "A2");
		expect(out[1]).toBe(live);
		expect(out[1].content).toBe("Hello wor");
		expect(out[1].run_id).toBe("R1");
		expect(out[0]).toBe(fromServer[0]);
	});
	it("takes the saved row once the server has settled it", () => {
		const held = [{ name: "A2", content: "Hello wor", streaming: true }];
		const saved = [{ name: "A2", content: "Hello world.", streaming: false }];
		expect(keepLiveRow(held, saved, "A2")[0].content).toBe("Hello world.");
	});
	it("does nothing when no turn is live", () => {
		const rows = [{ name: "A1", content: "x" }];
		expect(keepLiveRow([{ name: "A1", streaming: true }], rows, null)).toBe(rows);
	});
});

import { IDLE_WORDS, idleWordAt, isWorkingRow, loaderWord } from "@/lib/liveRow";

describe("loader word (C-20)", () => {
	const idleView = { mode: "live", rows: [{ text: "Thinking…", state: "current" }] };
	// Break: the word never turns before the first tool, or it shows narration as the label.
	it("rotates the idle words every few seconds before a tool runs", () => {
		expect(idleWordAt(0)).toBe(IDLE_WORDS[0]);
		expect(idleWordAt(3)).toBe(IDLE_WORDS[1]);
		expect(idleWordAt(6)).toBe(IDLE_WORDS[2]);
		expect(idleWordAt(9)).toBe(IDLE_WORDS[0]);
		expect(loaderWord({ view: idleView, tick: 3 })).toBe(IDLE_WORDS[1]);
	});
	it("says the tool label, without its ellipsis, while a tool runs", () => {
		const view = {
			mode: "live",
			rows: [{ text: "Checking Sales Invoices…", state: "current" }],
		};
		expect(loaderWord({ view, toolPhrase: "Checking Sales Invoices…", tick: 7 })).toBe(
			"Checking Sales Invoices"
		);
	});
	it("turns the idle words between steps, not the last step's label", () => {
		const stale = { mode: "live", rows: [{ text: "Opening Customer…", state: "current" }] };
		expect(loaderWord({ view: stale, toolPhrase: "", tick: 0 })).toBe(IDLE_WORDS[0]);
	});
	it("keeps Preparing your session as its own word", () => {
		const view = {
			mode: "live",
			rows: [{ text: "Preparing your session", state: "current" }],
		};
		expect(loaderWord({ view, tick: 4 })).toBe("Preparing your session");
	});
	// Break: stopped or failed rows stay stuck on the loader and hide their text.
	it("a row is working only while streaming and not failed or stopped", () => {
		expect(isWorkingRow({ name: "a", streaming: true })).toBe(true);
		expect(isWorkingRow({ name: "a", streaming: true, error: "x" })).toBe(false);
		expect(isWorkingRow({ name: "a", streaming: true, stopped: 1 })).toBe(false);
		expect(isWorkingRow({ name: "a", streaming: false })).toBe(false);
		expect(isWorkingRow({ name: "__inflight__", streaming: true })).toBe(true);
	});
});

describe("loaderWord while queued", () => {
	// Break: the user sees "Queued, 1 ahead" in the reply row.
	it("shows an idle word, never the queue label", () => {
		const view = { mode: "queued", label: "Queued, 1 ahead" };
		expect(IDLE_WORDS).toContain(loaderWord({ view, tick: 0 }));
		expect(loaderWord({ view, tick: 4 })).toBe(idleWordAt(4));
	});
});
