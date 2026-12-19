import { describe, it, expect } from "vitest";
import { filterTemplates, makerLine, metaLine } from "./templateCards";

const t = (extra) => ({ template_name: "A", summary: "", origin: "Site", counts: {}, ...extra });

describe("templateCards", () => {
	it("says Ready-made, Yours or Shared by <name>, never Aerele", () => {
		expect(makerLine(t({ origin: "Aerele", by: "Aerele Admin" }))).toBe("Ready-made");
		expect(makerLine(t({ mine: true, by: "Me" }))).toBe("Yours");
		expect(makerLine(t({ by: "Sowmya R" }))).toBe("Shared by Sowmya R");
	});
	it("writes the meta line with singular for one and skips zero parts", () => {
		expect(metaLine(t({ counts: { routines: 4, stacks: 1, questions: 1 } }))).toBe(
			"4 routines · 1 stack · Asks 1 question"
		);
		expect(metaLine(t({ counts: { routines: 1, stacks: 0, questions: 2 } }))).toBe(
			"1 routine · Asks 2 questions"
		);
	});
	it("filters by the pill and the search", () => {
		const list = [
			t({ template_name: "Chase", origin: "Aerele" }),
			t({ template_name: "Mine", summary: "weekly chase" }),
		];
		expect(filterTemplates(list, "mine", "").map((x) => x.template_name)).toEqual(["Mine"]);
		expect(
			filterTemplates([{ ...list[0], module: "Stock" }, list[1]], "Stock", "")
		).toHaveLength(1);
		expect(filterTemplates(list, "all", "CHASE")).toHaveLength(2);
	});
});
