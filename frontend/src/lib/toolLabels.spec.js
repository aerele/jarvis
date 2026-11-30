import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { GENERIC_STEP, STEP_LABELS, stepLabel, stepLabelFor } from "./toolLabels";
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

describe("stepLabelFor reads the arguments of a finished row", () => {
	it("a computer_act sign-in reads Signing in, any other act keeps its table label", () => {
		expect(stepLabelFor("computer_act", { action: "login" })).toBe("Signing in");
		expect(stepLabelFor("jarvis__computer_act", { action: "login", submit: true })).toBe(
			"Signing in"
		);
		expect(stepLabelFor("computer_act", { action: "click", ref: "e1" })).toBe(
			stepLabel("computer_act")
		);
		expect(stepLabelFor("computer_act", null)).toBe(stepLabel("computer_act"));
		expect(stepLabelFor("computer_look", { action: "login" })).toBe(
			stepLabel("computer_look")
		);
		expect(stepLabel("computer_act")).not.toBe("Signing in");
	});
});
