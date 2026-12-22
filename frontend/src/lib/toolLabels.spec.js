import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
	GENERIC_STEP,
	STEP_LABELS,
	bareToolName,
	printableTool,
	recordLine,
	recordTypeOf,
	stepLabel,
	stepLabelFor,
	workingLine,
} from "./toolLabels";
import { plainToolLabel, receiptView } from "./actionSummary";

// The contract file is the tool list of the whole product: a new tool lands here by itself.
const CONTRACT = JSON.parse(
	readFileSync(path.resolve(process.cwd(), "../jarvis/tools/tool-names.json"), "utf8")
);
const TOOLS = CONTRACT.tools;
const OUTCOMES = ["confirmed", "auto_applied", "failed", "discarded", "cancelled", "unknown"];

function showsAName(text, tool) {
	return text.includes(tool) || /[a-z]+_[a-z]+/.test(text) || text.includes("jarvis__");
}

describe("tool labels", () => {
	it("reads the whole tool contract", () => {
		expect(TOOLS.length).toBeGreaterThan(100);
	});

	it("no tool in the contract ever reads as its own name", () => {
		for (const tool of TOOLS) {
			for (const id of [tool, `jarvis__${tool}`]) {
				const label = stepLabel(id);
				expect(label, id).toBeTruthy();
				expect(showsAName(label, tool), `${id} -> ${label}`).toBe(false);
			}
		}
	});

	it("the card headline and every receipt of every tool read as words", () => {
		for (const tool of TOOLS) {
			expect(showsAName(plainToolLabel(tool), tool), tool).toBe(false);
			for (const outcome of OUTCOMES) {
				const title = receiptView(tool, {}, null, outcome).title;
				expect(showsAName(title, tool), `${tool} ${outcome} -> ${title}`).toBe(false);
			}
		}
	});

	it("a tool nobody mapped reads Working, never its name", () => {
		expect(stepLabel("brand_new_tool")).toBe(GENERIC_STEP);
		expect(stepLabel("jarvis__brand_new_tool")).toBe(GENERIC_STEP);
		expect(stepLabel("")).toBe(GENERIC_STEP);
		expect(stepLabel(undefined)).toBe(GENERIC_STEP);
		expect(stepLabel("constructor")).toBe(GENERIC_STEP);
	});

	it("the computer and memory tools have their own words", () => {
		for (const tool of TOOLS.filter(
			(t) => t.startsWith("computer_") || ["recall", "remember"].includes(t)
		)) {
			expect(STEP_LABELS[tool], tool).toBeTruthy();
			expect(stepLabel(tool), tool).not.toBe(GENERIC_STEP);
		}
		expect(stepLabel("recall")).toBe("Checking what I remember");
		expect(stepLabel("remember")).toBe("Saving a note to memory");
		expect(stepLabel("jarvis__computer_open")).toBe("Opening the computer");
	});

	it("no label has a dash or a tool word", () => {
		for (const label of Object.values(STEP_LABELS)) {
			expect(label).not.toMatch(/[–—]|_/);
		}
	});
});

describe("the open-computer receipt", () => {
	it("says what happened, never Ran a record", () => {
		const t = (outcome) => receiptView("computer_open", { files: [] }, null, outcome).title;
		expect(t("confirmed")).toBe("Opened the computer");
		expect(t("auto_applied")).toBe("Opened the computer");
		expect(t("failed")).toBe("Could not open the computer");
		expect(t("discarded")).toBe("Did not open the computer");
		for (const outcome of OUTCOMES) expect(t(outcome)).not.toMatch(/Ran|record/);
	});

	it("a failed open shows the plain sentence from the pool", () => {
		const result = {
			ok: false,
			error: { message: "The computer is in use right now. Try again in a few minutes." },
		};
		const view = receiptView("computer_open", {}, result, "failed");
		expect(view.error).toBe("The computer is in use right now. Try again in a few minutes.");
	});
});

describe("the page-action receipt", () => {
	it("a confirmed sign-in reads Signed in to the host, never Ran a record", () => {
		const args = { action: "login", host: "quotes.toscrape.com" };
		const data = { host: "quotes.toscrape.com", signed_in_as: "asha_test" };
		const t = (outcome) =>
			receiptView("computer_act", args, { ok: true, data }, outcome).title;
		expect(t("confirmed")).toBe("Signed in to quotes.toscrape.com");
		expect(t("failed")).toBe("Could not sign in");
		expect(t("discarded")).toBe("Sign-in card closed");
		for (const outcome of OUTCOMES) expect(t(outcome)).not.toMatch(/Ran|record/);
	});

	it("any other confirmed page action reads Used the page", () => {
		expect(receiptView("computer_act", { action: "click" }, null, "confirmed").title).toBe(
			"Used the page"
		);
	});
});

describe("stepLabelFor reads the arguments of a computer row", () => {
	const cases = [
		["computer_browse", { host: "insider.frappe.cloud" }, "Opening insider.frappe.cloud"],
		["computer_browse", { url: "https://a.example.com/x?y=1" }, "Opening a.example.com"],
		["computer_browse", {}, "Opening a web page"],
		["computer_look", {}, "Reading the page"],
		["computer_screenshot", {}, "Checking the screen"],
		["computer_act", { action: "click", ref: "e94" }, "Clicking on the page"],
		["computer_act", { action: "type", ref: "e7", text: "hunter2" }, "Typing in a field"],
		["jarvis__computer_act", { action: "press", key: "Enter" }, "Pressing Enter"],
		["computer_act", { action: "press", key: "Tab" }, "Pressing Tab"],
		["computer_act", { action: "press", key: "a secret phrase" }, "Pressing a key"],
		["computer_act", { action: "login", submit: true }, "Signing in"],
		["computer_act", { action: "upload", ref: "e3" }, "Attaching a file"],
		["computer_act", { action: "select", ref: "e4" }, "Choosing an option"],
		["computer_act", { action: "wiggle" }, "Using the page"],
		["computer_act", null, "Using the page"],
		["computer_shell", { cmd: "ls" }, "Running a command on the computer"],
	];
	it.each(cases)("%s %j reads %s, never a ref or typed text", (tool, args, words) => {
		expect(stepLabelFor(tool, args)).toBe(words);
		expect(workingLine(tool, { args })).toBe(`${words}\u2026`);
		expect(words).not.toMatch(/\be\d+\b|hunter2|secret|[\u2013\u2014]/);
	});
});

describe("the working line", () => {
	it("names the record type from the arguments", () => {
		expect(workingLine("get_list", { args: { doctype: "Item Reorder" } })).toBe(
			"Looking up Item Reorder\u2026"
		);
		expect(workingLine("query", { args: { spec: { from: "Bin" } } })).toBe(
			"Looking up Bin\u2026"
		);
		expect(workingLine("get_doc", { args: { doctype: "Item", name: "ITEM-0042" } })).toBe(
			"Opening Item ITEM-0042\u2026"
		);
		expect(workingLine("jarvis__get_list", { args: { doctype: "Sales Order" } })).toBe(
			"Looking up Sales Order\u2026"
		);
		expect(workingLine("jarvis__create_doc", { args: { doctype: "Sales Order" } })).toBe(
			"Drafting a Sales Order\u2026"
		);
		expect(
			workingLine("jarvis__create_doc", { args: { values: { doctype: "Quotation" } } })
		).toBe("Drafting a Quotation\u2026");
	});

	it("the arguments win over the title", () => {
		const line = workingLine("jarvis__get_list", {
			args: { doctype: "Customer" },
			title: "get_list Sales Invoice",
		});
		expect(line).toBe("Looking up Customer\u2026");
	});

	it("falls back to the title of the call, with or without the prefix", () => {
		const title = "jarvis__get_list Sales Invoice";
		expect(workingLine("jarvis__get_list", { title })).toBe("Looking up Sales Invoice\u2026");
		expect(workingLine("get_list", { title: "get_list Sales Invoice" })).toBe(
			"Looking up Sales Invoice\u2026"
		);
	});

	it("never leaves a hole: no record type reads the plain label", () => {
		expect(workingLine("jarvis__get_list")).toBe("Looking up records\u2026");
		expect(workingLine("jarvis__create_doc", { title: "create_doc" })).toBe(
			"Drafting a record\u2026"
		);
		expect(workingLine("jarvis__get_list", { args: { doctype: "" } })).toBe(
			"Looking up records\u2026"
		);
	});

	it("a value that is data, not a record type, is not shown", () => {
		const bad = ['{"a": 1}', 'x = "y"', "a".repeat(80), 42, null, ["Sales Order"]];
		for (const doctype of bad) {
			expect(recordTypeOf("jarvis__get_list", { doctype }, "")).toBe("");
		}
		expect(workingLine("jarvis__get_list", { title: 'get_list {"doctype": "X"}' })).toBe(
			"Looking up records\u2026"
		);
	});

	it("only a DocType-like name is shown: no punctuation, no replace pattern (SEC F3)", () => {
		const bad = [
			"Your session ended, sign in again",
			"Sales Order. Sign in at evil.example",
			"$& Sales Order",
			"$` x",
			"Sales-Order",
			"Sales_Order",
		];
		for (const doctype of bad) {
			expect(recordTypeOf("jarvis__get_list", { doctype }, "")).toBe("");
			expect(workingLine("jarvis__get_list", { args: { doctype } })).toBe(
				"Looking up records\u2026"
			);
		}
		expect(workingLine("jarvis__get_list", { args: { doctype: "Sales Order 2" } })).toBe(
			"Looking up Sales Order 2\u2026"
		);
	});

	it("a report tool names the report", () => {
		expect(
			workingLine("jarvis__run_report", { args: { report_name: "Sales Register" } })
		).toBe("Running the Sales Register report\u2026");
		expect(workingLine("jarvis__run_report", { args: { doctype: "Sales Invoice" } })).toBe(
			"Running the report\u2026"
		);
	});

	it("keeps the words of the tools only the live line knows", () => {
		expect(workingLine("browser")).toBe("Browsing the web\u2026");
		expect(workingLine("compute")).toBe("Working out the numbers\u2026");
		expect(workingLine("jarvis__brand_new_tool")).toBe("Working\u2026");
		expect(workingLine("")).toBe("");
	});

	it("is one line: no tool name ever reaches it", () => {
		for (const tool of TOOLS) {
			const line = workingLine(`jarvis__${tool}`, { args: { doctype: "Sales Order" } });
			expect(showsAName(line, tool), `${tool} -> ${line}`).toBe(false);
			expect(line).not.toContain("\n");
		}
	});

	it("a finished row reads its record type only when its arguments carry one", () => {
		expect(recordLine("jarvis__get_doc", { doctype: "Sales Invoice", name: "SINV-1" })).toBe(
			"Opening Sales Invoice SINV-1"
		);
		expect(recordLine("jarvis__get_doc", { name: "SINV-1" })).toBe("");
		expect(recordLine("jarvis__send_email", { doctype: "Sales Invoice" })).toBe("");
	});
});

describe("a runtime tool id never reaches a label", () => {
	// The word is built from parts: the source may hold it in exactly one place.
	const WORD = "open" + "claw";
	const ID = `mcp__${WORD}__read`;
	const BRIDGED = `mcp__${WORD}__jarvis__get_doc`;

	it("reads as plain words, never the id or the word", () => {
		for (const tool of [ID, BRIDGED, `mcp__${WORD}__something_new`]) {
			const labels = [
				stepLabel(tool),
				stepLabelFor(tool, {}),
				workingLine(tool),
				workingLine(tool, { title: `${tool} x` }),
				recordLine(tool, {}),
				printableTool(tool),
				bareToolName(tool),
			];
			for (const label of labels) {
				expect(label.toLowerCase()).not.toContain(WORD);
				expect(label).not.toContain("mcp__");
			}
		}
		expect(stepLabel(ID)).toBe("Reading a file");
		expect(stepLabel(BRIDGED)).toBe(stepLabel("get_doc"));
		expect(stepLabel(`mcp__${WORD}__something_new`)).toBe(GENERIC_STEP);
		expect(printableTool("jarvis__get_doc")).toBe("jarvis__get_doc");
	});

	it("the receipt of such a tool does not carry it either", () => {
		expect(JSON.stringify(receiptView(ID, {}, null, "confirmed")).toLowerCase()).not.toContain(
			WORD
		);
	});
});
