import { describe, expect, it } from "vitest";
import {
	FAILED_ROW_H,
	LIST_H,
	ROW_H,
	VISIBLE_ROWS,
	foldedOf,
	isRecordsCard,
	viewOf,
} from "./recordsCardView.js";

import { taskCard } from "./recordsCardFixture.js";
const made = (n) =>
	Object.fromEntries(
		Array.from({ length: n }, (_, i) => [
			String(i),
			{ s: "created", doctype: "Task", name: `TASK-${i}` },
		])
	);

describe("recordsCardView", () => {
	// Break: an old card (no rowwise stamp) or a one-record card would draw the many-records card.
	it("only a rowwise batch_create card with records is a records card", () => {
		expect(isRecordsCard(taskCard(3))).toBe(true);
		expect(isRecordsCard({ ...taskCard(3), rowwise: undefined })).toBe(false);
		expect(isRecordsCard({ kind: "create" })).toBe(false);
	});

	// Break: the sizes drift from the B0 math (row 40, list 12 rows = 480, +header = 520).
	it("keeps the B0 sizes", () => {
		expect(ROW_H).toBe(40);
		expect(FAILED_ROW_H).toBe(56);
		expect(VISIBLE_ROWS).toBe(12);
		expect(LIST_H + ROW_H).toBe(520);
	});

	// Break: B1 words (one total, always; the button follows the ticks).
	it("review: Create 47 Tasks, 47 of 47 selected, Draft; unticking follows the count", () => {
		const v = viewOf(taskCard(), {}, {});
		expect(v.phase).toBe("review");
		expect(v.title).toBe("Create 47 Tasks");
		expect(v.status).toBe("47 of 47 selected");
		expect(v.primary).toBe("Create 47 Tasks");
		expect(v.hint).toBe("Scroll for all 47");
		expect(v.badge).toBe("Draft");
		const two = viewOf(
			taskCard(),
			{},
			{ ticked: new Set(Array.from({ length: 45 }, (_, i) => i)) }
		);
		expect(two.primary).toBe("Create 45 Tasks");
		expect(two.status).toBe("45 of 47 selected");
		expect(two.title).toBe("Create 47 Tasks");
	});

	// Break: the columns are not the first record's own fields (subject then three details).
	it("columns: subject, then the next three fields, Priority as a pill", () => {
		const v = viewOf(taskCard(3), {}, {});
		expect(v.columns.subject).toBe("Subject");
		expect(v.columns.details.map((d) => [d.label, d.width, d.pill])).toEqual([
			["Issue", 64, false],
			["Priority", 80, true],
			["Project", 96, false],
		]);
		expect(v.rows[0].cells).toEqual(["#2898", "High", "Jarvis Chat"]);
	});

	// Break: B4 shows one count for the whole card and the breakdown, never per group.
	it("creating: 7 of 46 created, 1 failed, 1 removed, 37 waiting", () => {
		const rows = made(7);
		rows["7"] = { s: "failed", error: "Project Money is closed." };
		rows["8"] = { s: "removed" };
		const v = viewOf(taskCard(), { rows }, { running: true, current: 9 });
		expect(v.phase).toBe("running");
		expect(v.title).toBe("Creating 46 Tasks");
		expect(v.created).toBe(7);
		expect(v.requested).toBe(46);
		expect(v.status).toBe("1 failed, 1 removed, 37 waiting");
		expect(v.primary).toBe("Creating 9 of 46");
		expect(v.hint).toBe("You can keep chatting");
		expect(v.rows[9].state).toBe("creating");
		expect(v.rows[7].error).toBe("Project Money is closed.");
	});

	// Break: B5, some failed: the card keeps the failed rows on top and folds the created ones.
	it("some failed: Created 45 of 47 Tasks, Retry 2, failed rows first", () => {
		const rows = made(47);
		rows["3"] = { s: "failed", error: "Project Agents is closed." };
		rows["9"] = { s: "failed", error: "You can not create Tasks in Project Jarvis Chat." };
		const v = viewOf(taskCard(), { rows }, {});
		expect(v.phase).toBe("failed");
		expect(v.title).toBe("Created 45 of 47 Tasks");
		expect(v.badge).toBe("2 failed");
		expect(v.primary).toBe("Retry 2");
		const parts = foldedOf(v);
		expect(parts.top.map((r) => r.i)).toEqual([3, 9]);
		expect(parts.folded).toHaveLength(45);
	});

	// Break: the wording says "batch", "group" or "page" (the design has one list and one count).
	it("never says batch, group or page", () => {
		const rows = made(5);
		rows["5"] = { s: "failed", error: "x" };
		for (const v of [
			viewOf(taskCard(), {}, {}),
			viewOf(taskCard(), { rows }, {}),
			viewOf(taskCard(), { rows }, { running: true }),
		]) {
			const words = [v.title, v.status, v.primary, v.hint, v.badge].join(" | ");
			expect(words).not.toMatch(/batch|group|page/i);
		}
	});

	// Break: a mixed batch reads "records", and one record reads singular.
	it("nouns follow the doctype and the count", () => {
		const one = viewOf(taskCard(1), {}, {});
		expect(one.title).toBe("Create 1 Task");
		const mixed = taskCard(2);
		mixed.records[1].doctype = "Issue";
		expect(viewOf(mixed, {}, {}).title).toBe("Create 2 records");
	});

	// Break: search hides rows but never changes the one total.
	it("search filters the rows and leaves the total", () => {
		const v = viewOf(taskCard(), {}, { search: "overdue" });
		expect(v.shown.length).toBeLessThan(47);
		expect(v.title).toBe("Create 47 Tasks");
	});
});
