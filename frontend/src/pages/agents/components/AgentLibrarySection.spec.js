import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import dayjs from "dayjs";

const api = vi.hoisted(() => ({ listSavedFiles: vi.fn(), deleteSavedFile: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => {
	const { stubs } = await import("./frappeUiStubs.js");
	const real = (await import("dayjs")).default;
	return { ...stubs, dayjsLocal: (d) => real(d), dayjs: real };
});

import AgentLibrarySection from "./AgentLibrarySection.vue";

// Wed 2026-12-02 15:00 local.
const NOW = new Date(2026, 11, 2, 15, 0, 0);
const at = (daysBack, hm = "10:00:00") =>
	dayjs(NOW).subtract(daysBack, "day").format("YYYY-MM-DD") + " " + hm;
const f = (name, path, daysBack, extra = {}) => ({
	name,
	path,
	size: 2048,
	saved_at: at(daysBack),
	file_url: `/private/files/${name}`,
	...extra,
});
const FILES = [
	f("a", "shots/price.png", 0, { saved_at: at(0, "14:14:00") }),
	f("b", "Price comparison.xlsx", 0),
	f("c", "stock.pdf", 1),
	f("d", "freight.jpg", 3),
	f("e", "old.csv", 20),
];
const AGENT = { name: "agent-1", agent_name: "Outreach Agent" };

function mountIt(props = {}) {
	return mount(AgentLibrarySection, { props: { agent: AGENT, active: true, ...props } });
}
const groupsOf = (w) =>
	w.findAll("[data-library-group]").map((g) => g.attributes("data-library-group"));

beforeEach(() => {
	vi.useFakeTimers({ toFake: ["Date"] });
	vi.setSystemTime(NOW);
	api.listSavedFiles.mockReset();
	api.deleteSavedFile.mockReset();
	api.listSavedFiles.mockResolvedValue({ files: FILES, count: 5, bytes: 0 });
});
afterEach(() => vi.useRealTimers());

describe("AgentLibrarySection", () => {
	it("does not fetch while inactive and fetches once when it becomes active", async () => {
		const w = mountIt({ active: false });
		await flushPromises();
		expect(api.listSavedFiles).not.toHaveBeenCalled();
		await w.setProps({ active: true });
		await flushPromises();
		await w.setProps({ active: false });
		await w.setProps({ active: true });
		await flushPromises();
		expect(api.listSavedFiles).toHaveBeenCalledTimes(1);
		expect(api.listSavedFiles).toHaveBeenCalledWith("agent-1");
		expect(w.emitted("count")[0]).toEqual([5]);
	});

	it("shows only Today and Yesterday in the panel, split into thumbs and rows", async () => {
		const w = mountIt();
		await flushPromises();
		expect(w.attributes("data-section")).toBe("library");
		expect(groupsOf(w)).toEqual(["Today", "Yesterday"]);
		const thumbs = w.findAll("[data-library-thumb]");
		expect(thumbs).toHaveLength(1);
		expect(thumbs[0].attributes("aria-label")).toBe("Screenshot: price.png, 2:14 PM");
		expect(w.findAll("[data-library-row]")).toHaveLength(2);
		expect(w.find("[data-library-row]").text()).toContain("Price comparison.xlsx");
		expect(w.find("[data-library-row]").text()).toContain("2 KB");
		expect(w.find("[data-view-all]").text()).toContain("View all 5 items");
	});

	it("falls back to the newest group when Today and Yesterday are empty", async () => {
		api.listSavedFiles.mockResolvedValue({ files: [FILES[3], FILES[4]], count: 2 });
		const w = mountIt();
		await flushPromises();
		expect(groupsOf(w)).toEqual(["This week"]);
	});

	it("groups everything by day in View all and filters by name", async () => {
		const w = mountIt();
		await flushPromises();
		await w.find("[data-view-all]").trigger("click");
		const all = w.find("[data-library-all]");
		const labels = all
			.findAll("[data-library-group]")
			.map((g) => g.attributes("data-library-group"));
		expect(labels).toEqual(["Today", "Yesterday", "This week", "Earlier"]);
		expect(all.text()).toContain("Sun 10:00 AM");
		expect(all.findAll("[data-library-thumb]")).toHaveLength(2);
		await all.find("input.fc").setValue("old");
		expect(all.findAll("[data-library-group]")).toHaveLength(1);
		expect(all.text()).toContain("old.csv");
	});

	it("opens an image preview with the kept time", async () => {
		const w = mountIt();
		await flushPromises();
		await w.find("[data-library-thumb]").trigger("click");
		const p = w.find("[data-library-preview]");
		expect(p.text()).toContain("Kept today at 2:14 PM");
		expect(p.find("img").attributes("src")).toBe("/private/files/a");
	});

	it("shows the empty state", async () => {
		api.listSavedFiles.mockResolvedValue({ files: [], count: 0 });
		const w = mountIt();
		await flushPromises();
		expect(w.find("[data-library-empty]").text()).toContain("Nothing kept yet");
		expect(w.find("[data-view-all]").exists()).toBe(false);
		expect(w.emitted("count")[0]).toEqual([0]);
	});

	it("asks before deleting, then refetches", async () => {
		const w = mountIt();
		await flushPromises();
		await w.find("[data-library-more]").trigger("click");
		await w.find("[data-option='Delete']").trigger("click");
		expect(api.deleteSavedFile).not.toHaveBeenCalled();
		api.deleteSavedFile.mockResolvedValue({});
		api.listSavedFiles.mockResolvedValue({ files: FILES.slice(2), count: 3 });
		w.findComponent({ name: "AgentConfirmDialog" }).vm.$emit("confirm");
		await flushPromises();
		expect(api.deleteSavedFile).toHaveBeenCalledWith("agent-1", "b");
		expect(api.listSavedFiles).toHaveBeenCalledTimes(2);
		expect(w.emitted("count").at(-1)).toEqual([3]);
	});
});
