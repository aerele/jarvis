import fs from "fs";
import path from "path";
import { describe, expect, it } from "vitest";
import {
	doneCardFor,
	rowCardOf,
	settleAnchorFor,
	settledCovered,
	settledSlots,
	settledUncovered,
} from "./doneCard.js";
import { withoutBlankLiveRows } from "./liveRow.js";

const view = fs.readFileSync(path.resolve(__dirname, "../views/ChatView.vue"), "utf8");

const task = (n, extra = {}) => ({
	role: "tool",
	tool_name: "create_doc",
	action_outcome: "confirmed",
	creation: "2026-12-21 09:53:00",
	tool_args: JSON.stringify({ doctype: "Task", values: { subject: "S" + n } }),
	tool_result: JSON.stringify({
		ok: true,
		data: { doctype: "Task", name: `TASK-2026-0004${n}` },
	}),
	...extra,
});

describe("done card from a confirmed tool row", () => {
	it("one record: title names it, one Open link to the record", () => {
		const c = doneCardFor(task(1));
		expect(c.state).toBe("done");
		expect(c.title).toBe("Created Task TASK-2026-00041");
		expect(c.result).toEqual({ label: "Open ↗", href: "/app/task/TASK-2026-00041" });
	});

	it("a batch stays one card: count title and one Open list link filtered to its records", () => {
		const created = [1, 2, 3].map((n) => ({ doctype: "Task", name: `TASK-${n}` }));
		const c = doneCardFor(
			task(1, {
				tool_name: "create_docs",
				tool_result: JSON.stringify({ ok: true, data: { created, count: 3 } }),
			})
		);
		expect(c.title).toBe("Created 3 Tasks");
		expect(c.result.label).toBe("Open list ↗");
		expect(decodeURIComponent(c.result.href)).toBe(
			'/app/task?name=["in",["TASK-1","TASK-2","TASK-3"]]'
		);
	});

	it("keeps the receipt chip for rows without a card", () => {
		expect(doneCardFor(task(1, { action_outcome: "auto_applied" }))).toBeNull();
		expect(doneCardFor(task(1, { action_outcome: "discarded" }))).toBeNull();
		expect(doneCardFor(task(1, { draft_receipt: true }))).toBeNull();
		expect(doneCardFor(task(1, { tool_name: "send_email" }))).toBeNull();
	});

	it("the session record is hidden once its own tool row is in the thread", () => {
		const rec = {
			state: "done",
			tool: "create_doc",
			result: { label: "TASK-2026-00041", href: "" },
		};
		expect(settledCovered(rec, [])).toBe(false);
		expect(settledCovered(rec, [task(2)])).toBe(false);
		expect(settledCovered(rec, [task(1)])).toBe(true);
	});
});

describe("a session record next to the thread rows", () => {
	const rec = (token, extra = {}) => ({
		token,
		state: "done",
		tool: "create_doc",
		after: "A1",
		result: { label: "", href: "" },
		...extra,
	});

	it("sits under the row it was answered under, so the live row that follows is below it", () => {
		// thread: reply A1 (parked the card), then the continuation's loader row
		const slots = settledSlots([rec("t1")], ["A1", "__inflight__"]);
		expect(slots.byRow.A1.map((r) => r.token)).toEqual(["t1"]);
		expect(slots.byRow["__inflight__"]).toBeUndefined();
		expect(slots.trailing).toEqual([]);
	});

	it("a record whose row is gone, or that has none, stays after the thread", () => {
		const slots = settledSlots(
			[rec("t1", { after: "GONE" }), rec("t2", { after: "" })],
			["A1"]
		);
		expect(slots.trailing.map((r) => r.token)).toEqual(["t1", "t2"]);
		expect(slots.byRow).toEqual({});
	});

	it("card 1 and card 2 each stay in the slot of their own reply", () => {
		const slots = settledSlots(
			[rec("t1", { after: "A1" }), rec("t2", { after: "A2" })],
			["A1", "T1", "C1", "A2", "__inflight__"]
		);
		expect(slots.byRow.A1.map((r) => r.token)).toEqual(["t1"]);
		expect(slots.byRow.A2.map((r) => r.token)).toEqual(["t2"]);
	});

	it("one tool row covers one record: two cards of one tool, one row so far, show one card", () => {
		const rows = [{ name: "A1" }, task(1, { name: "T1" })];
		const both = [rec("t1"), rec("t2")];
		expect(settledUncovered(both, rows).map((r) => r.token)).toEqual(["t2"]);
		expect(settledUncovered(both, [...rows, task(2, { name: "T2" })])).toEqual([]);
	});

	it("an older approval of the same tool, above the anchor, does not hide a new record", () => {
		const rows = [task(1, { name: "T0" }), { name: "A1" }];
		expect(settledCovered(rec("t1"), rows)).toBe(false);
		expect(settledCovered(rec("t1"), [...rows, task(1, { name: "T1" })])).toBe(true);
	});
});

describe("two cards parked by one turn", () => {
	it("the second card's own row covers its record even though it sits above the reply the record was answered under", () => {
		// rows as saved: reply A1, both cards' rows (parked in the same turn), then the reply to card 1
		const rows = [
			{ name: "A1" },
			task(1, { name: "TP1", tool_call_id: "tok1" }),
			task(2, { name: "TP2", tool_call_id: "tok2" }),
			{ name: "C1" },
		];
		const rec1 = { token: "tok1", state: "done", tool: "create_doc", after: "A1" };
		const rec2 = { token: "tok2", state: "done", tool: "create_doc", after: "C1" };
		expect(settledUncovered([rec1, rec2], rows)).toEqual([]);
		// card 2's row is not there yet: card 1's row does not stand in for it
		expect(settledUncovered([rec1, rec2], rows.slice(0, 2))).toEqual([rec2]);
	});
});

describe("the row a record is drawn under", () => {
	const all = [
		{ name: "U1", role: "user" },
		{ name: "A1", role: "assistant" },
		{ name: "TP1", role: "tool", tool_call_id: "tok1" },
		{ name: "TP2", role: "tool", tool_call_id: "tok2" },
		{ name: "C1", role: "assistant" },
	];
	const shown = (hide) => all.filter((r) => !hide.includes(r.name));

	it("a card saved before a later reply is drawn above that reply, where its saved row will draw it", () => {
		// card 1 is done (its row is shown), card 2 is still pending (its row is hidden)
		expect(settleAnchorFor("tok2", all, shown(["TP2"]))).toBe("TP1");
		expect(settleAnchorFor("tok1", all, shown(["TP1", "TP2"]))).toBe("A1");
	});

	it("a card with no saved row yet goes under the last row of the thread", () => {
		expect(settleAnchorFor("live", all, shown(["TP1", "TP2"]))).toBe("C1");
		expect(settleAnchorFor("live", [], [])).toBe("");
	});
});

describe("the hand-off from the session record to the saved tool row", () => {
	it("a confirm reply that names no record to link keeps the record's own words", () => {
		expect(rowCardOf("create_doc", { ok: true, name: "TASK-1" })).toBeNull();
		expect(rowCardOf("send_email", { ok: true, data: { name: "X" } })).toBeNull();
		expect(
			rowCardOf("create_doc", { ok: true, data: { doctype: "Task", name: "TASK-1" } }).title
		).toBe("Created Task TASK-1");
	});

	it("the confirm reply draws the same words as the row saved for it, so nothing changes at the swap", () => {
		const reply = {
			ok: true,
			data: { doctype: "Task", name: "TASK-2026-00041" },
			queued: true,
		};
		const fromReply = rowCardOf("create_doc", reply);
		const fromRow = doneCardFor(task(1));
		expect(fromReply.title).toBe(fromRow.title);
		expect(fromReply.result).toEqual(fromRow.result);
	});
});

describe("done card of a one-card create (rows made one by one)", () => {
	const row = (data) =>
		task(1, {
			tool_args: JSON.stringify({ docs: [] }),
			tool_result: JSON.stringify({ ok: true, data }),
		});
	const made = (n) =>
		Array.from({ length: n }, (_, i) => ({ doctype: "Task", name: `TASK-2026-${100 + i}` }));

	// Break: the folded card of a finished one-card create loses its one link to exactly these rows.
	it("all done: Created 47 Tasks, Open list filtered to the names, the id range", () => {
		const c = doneCardFor(row({ created: made(47), count: 47, requested: 47, failed: [] }));
		expect(c.title).toBe("Created 47 Tasks");
		expect(c.result.label).toBe("Open list ↗");
		expect(c.result.href).toContain("/app/task?name=");
		expect(c.sub).toBe(
			"TASK-2026-100 to TASK-2026-146, in the Task list filtered to these 47"
		);
	});

	// Break: a card that ended with failures reads as if every row was made.
	it("some failed: Created 45 of 47 Tasks and says how many failed", () => {
		const c = doneCardFor(
			row({
				created: made(45),
				count: 45,
				requested: 47,
				failed: [
					{ index: 3, error: "x" },
					{ index: 9, error: "y" },
				],
			})
		);
		expect(c.title).toBe("Created 45 of 47 Tasks");
		expect(c.sub).toContain("2 failed");
	});
});

describe("the loader of the turn after an answered card", () => {
	const blank = { name: "C1", role: "assistant", content: "", streaming: true };

	it("is held back while the answer is in flight: only the blank live row goes", () => {
		const rows = [
			{ name: "U1", role: "user", content: "hi" },
			{ name: "A1", role: "assistant", content: "Here you go", streaming: false },
			{ name: "A2", role: "assistant", content: "typing", streaming: true },
			{ name: "E1", role: "assistant", content: "", streaming: true, error: "boom" },
			blank,
		];
		expect(withoutBlankLiveRows(rows).map((r) => r.name)).toEqual(["U1", "A1", "A2", "E1"]);
		// the row parked for background recovery carries its own copy, so it stays
		expect(withoutBlankLiveRows(rows, "C1").map((r) => r.name)).toContain("C1");
	});
});

describe("ChatView wiring", () => {
	it("draws the done card from the tool row inside the thread loop, before the receipt chip", () => {
		const card = view.search(/<ApprovalDone\s+v-else-if="[^"]*doneCardFor\(m\)/);
		const chip = view.indexOf("<ReceiptChip");
		const loop = view.indexOf('v-for="(m, mi) in threadRows"');
		expect(loop).toBeGreaterThan(0);
		expect(card).toBeGreaterThan(loop);
		expect(card).toBeLessThan(chip);
	});

	it("draws the session record inside the thread loop, under its row, not only in the trailing block", () => {
		const loop = view.indexOf('v-for="(m, mi) in threadRows"');
		const slot = view.indexOf('v-for="rec in settledBySlot.byRow[m.name]"');
		const trailing = view.indexOf('v-for="rec in settledBySlot.trailing"');
		const pending = view.indexOf('<template v-for="(pa, pi) in visiblePendingActions"');
		expect(slot).toBeGreaterThan(loop);
		expect(slot).toBeLessThan(trailing);
		expect(trailing).toBeLessThan(pending);
		expect(view).toMatch(/settledUncovered\(\s*settledApprovals\.value\.filter/);
	});

	// Break: the settled-this-session done card drops the id range and "k failed" line the saved row shows.
	it("the session's done card carries the row card's sub line", () => {
		expect(view).toMatch(/sub: \(rec\.rowCard && rec\.rowCard\.sub\) \|\| ""/);
	});

	it("takes the anchor at the click: Confirm, Approve and run, and Discard each note it", () => {
		expect(view.match(/noteSettleAnchor\(token\);/g)).toHaveLength(3);
	});

	it("holds the loader of THIS chat until a Confirm, Approve and run or draft Create is drawn (not a Discard)", () => {
		// Confirm, Approve and run, and the draft panel's apply (applyDraft) hold; Discard does not
		expect(view.match(/holdLoader\(view\.conversation\);/g)).toHaveLength(3);
		expect(view.match(/releaseLoader\(view\.conversation\);/g)).toHaveLength(3);
		expect(view).toMatch(/loaderHolds\.value\[currentId\.value\]/);
		expect(view).toMatch(/withoutBlankLiveRows\(visibleMessages\.value, recovering/);
	});
});
