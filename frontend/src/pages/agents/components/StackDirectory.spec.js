import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listStacks: vi.fn(),
	getStack: vi.fn(),
	addAgentStack: vi.fn(),
	removeAgentStack: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import StackDirectory from "./StackDirectory.vue";

const card = (extra = {}) => ({
	name: "aerele.sales",
	stack_name: "Sales",
	description: "Quotes and follow-up.",
	version: "1.0.0",
	aerele: true,
	category: "sales",
	skill_count: 2,
	apps: ["erpnext"],
	...extra,
});
const CARDS = [
	card(),
	card({ name: "aerele.stock", stack_name: "Stock", description: "Levels.", category: "stock" }),
	card({
		name: "aerele.hr",
		stack_name: "Hr",
		category: null,
		unavailable: "This site does not have the app hrms.",
		apps: ["hrms"],
	}),
	card({
		name: "STK-9",
		stack_name: "Our month end",
		aerele: false,
		category: null,
		skill_count: 1,
	}),
];
const agent = { name: "UA-1", agent_name: "Ana", is_owner: true };
const pin = (stack) => ({ stack, stack_name: stack, version: "1.0.0" });

const open = async (props = {}) => {
	const w = mount(StackDirectory, { props: { modelValue: true, agent, pins: [], ...props } });
	await flushPromises();
	return w;
};

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listStacks.mockResolvedValue(CARDS);
	api.getStack.mockResolvedValue({
		skills: [{ name: "open-quotations", description: "List open quotes.\nMore text." }],
		playbooks: [{ title: "Quote follow-up", summary: "Each morning." }],
		principles: "Never promise a price.",
		needs: { apps: ["erpnext"] },
	});
});

describe("StackDirectory", () => {
	it("shows the ready-made stacks first and the company stacks on the other tab, never saying Aerele", async () => {
		const w = await open();
		expect(w.text()).not.toContain("Aerele");
		expect(w.find('[data-tab="aerele"]').text()).toBe("Ready-made");
		expect(w.find('[data-stack-card="aerele.sales"] .badge').text()).toBe("Ready-made");
		expect(w.find('[data-stack-card="aerele.sales"]').exists()).toBe(true);
		expect(w.find('[data-stack-card="STK-9"]').exists()).toBe(false);
		await w.find('[data-tab="company"]').trigger("click");
		expect(w.find('[data-stack-card="STK-9"]').exists()).toBe(true);
		expect(w.find('[data-stack-card="aerele.sales"]').exists()).toBe(false);
	});

	it("filters by search and by category chip", async () => {
		const w = await open();
		await w.find("input.fc").setValue("level");
		expect(w.find('[data-stack-card="aerele.stock"]').exists()).toBe(true);
		expect(w.find('[data-stack-card="aerele.sales"]').exists()).toBe(false);
		await w.find("input.fc").setValue("");
		await w.find('button[data-label="Sales"]').trigger("click");
		expect(w.find('[data-stack-card="aerele.sales"]').exists()).toBe(true);
		expect(w.find('[data-stack-card="aerele.stock"]').exists()).toBe(false);
	});

	it("marks a stack the agent already has as Added", async () => {
		const w = await open({ pins: [pin("aerele.sales")] });
		expect(w.find('[data-stack-card="aerele.sales"]').text()).toContain("Added");
		expect(w.find('[data-stack-card="aerele.stock"]').text()).not.toContain("Added");
	});

	it("greys a stack whose app is missing and gives the reason", async () => {
		const w = await open();
		const c = w.find('[data-stack-card="aerele.hr"]');
		expect(c.find("[data-unavailable]").text()).toBe("This site does not have the app hrms.");
		await c.trigger("click");
		expect(api.getStack).not.toHaveBeenCalled();
	});

	it("opens the detail with skills, routines, rules and apps, then adds the stack", async () => {
		api.addAgentStack.mockResolvedValue([pin("aerele.sales")]);
		const w = await open();
		await w.find('[data-stack-card="aerele.sales"]').trigger("click");
		await flushPromises();
		expect(api.getStack).toHaveBeenCalledWith("aerele.sales");
		const d = w.find("[data-stack-detail]");
		expect(d.find("[data-detail-skills]").text()).toContain(
			"open-quotations: List open quotes."
		);
		expect(d.find("[data-detail-skills]").text()).not.toContain("More text");
		expect(d.find("[data-detail-routines]").text()).toContain("Quote follow-up");
		expect(d.find("[data-detail-rules]").text()).toContain("Never promise a price.");
		expect(d.find("[data-detail-apps]").text()).toContain("erpnext");
		await d.find("[data-add-stack]").trigger("click");
		await flushPromises();
		expect(api.addAgentStack).toHaveBeenCalledWith("UA-1", "aerele.sales");
		expect(w.emitted("pins")[0][0]).toEqual([pin("aerele.sales")]);
	});

	it("acts on the agent it was opened for, with no agent picker", async () => {
		api.addAgentStack.mockResolvedValue([pin("aerele.stock")]);
		const w = await open();
		expect(w.find("select.select").exists()).toBe(false);
		await w.find('[data-stack-card="aerele.stock"]').trigger("click");
		await flushPromises();
		expect(w.find("[data-add-stack]").text()).toBe("Add to Ana");
		await w.find("[data-add-stack]").trigger("click");
		await flushPromises();
		expect(api.addAgentStack).toHaveBeenCalledWith("UA-1", "aerele.stock");
	});

	it("offers Remove, not Add, for an added stack", async () => {
		api.removeAgentStack.mockResolvedValue([]);
		const w = await open({ pins: [pin("aerele.sales")] });
		await w.find('[data-stack-card="aerele.sales"]').trigger("click");
		await flushPromises();
		expect(w.find("[data-add-stack]").exists()).toBe(false);
		await w.find("[data-remove-stack]").trigger("click");
		await flushPromises();
		expect(api.removeAgentStack).toHaveBeenCalledWith("UA-1", "aerele.sales");
		expect(w.emitted("pins")[0][0]).toEqual([]);
	});

	it("disables Add at the cap and says why", async () => {
		const pins = ["a", "b", "c", "d", "e", "f"].map(pin);
		const w = await open({ pins, maxPins: 6 });
		await w.find('[data-stack-card="aerele.sales"]').trigger("click");
		await flushPromises();
		expect(w.find("[data-add-stack]").attributes("disabled")).toBeDefined();
		expect(w.find("[data-add-reason]").text()).toContain("already uses 6 stacks");
	});
});
