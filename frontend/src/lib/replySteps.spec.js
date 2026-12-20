import { describe, expect, it } from "vitest";
import {
	USED_A_TOOL,
	detailKind,
	plainStepLabel,
	readFields,
	replyStepsLine,
} from "./replySteps.js";
import { stepLabel } from "./toolLabels.js";

describe("replyStepsLine", () => {
	// Break: the folded line loses its time or its step count, the two things it exists to say.
	it("says how long it worked and how many steps", () => {
		expect(replyStepsLine({ seconds: 42, steps: 6 }).text).toBe("Worked 42 s \u00b7 6 steps");
		expect(replyStepsLine({ seconds: 192, steps: 1 }).text).toBe(
			"Worked 3 min 12 s \u00b7 1 step"
		);
	});
	it("counts the failed steps, and keeps the count off when the detail pref is off", () => {
		expect(replyStepsLine({ seconds: 9, steps: 3, failed: 1 }).failed).toBe(1);
		const off = replyStepsLine({ seconds: 9, steps: 3, failed: 1, showDetail: false });
		expect(off).toMatchObject({ text: "Worked 9 s", failed: 0, expandable: false });
	});
	it("words a stopped turn", () => {
		expect(replyStepsLine({ seconds: 5, steps: 2, tone: "stopped" }).text).toBe(
			"Stopped after 5 s \u00b7 2 steps"
		);
	});
});

describe("plainStepLabel", () => {
	// Break: a runtime tool id reaches the screen as a step label.
	it("never shows a tool id, and the table's generic word becomes 'Used a tool'", () => {
		for (const id of ["mcp__runtime__read", "jarvis__get_list", "some_tool_name", "", null])
			expect(plainStepLabel(id)).toBe(USED_A_TOOL);
		expect(plainStepLabel(stepLabel("mcp__runtime__read"))).toBe(USED_A_TOOL);
		expect(plainStepLabel("Looking up records")).toBe("Looking up records");
		expect(plainStepLabel("GitHub could not push to version-16-hotfix")).toContain("GitHub");
	});
});

describe("step details", () => {
	it("sorts a row into its detail kind", () => {
		expect(detailKind({ tool_name: "computer_shell" })).toBe("shell");
		expect(detailKind({ tool_name: "jarvis__get_list" })).toBe("read");
		expect(detailKind({ tool_name: "mcp__runtime__read" })).toBe("other");
	});
	it("reads plain fields from a get_list row", () => {
		const row = {
			tool_name: "jarvis__get_list",
			tool_args: JSON.stringify({
				doctype: "Sales Invoice",
				filters: { status: "Unpaid" },
				fields: ["name", "customer"],
			}),
			tool_result: JSON.stringify({ ok: true, data: [{}, {}, {}] }),
		};
		expect(Object.fromEntries(readFields(row))).toEqual({
			DocType: "Sales Invoice",
			Filters: "status = Unpaid",
			Rows: "3",
			Fields: "name, customer",
		});
	});
});
