import { describe, it, expect } from "vitest";
import { receiptView } from "./actionSummary";

const agentResult = (extra = {}) => ({
	ok: true,
	data: {
		doctype: "Jarvis User Agent",
		name: "UA-0007",
		agent: "UA-0007",
		agent_name: "Sales bot",
		created: false,
		...extra,
	},
});

describe("receipt of a saved agent or routine", () => {
	it("links an SPA route and never shows the raw id", () => {
		const v = receiptView(
			"save_agent",
			{},
			agentResult({ spa_route: "/agents?agent=UA-0007" }),
			"confirmed"
		);
		expect(v.title).toBe("Saved the agent Sales bot");
		expect(v.title).not.toContain("UA-0007");
		expect(v.targets).toEqual([
			{
				name: "Open Sales bot",
				url: "",
				to: "/agents?agent=UA-0007",
				label: "Open Sales bot",
			},
		]);
	});

	it("falls back to /agents?agent=<name> when the result has no spa_route", () => {
		const v = receiptView("save_agent", {}, agentResult(), "confirmed");
		expect(v.targets[0].to).toBe("/agents?agent=UA-0007");
	});

	it("says 'the agent' when the name is not known", () => {
		const r = agentResult({ agent_name: "" });
		const v = receiptView("save_agent", {}, r, "confirmed");
		expect(v.targets[0].label).toBe("Open the agent");
		expect(v.title).toBe("Saved the agent");
	});

	it("links a routine to the agents entry, with no raw id", () => {
		const res = {
			ok: true,
			data: { doctype: "Jarvis Routine", name: "RT-0003", routine: "RT-0003" },
		};
		const v = receiptView(
			"save_routine",
			{ agent: "UA-0007", title: "Morning check" },
			res,
			"confirmed"
		);
		expect(v.title).toBe("Saved the routine Morning check");
		expect(v.targets[0]).toMatchObject({ to: "/agents?agent=UA-0007", url: "" });
		expect(v.title).not.toContain("RT-0003");
		const none = receiptView("save_routine", {}, res, "confirmed");
		expect(none.targets[0].to).toBe("/agents");
		expect(none.targets[0].label).toBe("Open the agent");
	});

	it("offers no link when the save did not run", () => {
		const v = receiptView("save_agent", {}, agentResult(), "discarded");
		expect(v.targets).toEqual([]);
		expect(v.title).toBe("Discarded, did not save the agent Sales bot");
	});

	it("leaves other doctypes on the Desk link", () => {
		const v = receiptView(
			"create_doc",
			{ doctype: "ToDo" },
			{ ok: true, data: { doctype: "ToDo", name: "TD-1" } },
			"confirmed"
		);
		expect(v.targets[0].url).toBe("/app/todo/TD-1");
		expect(v.targets[0].to).toBeUndefined();
	});
});
