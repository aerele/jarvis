import { describe, expect, it } from "vitest";
import {
	USED_A_TOOL,
	detailKind,
	doneStepLabel,
	plainStepLabel,
	prettyJson,
	requestLines,
	replyStepsLine,
	stepRowCount,
	stepRowsMeta,
	stepTag,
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
		// The runtime prefix is stripped, so the reader tool reads as its plain words, not its id.
		expect(stepLabel("mcp__runtime__read")).toBe("Reading a file");
		expect(plainStepLabel(stepLabel("mcp__runtime__read"))).toBe("Reading a file");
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
	it("writes a flat request as key: value lines and a nested one as null (pretty JSON instead)", () => {
		const flat = JSON.stringify({ doctype: "Item", fields: ["name", "item_name"], limit: 20 });
		expect(requestLines(flat)).toEqual([
			["doctype", "Item"],
			["fields", "name, item_name"],
			["limit", "20"],
		]);
		expect(requestLines(JSON.stringify({ spec: { from: "Bin" } }))).toBeNull();
		expect(requestLines("{}")).toBeNull();
		expect(prettyJson('{"a":1}')).toBe('{\n  "a": 1\n}');
		expect(prettyJson("plain text")).toBe("plain text");
	});
});

describe("doneStepLabel", () => {
	const row = (tool_name, tool_args = {}, tool_result = {}) => ({
		tool_name,
		tool_args,
		tool_result,
	});
	it("reads finished steps in the past tense, with the object when the row holds it", () => {
		expect(
			doneStepLabel(row("jarvis__computer_file", { op: "write", path: "a/overdue.py" }), "x")
		).toBe("Wrote overdue.py");
		expect(
			doneStepLabel(row("jarvis__read_file", { path: "a/b.py" }), "Reading the file")
		).toBe("Read b.py");
		expect(
			doneStepLabel(row("jarvis__computer_shell"), "Running a command on the computer")
		).toBe("Ran a command on the computer");
		expect(
			doneStepLabel(
				row("jarvis__get_list", { doctype: "Sales Invoice" }, { data: [1, 2] }),
				""
			)
		).toBe("Looked up Sales Invoice");
		expect(doneStepLabel(row("get_doc", { doctype: "Item", name: "ITEM-0042" }), "")).toBe(
			"Opened Item ITEM-0042"
		);
		expect(doneStepLabel(row("query", { spec: { from: "Bin" } }), "")).toBe("Looked up Bin");
		expect(doneStepLabel(row("jarvis__get_list"), "Looking up records")).toBe(
			"Looked up records"
		);
		expect(doneStepLabel(row("jarvis__get_comments"), "Reading the comments")).toBe(
			"Read the comments"
		);
	});
	it("never shows a tool id", () => {
		expect(doneStepLabel(row("jarvis__weird_tool"), "Working")).toBe(USED_A_TOOL);
		expect(doneStepLabel(row("jarvis__weird_tool"), "jarvis__weird_tool")).toBe(USED_A_TOOL);
	});
});

// Stored results of owner chat gokevf62ne (read off the tool rows) and what a history page sends
// of a big one: the compact form keeps only named rows, so a list of 9 invoices-by-name-less rows
// came out as an empty list, which the old Rows field printed as "Rows 0".
describe("stepRowsMeta", () => {
	const coverage = (n) => ({ complete: true, has_more: false, limit: 50, returned: n });
	const read = (tool_name, result, extra = {}) => ({
		tool_name,
		tool_result: JSON.stringify(result),
		...extra,
	});
	it("counts the stored results of gokevf62ne", () => {
		expect(
			stepRowsMeta(read("get_list", { data: { coverage: coverage(0), rows: [] }, ok: true }))
		).toBe("No rows");
		expect(
			stepRowsMeta(read("query", { data: { rows: [], sql: "SELECT 1" }, ok: true }))
		).toBe("No rows");
		expect(stepRowsMeta(read("query", { error: { code: "InvalidArgumentError" } }))).toBe("");
	});
	it("counts a full list from its rows", () => {
		const rows = [{ name: "A" }, { name: "B" }, { name: "C" }];
		expect(
			stepRowsMeta(read("get_list", { data: { coverage: coverage(3), rows }, ok: true }))
		).toBe("3 rows");
		expect(stepRowsMeta(read("jarvis__get_list", { data: { rows: rows.slice(0, 1) } }))).toBe(
			"1 row"
		);
		expect(stepRowCount(read("query_report", { data: { result: rows } }))).toBe(3);
		expect(stepRowCount(read("get_comments", { message: rows }))).toBe(3);
		expect(stepRowCount(read("query_report", { data: rows }))).toBe(3);
	});
	it("a compact history result counts through coverage, never the trimmed row list", () => {
		const compact = { ok: true, data: { coverage: coverage(9), rows: [] } };
		expect(stepRowsMeta(read("get_list", compact, { tool_result_compact: 1 }))).toBe("9 rows");
		expect(stepRowsMeta(read("get_list", compact))).toBe("No rows");
		const noCoverage = { ok: true, data: { rows: [] } };
		expect(stepRowsMeta(read("query", noCoverage, { tool_result_compact: 1 }))).toBe("");
		expect(stepRowsMeta(read("query", noCoverage, { tool_result_compact: 1 }), false)).toBe(
			"No rows"
		);
	});
	it("says nothing for a read that is not a list or has no result", () => {
		expect(stepRowsMeta(read("get_doc", { data: { name: "X" } }))).toBe("");
		expect(stepRowsMeta({ tool_name: "get_list", tool_result: null })).toBe("");
		expect(stepRowsMeta({ tool_name: "get_list", tool_result: "not json" })).toBe("");
		expect(stepRowsMeta(read("get_list", { ok: false, data: { rows: [] } }))).toBe("");
	});
});

describe("stepTag", () => {
	it("shows the bare Jarvis tool name", () => {
		expect(stepTag({ tool_name: "get_list" })).toBe("get_list");
		expect(stepTag({ tool_name: "jarvis__recall" })).toBe("recall");
	});
	it("never shows a runtime id, ToolSearch or read", () => {
		expect(stepTag({ tool_name: "mcp__runtime__read" })).toBe("");
		expect(stepTag({ tool_name: "mcp__jarvis__get_list" })).toBe("");
		expect(stepTag({ tool_name: "ToolSearch" })).toBe("");
		expect(stepTag({ tool_name: "read" })).toBe("");
		expect(stepTag({})).toBe("");
	});
});
