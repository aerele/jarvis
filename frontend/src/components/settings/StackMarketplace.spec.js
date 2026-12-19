import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listAgents: vi.fn(),
	listStacks: vi.fn(),
	getStack: vi.fn(),
	addAgentStack: vi.fn(),
	removeAgentStack: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: `<span />` } }));

import StackMarketplace from "./StackMarketplace.vue";

const pin = (stack) => ({ stack, stack_name: stack, version: "1.0.0" });
const stack = (name, extra = {}) => ({
	name,
	stack_name: name,
	description: "d",
	version: "1.0.0",
	aerele: true,
	category: null,
	...extra,
});
const AGENTS = [
	{ name: "UA-1", agent_name: "Ana", is_owner: true, stacks: [pin("aerele.sales")] },
	{ name: "UA-2", agent_name: "Bo", is_owner: true, stacks: [] },
	{ name: "UA-3", agent_name: "Not mine", is_owner: false, stacks: [] },
];

const mountIt = async () => {
	const w = mount(StackMarketplace);
	await flushPromises();
	return w;
};
const pick = async (w, name) => {
	await w.find("select.select").setValue(name);
	await flushPromises();
};

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listAgents.mockResolvedValue(AGENTS);
	api.listStacks.mockResolvedValue([stack("aerele.sales"), stack("aerele.stock")]);
	api.getStack.mockResolvedValue({
		skills: [],
		playbooks: [],
		principles: "",
		needs: { apps: [] },
	});
});

describe("StackMarketplace", () => {
	it("lists only the person's own agents in the picker", async () => {
		const w = await mountIt();
		const opts = w.findAll("select.select option").map((o) => o.text());
		expect(opts).toEqual(["Ana", "Bo"]);
	});

	it("shows Added for the picked agent and follows the pick", async () => {
		const w = await mountIt();
		await pick(w, "UA-1");
		expect(w.find('[data-stack-card="aerele.sales"]').text()).toContain("Added");
		await pick(w, "UA-2");
		expect(w.find('[data-stack-card="aerele.sales"]').text()).not.toContain("Added");
	});

	it("asks to pick an agent first and does not add", async () => {
		const w = await mountIt();
		await w.find('[data-stack-card="aerele.stock"]').trigger("click");
		await flushPromises();
		expect(w.find("[data-add-reason]").text()).toBe("Pick an agent first.");
		expect(w.find("[data-add-stack]").attributes("disabled")).toBeDefined();
		expect(api.addAgentStack).not.toHaveBeenCalled();
	});

	it("adds to the picked agent and marks it Added", async () => {
		api.addAgentStack.mockResolvedValue([pin("aerele.stock")]);
		const w = await mountIt();
		await pick(w, "UA-2");
		await w.find('[data-stack-card="aerele.stock"]').trigger("click");
		await flushPromises();
		await w.find("[data-add-stack]").trigger("click");
		await flushPromises();
		expect(api.addAgentStack).toHaveBeenCalledWith("UA-2", "aerele.stock");
		expect(w.find("[data-remove-stack]").exists()).toBe(true);
	});

	it("removes from the picked agent", async () => {
		api.removeAgentStack.mockResolvedValue([]);
		const w = await mountIt();
		await pick(w, "UA-1");
		await w.find('[data-stack-card="aerele.sales"]').trigger("click");
		await flushPromises();
		await w.find("[data-remove-stack]").trigger("click");
		await flushPromises();
		expect(api.removeAgentStack).toHaveBeenCalledWith("UA-1", "aerele.sales");
	});

	it("says to make an agent first when the person has none", async () => {
		api.listAgents.mockResolvedValue([AGENTS[2]]);
		const w = await mountIt();
		expect(w.find("[data-no-agents]").text()).toContain("Make an agent first.");
		expect(w.find("[data-no-agents] a").attributes("href")).toBe("/agents");
		expect(w.find("select.select").exists()).toBe(false);
	});
});
