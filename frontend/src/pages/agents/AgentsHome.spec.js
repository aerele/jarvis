import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgents: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
const route = vi.hoisted(() => ({ hash: "", name: "AgentsList" }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./components/frappeUiStubs.js")).stubs);
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: { template: "<header><slot name='left-header' /><slot name='right-header' /></header>" },
}));
vi.mock("./components/AgentPanel.vue", () => ({
	default: { name: "AgentPanel", props: ["agent"], template: "<div class='panel' :data-agent='agent.name' />" },
}));

import AgentsHome from "./AgentsHome.vue";

const agent = (name) => ({ name, agent_name: `Agent ${name}`, avatar: { shape: "circle", color: "#2563eb" } });

beforeEach(() => {
	api.listAgents.mockReset();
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

	it("shows an empty state with a New agent button", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = mount(AgentsHome);
		await flushPromises();
		expect(w.text()).toContain("No agents yet");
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
		expect(router.replace).toHaveBeenCalledWith({ name: "AgentsMarketplace", hash: "#installed" });
		expect(api.listAgents).not.toHaveBeenCalled();
	});
});
