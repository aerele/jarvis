import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ updateAgent: vi.fn() }));
const proto = vi.hoisted(() => ({ setUserAgentEnabled: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/userAgents", () => proto);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentBriefTab from "./AgentBriefTab.vue";

const agent = (extra = {}) => ({
	name: "a1",
	agent_name: "Sales bot",
	instructions: "Answer sales questions.",
	enabled: true,
	can_edit: true,
	...extra,
});

beforeEach(() => {
	fw.updateAgent.mockReset();
	proto.setUserAgentEnabled.mockReset();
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
		proto.setUserAgentEnabled.mockResolvedValue({ name: "a1", enabled: false });
		const w = mount(AgentBriefTab, { props: { agent: agent() } });
		await w.find("input.toggle").setValue(false);
		await flushPromises();
		expect(proto.setUserAgentEnabled).toHaveBeenCalledWith("a1", false);
	});

	it("a non owner sees the brief read only", () => {
		const w = mount(AgentBriefTab, { props: { agent: agent({ can_edit: false }) } });
		expect(w.find("textarea.fc").exists()).toBe(false);
		expect(w.find("input.toggle").exists()).toBe(false);
		expect(w.find("[data-label='Save']").exists()).toBe(false);
		expect(w.text()).toContain("Answer sales questions.");
	});
});
