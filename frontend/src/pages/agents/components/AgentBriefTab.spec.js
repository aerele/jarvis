import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ updateAgent: vi.fn(), deleteAgent: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import { confirmCalls } from "./frappeUiStubs.js";
import { toast } from "frappe-ui";
import AgentBriefTab from "./AgentBriefTab.vue";

const agent = (extra = {}) => ({
	name: "a1",
	agent_name: "Sales bot",
	instructions: "Answer sales questions.",
	enabled: true,
	can_edit: true,
	is_owner: true,
	...extra,
});

beforeEach(() => {
	fw.updateAgent.mockReset();
	fw.deleteAgent.mockReset();
	confirmCalls.length = 0;
});

describe("AgentBriefTab", () => {
	it("the owner edits the brief and saves it", async () => {
		fw.updateAgent.mockResolvedValue(agent({ instructions: "New brief." }));
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("textarea.fc").setValue("New brief.");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.updateAgent).toHaveBeenCalledWith("a1", { instructions: "New brief." });
		expect(w.emitted("updated")).toBeTruthy();
	});

	it("the owner switches the agent on and off", async () => {
		fw.updateAgent.mockResolvedValue({ name: "a1", enabled: 0 });
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("input.toggle").setValue(false);
		await flushPromises();
		expect(fw.updateAgent).toHaveBeenCalledWith("a1", { enabled: 0 });
	});

	it("a non owner sees the brief read only", () => {
		const w = mount(AgentBriefTab, { props: { agent: agent({ can_edit: false }) } });
		expect(w.find("textarea.fc").exists()).toBe(false);
		expect(w.find("input.toggle").exists()).toBe(false);
		expect(w.find("[data-label='Save']").exists()).toBe(false);
		expect(w.text()).toContain("Answer sales questions.");
	});

	it("the owner deletes the agent after a confirmation", async () => {
		fw.deleteAgent.mockResolvedValue({ name: "a1" });
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("[data-label='Delete agent']").trigger("click");
		expect(fw.deleteAgent).not.toHaveBeenCalled();
		expect(confirmCalls.at(-1).title).toContain("Sales bot");
		const hideDialog = vi.fn();
		await confirmCalls.at(-1).onConfirm({ hideDialog });
		await flushPromises();
		expect(fw.deleteAgent).toHaveBeenCalledWith("a1");
		expect(hideDialog).toHaveBeenCalled();
		expect(w.emitted("deleted")[0]).toEqual(["a1"]);
	});

	it("shows the server's refusal in a toast and keeps the agent", async () => {
		const err = vi.spyOn(toast, "error");
		fw.deleteAgent.mockRejectedValue(new Error("Other people have routines on this agent."));
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("[data-label='Delete agent']").trigger("click");
		await confirmCalls.at(-1).onConfirm({ hideDialog: () => {} });
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.emitted("deleted")).toBeFalsy();
	});

	it("a person the agent is shared with cannot delete it", () => {
		const w = mount(AgentBriefTab, { props: { agent: agent({ is_owner: false, can_edit: false }) } });
		expect(w.find("[data-label='Delete agent']").exists()).toBe(false);
	});
});
