import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({
	listModels: vi.fn(),
	listConnectorActionsForPick: vi.fn(),
	listSkillsForPick: vi.fn(),
	updateAgent: vi.fn(),
	startChannelLink: vi.fn(),
	unlinkChannel: vi.fn(),
}));
const proto = vi.hoisted(() => ({ listPickableTools: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/userAgents", () => proto);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("../UserAgentToolPicker.vue", () => ({
	default: { name: "UserAgentToolPicker", props: ["modelValue", "groups"], template: "<div class='tools' />" },
}));

import AgentIntegrationsTab from "./AgentIntegrationsTab.vue";

const agent = (extra = {}) => ({
	name: "a1",
	can_edit: true,
	tools: [],
	model_ref: "",
	connector_actions: [],
	skills: [],
	telegram: { enabled: false, bot_username: "", linked: false },
	...extra,
});

beforeEach(() => {
	Object.values(fw).forEach((f) => f.mockReset());
	proto.listPickableTools.mockResolvedValue({ max_tools: 64, groups: [] });
	fw.listModels.mockResolvedValue([
		{ ref: "openai/gpt-5", label: "GPT 5", is_default: true },
		{ ref: "anthropic/claude-x", label: "Claude X", is_default: false },
	]);
	fw.listConnectorActionsForPick.mockResolvedValue([
		{ connector: "gmail", connector_label: "Gmail", action: "send", action_label: "Send mail" },
	]);
	fw.listSkillsForPick.mockResolvedValue([{ name: "invoice-help", title: "Invoice help", description: "d" }]);
});

describe("AgentIntegrationsTab", () => {
	it("the model Select lists the models from list_models", async () => {
		const w = mount(AgentIntegrationsTab, { props: { agent: agent() } });
		await flushPromises();
		const opts = w.find("select.select").findAll("option").map((o) => o.text());
		expect(opts).toContain("GPT 5");
		expect(opts).toContain("Claude X");
	});

	it("Link Telegram shows the code and the bot username", async () => {
		fw.startChannelLink.mockResolvedValue({
			code: "K7Q2-9XPM",
			expires_at: "2026-11-27 10:00:00",
			bot_username: "my_agent_bot",
		});
		const w = mount(AgentIntegrationsTab, { props: { agent: agent() } });
		await flushPromises();
		await w.find("[data-label='Link Telegram']").trigger("click");
		await flushPromises();
		expect(fw.startChannelLink).toHaveBeenCalledWith("a1");
		expect(w.text()).toContain("K7Q2-9XPM");
		expect(w.text()).toContain("@my_agent_bot");
	});

	it("Save sends the model, connector actions and skills", async () => {
		fw.updateAgent.mockResolvedValue(agent({ model_ref: "anthropic/claude-x" }));
		const w = mount(AgentIntegrationsTab, { props: { agent: agent() } });
		await flushPromises();
		await w.find("select.select").setValue("anthropic/claude-x");
		const checks = w.findAll("input.check");
		for (const c of checks) await c.setValue(true);
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		const [name, fields] = fw.updateAgent.mock.calls[0];
		expect(name).toBe("a1");
		expect(fields.model_ref).toBe("anthropic/claude-x");
		expect(fields.connector_actions).toEqual([{ connector: "gmail", action: "send" }]);
		expect(fields.skills_json).toEqual(["invoice-help"]);
	});

	it("a non owner sees no controls and no Link Telegram", async () => {
		const w = mount(AgentIntegrationsTab, { props: { agent: agent({ can_edit: false }) } });
		await flushPromises();
		expect(w.find("select.select").exists()).toBe(false);
		expect(w.find("[data-label='Save']").exists()).toBe(false);
		expect(w.find("[data-label='Link Telegram']").exists()).toBe(false);
	});

	it("never shows a shell toggle", async () => {
		const w = mount(AgentIntegrationsTab, { props: { agent: agent() } });
		await flushPromises();
		expect(w.text().toLowerCase()).not.toContain("shell");
	});
});
