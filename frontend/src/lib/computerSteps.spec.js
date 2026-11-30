import { describe, it, expect } from "vitest";
import { COMPUTER_STEP_LABELS } from "./computerSteps";
import { plainToolLabel } from "./actionSummary";

describe("computer step labels", () => {
	it("has the nine plain lines", () => {
		expect(Object.keys(COMPUTER_STEP_LABELS)).toHaveLength(9);
		expect(COMPUTER_STEP_LABELS.computer_open).toBe("Opening the computer");
		expect(COMPUTER_STEP_LABELS.computer_screenshot).toBe("Taking a picture of the screen");
	});

	it("plainToolLabel maps each tool, with or without the prefix, never a tool name", () => {
		for (const [tool, label] of Object.entries(COMPUTER_STEP_LABELS)) {
			expect(plainToolLabel(tool)).toBe(label);
			expect(plainToolLabel("jarvis__" + tool)).toBe(label);
			expect(label).not.toMatch(/computer_|[–—]/);
		}
	});
});
