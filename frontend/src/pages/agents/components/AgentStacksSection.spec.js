import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listStacks: vi.fn(),
	addAgentStack: vi.fn(),
	changeAgentStack: vi.fn(),
	removeAgentStack: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentStacksSection from "./AgentStacksSection.vue";

const pin = (extra = {}) => ({
	stack: "STK-1",
	stack_name: "Sales desk",
	version: "1.0.0",
	enabled: true,
	state: "ok",
	problem_message: "",
	update_available: false,
	latest_version: "1.0.0",
	changes: [],
	skills: [{ slug: "quote", name: "Quote helper", description: "" }],
	...extra,
});
const agent = (extra = {}) => ({ name: "UA-1", is_owner: true, stacks: [pin()], ...extra });
const mountSection = async (a = agent()) => {
	const w = mount(AgentStacksSection, { props: { agent: a } });
	await flushPromises();
	return w;
};

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listStacks.mockResolvedValue([
		{ name: "STK-1", stack_name: "Sales desk", version: "1.0.0" },
		{ name: "STK-2", stack_name: "Finance desk", version: "2.0.0" },
		{ name: "STK-3", stack_name: "Draft only", version: null },
	]);
});

describe("AgentStacksSection", () => {
	it("lists each stack with its version and the skills it brings", async () => {
		const w = await mountSection();
		const row = w.find('[data-stack="STK-1"]');
		expect(row.text()).toContain("Sales desk");
		expect(row.text()).toContain("1.0.0");
		expect(row.text()).toContain("Quote helper");
	});

	it("shows the problem message for an unavailable stack", async () => {
		const w = await mountSection(
			agent({
				stacks: [pin({ state: "unavailable", problem_message: "Needs a newer Jarvis." })],
			}),
		);
		expect(w.text()).toContain("Unavailable");
		expect(w.find("[data-problem]").text()).toBe("Needs a newer Jarvis.");
	});

	it("never offers an update button for an Aerele stack, which updates by itself", async () => {
		const w = await mountSection(
			agent({ stacks: [pin({ aerele: true, update_available: true, latest_version: "2.0.0" })] }),
		);
		expect(w.find("[data-update]").exists()).toBe(false);
	});

	it("shows the changes first and updates only after Update", async () => {
		api.changeAgentStack.mockResolvedValue([pin({ version: "1.1.0" })]);
		const w = await mountSection(
			agent({
				stacks: [
					pin({
						update_available: true,
						latest_version: "1.1.0",
						changes: ["Adds a quote skill"],
					}),
				],
			}),
		);
		await w.find("[data-update]").trigger("click");
		expect(w.find("[data-changes]").text()).toContain("Adds a quote skill");
		expect(api.changeAgentStack).not.toHaveBeenCalled();
		await w.find("[data-confirm-update]").trigger("click");
		await flushPromises();
		expect(api.changeAgentStack).toHaveBeenCalledWith("UA-1", "STK-1", { version: "latest" });
		expect(w.find('[data-stack="STK-1"]').text()).toContain("1.1.0");
	});

	it("adds a stack through the endpoint", async () => {
		api.addAgentStack.mockResolvedValue([
			pin(),
			pin({ stack: "STK-2", stack_name: "Finance desk" }),
		]);
		const w = await mountSection();
		const options = w.find("[data-add-stack]").findAll("option");
		expect(options.map((o) => o.text())).toEqual(["Finance desk"]);
		await w.find("[data-add-stack]").setValue("STK-2");
		await flushPromises();
		expect(api.addAgentStack).toHaveBeenCalledWith("UA-1", "STK-2");
		expect(w.find('[data-stack="STK-2"]').exists()).toBe(true);
	});

	it("turns a stack off and removes it", async () => {
		api.changeAgentStack.mockResolvedValue([pin({ enabled: false, state: "off" })]);
		api.removeAgentStack.mockResolvedValue([]);
		const w = await mountSection();
		await w.find(".toggle").setValue(false);
		await flushPromises();
		expect(api.changeAgentStack).toHaveBeenCalledWith("UA-1", "STK-1", { enabled: 0 });
		expect(w.text()).toContain("Off");
		await w.find("[data-remove]").trigger("click");
		await flushPromises();
		expect(api.removeAgentStack).toHaveBeenCalledWith("UA-1", "STK-1");
	});

	it("shows nothing to a person who is not the owner", async () => {
		const w = await mountSection(agent({ is_owner: false, stacks: [] }));
		expect(w.find('[data-section="stacks"]').exists()).toBe(false);
		expect(api.listStacks).not.toHaveBeenCalled();
	});
});
