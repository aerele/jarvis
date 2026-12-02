import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listSavedFiles: vi.fn(), deleteSavedFile: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import ComputerSavedFiles from "./ComputerSavedFiles.vue";
import { activityLine } from "@/lib/computerActivity";

const FILES = [
	{
		name: "k1",
		path: "reports/sales.xlsx",
		size: 2 * 1024 * 1024,
		saved_at: "2026-12-02 10:00:00",
		file_url: "/private/files/sales.xlsx",
	},
	{
		name: "k2",
		path: "notes.txt",
		size: 300,
		saved_at: "2026-12-01 09:00:00",
		file_url: "/private/files/notes.txt",
	},
];

beforeEach(() => {
	api.listSavedFiles.mockReset();
	api.deleteSavedFile.mockReset();
});

describe("kept files", () => {
	it("lists the person's kept files with size, and says when there are none", async () => {
		api.listSavedFiles.mockResolvedValue({ files: FILES, count: 3, bytes: 0 });
		const w = mount(ComputerSavedFiles, { props: { agent: "agent-1" } });
		await flushPromises();
		expect(api.listSavedFiles).toHaveBeenCalledWith("agent-1");
		const rows = w.findAll("[data-saved-row]");
		expect(rows).toHaveLength(2);
		expect(rows[0].text()).toContain("reports/sales.xlsx");
		expect(rows[0].text()).toContain("2.0 MB");
		expect(rows[1].text()).toContain("300 B");
		expect(w.text()).toContain("And 1 more.");

		api.listSavedFiles.mockResolvedValue({ files: [], count: 0, bytes: 0 });
		const empty = mount(ComputerSavedFiles, { props: { agent: "agent-1" } });
		await flushPromises();
		expect(empty.text()).toContain("Nothing kept yet.");
	});

	it("downloads the person's own file", async () => {
		api.listSavedFiles.mockResolvedValue({ files: FILES, count: 2 });
		const open = vi.spyOn(window, "open").mockImplementation(() => null);
		const w = mount(ComputerSavedFiles, { props: { agent: "agent-1" } });
		await flushPromises();
		await w.find("[data-download]").trigger("click");
		expect(open).toHaveBeenCalledWith("/private/files/sales.xlsx", "_blank", "noopener");
		open.mockRestore();
	});

	it("deletes only after the confirm and shows the new list", async () => {
		api.listSavedFiles.mockResolvedValue({ files: FILES, count: 2 });
		api.deleteSavedFile.mockResolvedValue({ files: [FILES[1]], count: 1 });
		const w = mount(ComputerSavedFiles, { props: { agent: "agent-1" } });
		await flushPromises();
		await w.find("[data-delete]").trigger("click");
		expect(api.deleteSavedFile).not.toHaveBeenCalled();
		w.findComponent({ name: "AgentConfirmDialog" }).vm.$emit("confirm");
		await flushPromises();
		expect(api.deleteSavedFile).toHaveBeenCalledWith("agent-1", "k1");
		expect(w.findAll("[data-saved-row]")).toHaveLength(1);
	});

	it("shows a refusal in plain words", async () => {
		api.listSavedFiles.mockRejectedValue(
			new Error("This agent was not found, or it is not shared with you.")
		);
		const w = mount(ComputerSavedFiles, { props: { agent: "agent-1" } });
		await flushPromises();
		expect(w.text()).toContain("not shared with you");
	});
});

describe("activity wording for the kept folder", () => {
	it("uses plain words, never the key", () => {
		expect(activityLine({ kind: "save_work", ok: true })).toBe("Kept the work folder");
		expect(activityLine({ kind: "restore_work", ok: false })).toBe(
			"Brought back the work folder · did not work"
		);
	});
});
