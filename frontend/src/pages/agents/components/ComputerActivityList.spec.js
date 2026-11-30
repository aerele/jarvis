import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listComputerActivity: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import ComputerActivityList from "./ComputerActivityList.vue";
import { activityLine } from "@/lib/computerActivity";

beforeEach(() => {
	api.listComputerActivity.mockReset();
});

describe("activity wording", () => {
	it("uses plain words", () => {
		expect(activityLine({ kind: "browse", target: "en.wikipedia.org", ok: true })).toBe(
			"Opened a page · en.wikipedia.org"
		);
		expect(activityLine({ kind: "shell", target: "rm -rf /tmp/x", ok: true })).toBe(
			"Ran a command"
		);
		expect(activityLine({ kind: "save", target: "report.xlsx", ok: true })).toBe(
			"Saved a file"
		);
		expect(activityLine({ kind: "login", target: "example.com", ok: true })).toBe(
			"Signed in · example.com"
		);
		expect(activityLine({ kind: "browse", target: "a.com", ok: false })).toBe(
			"Opened a page · a.com · did not work"
		);
	});

	it("an unknown kind never shows its key", () => {
		// only browse and login carry a site; any other target is not shown
		expect(activityLine({ kind: "act", target: "click e1", ok: true })).toBe("Used a page");
		expect(activityLine({ kind: "look", target: "x", ok: true })).toBe("Looked at a page");
		expect(activityLine({ kind: "zzz_key", target: "", ok: true })).toBe("Used the computer");
	});
});

describe("ComputerActivityList", () => {
	it("asks for 20 rows and lists them in the order given", async () => {
		api.listComputerActivity.mockResolvedValue(
			Array.from({ length: 25 }, (_, i) => ({
				at: "2026-11-30 10:00:00",
				kind: i === 0 ? "login" : "shell",
				target: "example.com",
				ok: true,
			}))
		);
		const w = mount(ComputerActivityList, { props: { agent: "UA-1" } });
		await flushPromises();
		expect(api.listComputerActivity).toHaveBeenCalledWith("UA-1", 20);
		const rows = w.findAll("[data-activity-row]");
		expect(rows).toHaveLength(20);
		expect(rows[0].text()).toContain("Signed in · example.com");
	});

	it("says Nothing yet when there is nothing", async () => {
		api.listComputerActivity.mockResolvedValue([]);
		const w = mount(ComputerActivityList, { props: { agent: "UA-1" } });
		await flushPromises();
		expect(w.text()).toContain("Nothing yet.");
	});

	it("shows the backend sentence on an error", async () => {
		api.listComputerActivity.mockRejectedValue({ messages: ["Not allowed."] });
		const w = mount(ComputerActivityList, { props: { agent: "UA-1" } });
		await flushPromises();
		expect(w.find(".err").text()).toContain("Not allowed.");
	});
});
