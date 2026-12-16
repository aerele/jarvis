import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgentActivity: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => {
	const { stubs } = await import("./frappeUiStubs.js");
	const real = (await import("dayjs")).default;
	return { ...stubs, dayjsLocal: (d) => real(d), dayjs: real };
});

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

	it("groups rows by day with Today, Yesterday and a short date as headings", async () => {
		const d = (n) => {
			const t = new Date(Date.now() - n * 86400000);
			const p = (x) => String(x).padStart(2, "0");
			return `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())} 10:00:00`;
		};
		api.listAgentActivity.mockResolvedValue({
			rows: [row(1, { at: d(0) }), row(2, { at: d(0) }), row(3, { at: d(1) }), row(4, { at: "2026-01-09 10:00:00" })],
			has_more: false,
			scope: "all",
		});
		const w = await mountIt();
		const days = w.findAll("[data-changes-group]");
		expect(days.map((g) => g.attributes("data-day"))).toEqual(["Today", "Yesterday", "9 Jan"]);
		expect(days[0].findAll("[data-change-row]")).toHaveLength(2);
	});

	it("a row shows the change, the record link and a second line with result, time, approver and routine", async () => {
		api.listAgentActivity.mockResolvedValue({
			rows: [row(1, { routine_title: "Daily chase", outcome: "partial" })],
			has_more: false,
			scope: "all",
		});
		const w = await mountIt();
		expect(w.find("[data-change-text]").text()).toBe("Updated Sales Order SO-1");
		expect(w.find("[data-record-link]").attributes("href")).toBe("/app/sales-order/SO-1");
		const meta = w.find("[data-change-meta]");
		expect(meta.find("[data-dot]").attributes("style")).toContain("var(--text-ink-amber-3)");
		expect(meta.text()).toBe("Partly done · 10:00 AM · Approved by Asha · Daily chase");
	});

	it("Failed is red in the dot and the word; Done is not", async () => {
		api.listAgentActivity.mockResolvedValue({
			rows: [row(1, { outcome: "failed" }), row(2, { outcome: "applied" })],
			has_more: false,
			scope: "all",
		});
		const w = await mountIt();
		const [bad, ok] = w.findAll("[data-change-meta]");
		expect(bad.find("[data-result]").classes()).toContain("text-ink-red-4");
		expect(bad.find("[data-dot]").attributes("style")).toContain("var(--text-ink-red-4)");
		expect(ok.find("[data-result]").classes()).not.toContain("text-ink-red-4");
		expect(ok.find("[data-dot]").attributes("style")).toContain("var(--text-ink-green-3)");
	});

	it("line 1 is verb, DocType and the linked record title, falling back to the name", async () => {
		api.listAgentActivity.mockResolvedValue({
			rows: [
				row(1, { change: "Updated", record: { doctype: "ToDo", name: "v9bq", title: "Follow up Ravi" } }),
				row(2, { change: "Created", record: null }),
			],
			has_more: false,
			scope: "all",
		});
		const w = await mountIt();
		const [a, b] = w.findAll("[data-change-text]");
		expect(a.text()).toBe("Updated ToDo Follow up Ravi");
		expect(a.find("[data-record-link]").text()).toBe("Follow up Ravi");
		expect(b.text()).toBe("Created");
		expect(b.find("[data-record-link]").exists()).toBe(false);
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

	it("shows the error state when the read fails", async () => {
		api.listAgentActivity.mockRejectedValue(new Error("boom"));
		const w = await mountIt();
		expect(w.text()).toContain("boom");
		expect(w.find("[data-change-row]").exists()).toBe(false);
	});

	it("Load more appends the next page and goes when there is no more", async () => {
		api.listAgentActivity
			.mockResolvedValueOnce({ rows: [row(1)], has_more: true, scope: "all" })
			.mockResolvedValueOnce({ rows: [row(2)], has_more: false, scope: "all" });
		const w = await mountIt();
		await w.find("[data-load-more]").trigger("click");
		await flushPromises();
		expect(api.listAgentActivity).toHaveBeenLastCalledWith("UA-1", 1, 20);
		expect(w.findAll("[data-change-row]")).toHaveLength(2);
		expect(w.find("[data-load-more]").exists()).toBe(false);
	});
});
