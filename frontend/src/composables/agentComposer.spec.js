import { describe, expect, it } from "vitest";
import { agentComposerFill, fillAgentComposer } from "./agentComposer";

describe("agentComposer", () => {
	it("hands the text over, and the same text twice is a new request", () => {
		fillAgentComposer("Help me add a routine to this agent.");
		const first = agentComposerFill.value;
		expect(first.text).toBe("Help me add a routine to this agent.");
		fillAgentComposer("Help me add a routine to this agent.");
		expect(agentComposerFill.value).not.toBe(first);
		expect(agentComposerFill.value.n).toBe(first.n + 1);
	});
});
