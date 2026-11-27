import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgents: vi.fn(), getAgentLimits: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
const route = vi.hoisted(() => ({ hash: "", name: "AgentsList" }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./components/frappeUiStubs.js")).stubs);
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: {
		template: "<header><slot name='left-header' /><slot name='right-header' /></header>",
	},
}));
vi.mock("./components/AgentPanel.vue", () => ({
	default: {
		name: "AgentPanel",
		props: ["agent"],
		emits: ["deleted"],
		template:
			"<div class='panel' :data-agent='agent.name'><button class='gone' @click=\"$emit('deleted', agent.name)\" /></div>",
	},
}));

import AgentsHome from "./AgentsHome.vue";

const agent = (name) => ({
	name,
	agent_name: `Agent ${name}`,
	avatar: { shape: "circle", color: "#2563eb" },
});

beforeEach(() => {
	api.listAgents.mockReset();
	api.getAgentLimits.mockReset();
	api.getAgentLimits.mockResolvedValue({
		feature_enabled: true,
		can_create: true,
		owned: 1,
		max_per_owner: 5,
	});
	router.push.mockReset();
	router.replace.mockReset();
	route.hash = "";
});

describe("AgentsHome", () => {
	it("lists the agents and opens the first one", async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		const w = mount(AgentsHome);
		await flushPromises();
		expect(w.findAll(".agent-avatar").length).toBeGreaterThanOrEqual(2);
		expect(w.find(".panel").attributes("data-agent")).toBe("a");
	});

	it("switches the agent from the list column", async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		const w = mount(AgentsHome);
		await flushPromises();
		await w.find("[data-agent='b']").trigger("click");
		expect(w.find(".panel").attributes("data-agent")).toBe("b");
	});

	it("has one navigation only: a strip under the header, no vertical rail", async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		const w = mount(AgentsHome);
		await flushPromises();
		const strip = w.find("[data-agent-strip]");
		expect(strip.exists()).toBe(true);
		expect(strip.classes()).toContain("overflow-x-auto");
		expect(w.html().indexOf("<header")).toBeLessThan(w.html().indexOf("data-agent-strip"));
		expect(w.find(".panel").element.parentElement.classList.contains("flex-col")).toBe(true);
	});

	it("deleting an agent selects another one", async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		const w = mount(AgentsHome);
		await flushPromises();
		await w.find("[data-agent='b']").trigger("click");
		await w.find(".gone").trigger("click");
		expect(w.find("[data-agent='b']").exists()).toBe(false);
		expect(w.find(".panel").attributes("data-agent")).toBe("a");
	});

	it("deleting the last agent shows the empty state", async () => {
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = mount(AgentsHome);
		await flushPromises();
		await w.find(".gone").trigger("click");
		expect(w.text()).toContain("No agents yet");
		expect(w.find(".panel").exists()).toBe(false);
	});

	it("shows an empty state with a New agent button", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = mount(AgentsHome);
		await flushPromises();
		expect(w.text()).toContain("No agents yet");
	});

	it("disables the plus with a reason when can_create is false", async () => {
		api.getAgentLimits.mockResolvedValue({
			feature_enabled: true,
			can_create: false,
			owned: 5,
			max_per_owner: 5,
		});
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = mount(AgentsHome);
		await flushPromises();
		expect(w.find("[data-label='New agent']").attributes("disabled")).toBeDefined();
		expect(w.find(".tooltip[data-text*='5']").exists()).toBe(true);
	});

	it("shows the empty state with one line and no plus when the feature is off", async () => {
		api.getAgentLimits.mockResolvedValue({
			feature_enabled: false,
			can_create: false,
			owned: 0,
			max_per_owner: 0,
		});
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = mount(AgentsHome);
		await flushPromises();
		expect(w.text()).toContain("Agents are not turned on for your workspace.");
		expect(w.find("[data-label='New agent']").exists()).toBe(false);
		expect(w.find(".panel").exists()).toBe(false);
	});

	it("keeps the marketplace reachable from the header", async () => {
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = mount(AgentsHome);
		await flushPromises();
		await w.find("[data-label='Marketplace']").trigger("click");
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsMarketplace" });
	});

	it("forwards the old marketplace hashes", async () => {
		route.hash = "#installed";
		mount(AgentsHome);
		await flushPromises();
		expect(router.replace).toHaveBeenCalledWith({
			name: "AgentsMarketplace",
			hash: "#installed",
		});
		expect(api.listAgents).not.toHaveBeenCalled();
	});
});
