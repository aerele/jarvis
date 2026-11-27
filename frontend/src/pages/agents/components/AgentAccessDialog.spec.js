import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ setAccess: vi.fn(), searchShareTargets: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentAccessDialog from "./AgentAccessDialog.vue";

const agent = (extra = {}) => ({
	name: "a1",
	visibility: "Private",
	access: [],
	...extra,
});

beforeEach(() => {
	fw.setAccess.mockReset();
	fw.searchShareTargets.mockReset();
	fw.searchShareTargets.mockResolvedValue([
		{ type: "User", principal: "bob@x.io", label: "Bob" },
		{ type: "Role", principal: "Sales Manager", label: "Sales Manager" },
	]);
});

describe("AgentAccessDialog", () => {
	it("uses one picker for people and roles, labelled by type", async () => {
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		expect(w.findAll(".autocomplete")).toHaveLength(1);
		await w.find(".autocomplete").trigger("focusin");
		await flushPromises();
		expect(fw.searchShareTargets).toHaveBeenCalled();
		const opts = w.findAll("button.opt").map((o) => o.text());
		expect(opts[0]).toContain("Bob");
		expect(opts[0]).toContain("Person");
		expect(opts[1]).toContain("Sales Manager");
		expect(opts[1]).toContain("Role");
	});

	it("adds a person and a role, then saves with visibility Shared", async () => {
		fw.setAccess.mockResolvedValue(agent({ visibility: "Shared" }));
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		await w.find(".autocomplete").trigger("focusin");
		await flushPromises();
		await w.findAll("button.opt")[0].trigger("click");
		await w.findAll("button.opt")[0].trigger("click");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.setAccess).toHaveBeenCalledWith("a1", "Shared", [
			{ type: "User", principal: "bob@x.io" },
			{ type: "Role", principal: "Sales Manager" },
		]);
		expect(w.emitted("saved")).toBeTruthy();
	});

	it("saves Private when nobody is listed", async () => {
		fw.setAccess.mockResolvedValue(agent());
		const w = mount(AgentAccessDialog, {
			props: { modelValue: true, agent: agent({ visibility: "Shared", access: [{ type: "User", principal: "bob@x.io" }] }) },
		});
		await flushPromises();
		await w.find("[data-remove='User:bob@x.io']").trigger("click");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.setAccess).toHaveBeenCalledWith("a1", "Private", []);
	});

	it("shows a picked person as a name with the email beside it, and hides Nobody yet", async () => {
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		expect(w.text()).toContain("Nobody yet");
		await w.find(".autocomplete").trigger("focusin");
		await flushPromises();
		await w.findAll("button.opt")[0].trigger("click");
		expect(w.text()).not.toContain("Nobody yet");
		const chip = w.find("[data-chip='User:bob@x.io']");
		expect(chip.find("[data-chip-name]").text()).toBe("Bob");
		expect(chip.find("[data-chip-email]").text()).toBe("bob@x.io");
	});

	it("names a person who was already shared with", async () => {
		fw.searchShareTargets.mockImplementation(async (txt) =>
			txt === "bob@x.io" ? [{ type: "User", principal: "bob@x.io", label: "Bob" }] : []
		);
		const w = mount(AgentAccessDialog, {
			props: { modelValue: true, agent: agent({ access: [{ type: "User", principal: "bob@x.io" }] }) },
		});
		await flushPromises();
		expect(w.find("[data-chip='User:bob@x.io'] [data-chip-name]").text()).toBe("Bob");
	});

	it("a role chip shows the role name only", async () => {
		const w = mount(AgentAccessDialog, {
			props: { modelValue: true, agent: agent({ access: [{ type: "Role", principal: "Sales Manager" }] }) },
		});
		await flushPromises();
		const chip = w.find("[data-chip='Role:Sales Manager']");
		expect(chip.find("[data-chip-name]").text()).toBe("Sales Manager");
		expect(chip.find("[data-chip-email]").exists()).toBe(false);
	});
});
