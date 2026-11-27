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

	it("flipping Enabled keeps unsaved Brief text, even when the parent hands back a fresh agent object", async () => {
		fw.updateAgent.mockResolvedValue({
			name: "a1",
			enabled: 0,
			instructions: "Answer sales questions.",
		});
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("textarea.fc").setValue("Half typed brief");
		await w.find("input.toggle").setValue(false);
		await flushPromises();
		expect(fw.updateAgent).toHaveBeenCalledWith("a1", { enabled: 0 });
		await w.setProps({ agent: agent({ enabled: false }) });
		expect(w.find("textarea.fc").element.value).toBe("Half typed brief");
		expect(w.find("[data-label='Save']").attributes("disabled")).toBeUndefined();
	});

	it("a changed brief from the server replaces a clean draft but not a dirty one", async () => {
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.setProps({ agent: agent({ instructions: "Server v2" }) });
		expect(w.find("textarea.fc").element.value).toBe("Server v2");
		await w.find("textarea.fc").setValue("My edit");
		await w.setProps({ agent: agent({ instructions: "Server v3" }) });
		expect(w.find("textarea.fc").element.value).toBe("My edit");
	});

	it("another agent opens with its own brief", async () => {
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("textarea.fc").setValue("My edit");
		await w.setProps({ agent: agent({ name: "a2", instructions: "Other brief" }) });
		expect(w.find("textarea.fc").element.value).toBe("Other brief");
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
		expect(w.find(".dialog").text()).toContain("Delete Sales bot?");
		await w.find(".dialog [data-confirm], .dialog [data-label='Delete']").trigger("click");
		await flushPromises();
		expect(fw.deleteAgent).toHaveBeenCalledWith("a1");
		expect(w.find(".dialog").exists()).toBe(false);
		expect(w.emitted("deleted")[0]).toEqual(["a1"]);
	});

	it("shows the server's refusal in a toast and keeps the agent", async () => {
		const err = vi.spyOn(toast, "error");
		fw.deleteAgent.mockRejectedValue(new Error("Other people have routines on this agent."));
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("[data-label='Delete agent']").trigger("click");
		await w.find(".dialog [data-label='Delete']").trigger("click");
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.emitted("deleted")).toBeFalsy();
	});

	it("Cancel closes the delete dialog and deletes nothing", async () => {
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("[data-label='Delete agent']").trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		expect(w.find(".dialog").exists()).toBe(false);
		expect(fw.deleteAgent).not.toHaveBeenCalled();
	});

	it("a person the agent is shared with cannot delete it", () => {
		const w = mount(AgentBriefTab, {
			props: { agent: agent({ is_owner: false, can_edit: false }) },
		});
		expect(w.find("[data-label='Delete agent']").exists()).toBe(false);
	});
});
