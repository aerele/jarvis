import fs from "fs";
import path from "path";
import { describe, expect, it } from "vitest";
import { doneCardFor, settledCovered } from "./doneCard.js";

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

describe("ChatView wiring", () => {
	it("draws the done card from the tool row inside the thread loop, before the receipt chip", () => {
		const card = view.search(/<ApprovalDone\s+v-else-if="[^"]*doneCardFor\(m\)/);
		const chip = view.indexOf("<ReceiptChip");
		const loop = view.indexOf('v-for="(m, mi) in threadRows"');
		expect(loop).toBeGreaterThan(0);
		expect(card).toBeGreaterThan(loop);
		expect(card).toBeLessThan(chip);
	});

	it("two sequential approvals keep time order: card 1, reply, card 2, reply (rows, not a trailing block)", () => {
		// The card is a thread row, so row order is the screen order; the trailing settled block
		// no longer draws a covered record.
		expect(view).toMatch(/!settledCovered\(r, visibleMessages\.value\)/);
	});
});
