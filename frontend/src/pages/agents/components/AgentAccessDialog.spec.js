import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ setAccess: vi.fn() }));
const legacy = vi.hoisted(() => ({ searchUsers: vi.fn() }));
const top = vi.hoisted(() => ({ searchLink: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/agents", () => legacy);
vi.mock("@/api", () => top);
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
	legacy.searchUsers.mockResolvedValue([{ name: "bob@x.io", full_name: "Bob" }]);
	top.searchLink.mockResolvedValue([{ value: "Sales Manager" }]);
});

describe("AgentAccessDialog", () => {
	it("adds a person and a role, then saves with visibility Shared", async () => {
		fw.setAccess.mockResolvedValue(agent({ visibility: "Shared" }));
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		const ac = w.findAll(".autocomplete");
		await ac[0].trigger("focusin");
		await ac[1].trigger("focusin");
		await flushPromises();
		await ac[0].find("button.opt").trigger("click");
		await ac[1].find("button.opt").trigger("click");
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
});
