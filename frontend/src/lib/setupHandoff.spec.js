import { describe, it, expect } from "vitest";
import { setupHandoffs } from "./setupHandoff";

const row = (result, name = "propose_agent") => ({
	role: "tool",
	name,
	tool_call_id: "t1",
	tool_result: result,
});

describe("setupHandoffs", () => {
	it("turns a propose_agent answer with a setup block (object or JSON text) into a card", () => {
		const setup = { card: "agent_setup", job: "x", at_cap: true, max: 5 };
		expect(setupHandoffs([row({ setup })])).toEqual([
			{ key: "t1", job: "x", atCap: true, max: 5 },
		]);
		expect(setupHandoffs([row(JSON.stringify({ setup }))])).toHaveLength(1);
	});
	it("ignores other tools and a draft check of an existing agent", () => {
		expect(
			setupHandoffs([
				row({ setup: { card: "agent_setup" } }, "save_agent"),
				row({ valid: true }),
			])
		).toEqual([]);
	});
});
