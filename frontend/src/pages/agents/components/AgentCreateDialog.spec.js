import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ createAgent: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentCreateDialog from "./AgentCreateDialog.vue";

beforeEach(() => api.createAgent.mockReset());

describe("AgentCreateDialog", () => {
	it("asks only for a name, a shape and a colour", () => {
		const w = mount(AgentCreateDialog, { props: { modelValue: true } });
		const labels = w.findAll("[data-label]").map((n) => n.attributes("data-label"));
		expect(labels.filter((l) => ["Name", "Shape", "Colour"].includes(l))).toEqual([
			"Name",
			"Shape",
			"Colour",
		]);
		expect(w.findAll("input.fc, select.fc, textarea.fc")).toHaveLength(3);
	});

	it("submit calls create_agent with the three values", async () => {
		const dto = { name: "x1", agent_name: "Sales bot" };
		api.createAgent.mockResolvedValue(dto);
		const w = mount(AgentCreateDialog, { props: { modelValue: true } });
		await w.find("input.fc").setValue("Sales bot");
		await w.find("[data-label='Create']").trigger("click");
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledWith({
			agent_name: "Sales bot",
			avatar_shape: "circle",
			avatar_color: "#2563eb",
		});
		expect(w.emitted("created")[0]).toEqual([dto]);
	});

	it("does not call the API without a name", async () => {
		const w = mount(AgentCreateDialog, { props: { modelValue: true } });
		await w.find("[data-label='Create']").trigger("click");
		await flushPromises();
		expect(api.createAgent).not.toHaveBeenCalled();
	});

	it("Enter in the Name field submits", async () => {
		api.createAgent.mockResolvedValue({ name: "x1", agent_name: "Sales bot" });
		const w = mount(AgentCreateDialog, { props: { modelValue: true } });
		await w.find("input.fc").setValue("Sales bot");
		await w.find("input.fc").trigger("keydown", { key: "Enter" });
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledTimes(1);
	});

	it("shows Create and Cancel in the real Dialog slot", () => {
		const w = mount(AgentCreateDialog, { props: { modelValue: true } });
		expect(w.find(".dialog-actions [data-label='Create']").exists()).toBe(true);
		expect(w.find(".dialog-actions [data-label='Cancel']").exists()).toBe(true);
	});

	it("previews the avatar as the spark on the chosen shape and colour", async () => {
		const w = mount(AgentCreateDialog, { props: { modelValue: true } });
		const preview = () => w.find(".agent-avatar");
		expect(preview().exists()).toBe(true);
		expect(preview().classes()).toContain("rounded-full");
		await w.find("select.fc[data-label='Shape']").setValue("square");
		await w.find("select.fc[data-label='Colour']").setValue("#16a34a");
		expect(preview().classes()).toContain("rounded-md");
		expect(preview().attributes("style")).toContain("#16a34a");
	});
});
