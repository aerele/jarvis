import { describe, expect, it } from "vitest";
import { warmCopy, warmKinds, warmParts, warmPlan } from "@/lib/agentWarmup";

const agent = {
	stacks: [
		{ stack_name: "Base", enabled: true, state: "ok" },
		{ stack_name: "Accounts", enabled: true, state: "ok" },
		{ stack_name: "Off one", enabled: false, state: "off" },
	],
	apps: [{ key: "gmail", label: "Gmail" }],
	computer: true,
	memory_enabled: true,
	routines_count: 2,
};

describe("agent warm-up parts", () => {
	it("lists only the parts the agent has, in the chip wording", () => {
		expect(warmParts(agent).map((p) => p.label)).toEqual([
			"Base stack",
			"Accounts stack",
			"Gmail connector",
			"Private computer",
			"Memory",
			"Routines",
		]);
		expect(warmParts({ memory_enabled: true }).map((p) => p.label)).toEqual(["Memory"]);
		expect(warmParts(null)).toEqual([]);
	});

	it("shows one chip at a time up to four parts, alternating sides", () => {
		const { groups } = warmPlan(warmParts({ ...agent, stacks: [], routines_count: 0 }));
		expect(groups.map((g) => g.length)).toEqual([1, 1, 1]);
		expect(groups.map((g) => g[0].side)).toEqual([-1, 1, -1]);
	});

	it("pairs chips (left + right) above four parts and keeps the run near the Jarvis length", () => {
		const { groups, step } = warmPlan(warmParts(agent));
		expect(groups.map((g) => g.map((c) => c.side))).toEqual([
			[-1, 1],
			[-1, 1],
			[-1, 1],
		]);
		expect(step * (groups.length - 1)).toBeLessThanOrEqual(9400);
	});

	it("names only the kinds it has in the sentence", () => {
		expect(warmKinds(warmParts(agent))).toBe("stacks, connectors, routines, computer and memory");
		expect(warmKinds(warmParts({ apps: [{ label: "Gmail" }], computer: true }))).toBe("connectors and computer");
		const copy = warmCopy({ name: "Ledger", parts: warmParts({ computer: true }) });
		expect(copy).toEqual({ title: "Waking up Ledger", sub: "Loading its computer" });
	});

	it("says ready with the job line, or a generic line without one", () => {
		expect(warmCopy({ name: "Ledger", parts: [], job: "Logs receipts.", complete: true })).toEqual({
			title: "Ledger is ready",
			sub: "Logs receipts.",
		});
		expect(warmCopy({ name: "Ledger", parts: [], complete: true }).sub).toMatch(/Ask it/);
		expect(warmCopy({ parts: [], complete: true }).title).toBe("Your agent is ready");
		expect(warmCopy({ parts: [] }).title).toBe("Waking up your agent");
	});
});
