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

	it("names the template of a save-as-template and opens its agent", () => {
		const res = {
			ok: true,
			data: {
				doctype: "Jarvis Agent Template",
				name: "tpl-1",
				template: "tpl-1",
				template_name: "Collections watch",
				version: 1,
				agent: "UA-0007",
				agent_name: "Sales bot",
				spa_route: "/agents?agent=UA-0007",
			},
		};
		const v = receiptView("save_agent", { agent: "UA-0007" }, res, "confirmed");
		expect(v.title).toBe("Saved the template Collections watch");
		expect(v.title).not.toContain("tpl-1");
		expect(v.targets).toEqual([
			{
				name: "Open the agent",
				url: "",
				to: "/agents?agent=UA-0007",
				label: "Open the agent",
			},
		]);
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

	it("links a routine saved on its steps page back to that page", () => {
		const res = {
			ok: true,
			data: {
				doctype: "Jarvis Routine",
				name: "RT-0003",
				routine: "RT-0003",
				title: "Morning check",
				from_page: true,
				spa_route: "/agents/UA-0007/routines/RT-0003",
			},
		};
		const v = receiptView("save_routine", { agent: "UA-0007" }, res, "confirmed");
		expect(v.targets[0]).toMatchObject({
			to: "/agents/UA-0007/routines/RT-0003",
			label: "Open the routine",
		});
	});

	it("says Changed for a routine update, and Saved for a new one", () => {
		const res = (extra) => ({
			ok: true,
			data: { doctype: "Jarvis Routine", name: "RT-0003", routine: "RT-0003", ...extra },
		});
		const changed = receiptView(
			"save_routine",
			{ agent: "UA-0007", routine: "RT-0003", title: "Morning check" },
			res({ updated: true, title: "Morning check" }),
			"confirmed"
		);
		expect(changed.title).toBe("Changed the routine Morning check");
		const created = receiptView(
			"save_routine",
			{ agent: "UA-0007", title: "Morning check" },
			res({ updated: false, title: "Morning check" }),
			"confirmed"
		);
		expect(created.title).toBe("Saved the routine Morning check");
		const declined = receiptView(
			"save_routine",
			{ routine: "RT-0003", title: "Morning check" },
			{},
			"discarded"
		);
		expect(declined.title).toBe("Discarded, did not save the routine Morning check");
	});

	it("never ticks a routine switch-on that left the routine off", () => {
		const note = "Gmail needs a new sign-in. The routine is off.";
		const off = receiptView(
			"save_routine",
			{ action: "on", routine: "RT-0003" },
			{ ok: true, data: { name: "RT-0003", enabled: 0, note } },
			"confirmed"
		);
		expect(off.title).toBe(`Not switched on: ${note}`);
		expect(off.tone).toBe("warning");
		expect(off.icon).not.toBe("confirmed");
		const on = receiptView(
			"save_routine",
			{ action: "on", routine: "RT-0003" },
			{ ok: true, data: { name: "RT-0003", enabled: 1, note: "Switched on." } },
			"confirmed"
		);
		expect(on.icon).toBe("confirmed");
		expect(on.tone).toBe("success");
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
