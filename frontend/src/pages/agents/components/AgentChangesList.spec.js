import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgentActivity: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentChangesList from "./AgentChangesList.vue";

const row = (n, extra = {}) => ({
	name: `W-${n}`,
	at: "2026-12-06 10:00:00",
	change: "Updated",
	outcome: "applied",
	record: { doctype: "Sales Order", name: `SO-${n}` },
	approved_by: "a@x.com",
	approved_by_name: "Asha",
	run_by_itself: 0,
	routine_title: "",
	...extra,
});
const mountIt = async () => {
	const w = mount(AgentChangesList, { props: { agent: "UA-1" } });
	await flushPromises();
	return w;
};

describe("AgentChangesList", () => {
	beforeEach(() => vi.clearAllMocks());

	it("shows a plain empty state", async () => {
		api.listAgentActivity.mockResolvedValue({ rows: [], has_more: false, scope: "all" });
		const w = await mountIt();
		expect(w.find("[data-changes-empty]").text()).toBe("Nothing changed yet.");
		expect(api.listAgentActivity).toHaveBeenCalledWith("UA-1", 0, 20);
	});

	it("links the record, names the approver and the routine", async () => {
		api.listAgentActivity.mockResolvedValue({
			rows: [row(1, { routine_title: "Daily chase" })],
			has_more: false,
			scope: "all",
		});
		const w = await mountIt();
		expect(w.find("[data-record-link]").attributes("href")).toBe("/app/sales-order/SO-1");
		expect(w.text()).toContain("Approved by Asha");
		expect(w.text()).toContain("Daily chase");
		expect(w.find(".badge").text()).toBe("Done");
	});

	it("no link without a record name, and Run by itself", async () => {
		api.listAgentActivity.mockResolvedValue({
			rows: [row(1, { record: { doctype: "Sales Order", name: "" }, run_by_itself: 1 })],
			has_more: false,
			scope: "all",
		});
		const w = await mountIt();
		expect(w.find("[data-record-link]").exists()).toBe(false);
		expect(w.text()).toContain("Run by itself");
	});

	it("Load more appends the next page and goes when there is no more", async () => {
		api.listAgentActivity
			.mockResolvedValueOnce({ rows: [row(1)], has_more: true, scope: "all" })
			.mockResolvedValueOnce({ rows: [row(2)], has_more: false, scope: "all" });
		const w = await mountIt();
		await w.find("[data-load-more]").trigger("click");
		await flushPromises();
		expect(api.listAgentActivity).toHaveBeenLastCalledWith("UA-1", 1, 20);
		expect(w.findAll(".row")).toHaveLength(2);
		expect(w.find("[data-load-more]").exists()).toBe(false);
	});
});
